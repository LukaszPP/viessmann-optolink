# Datapoints (GWG_VBEM 2053, ExtID 012B), physical read `01 CB ADDR 01 04`

Status: **confirmed** = compared against the panel (usually several values),
**read ok** = answers but not compared / not seen moving, **no** = unusable.

| Addr | Meaning | Conversion | Status |
| --- | --- | --- | --- |
| `6F` | outdoor temperature | signed, /2 | confirmed |
| `70` | boiler temperature, actual | /2 | confirmed (tracked panel while heating and cooling) |
| `42` | DHW temperature, actual | /2 | **confirmed**: fell 52 -> 23 C while hot water was drawn and matched the panel's actual DHW temperature (23 C). It is the lower tank sensor; the analog gauge on the tank (top) read 71 C while this read 52 C |
| `5C` | DHW setpoint | /2 (`66` = 51 C) | confirmed |
| `53` | room setpoint, day | integer C | confirmed, **write verified** (volatile, reverts to the panel value in ~26 s) |
| `54` | room setpoint, night | integer C | confirmed, **write verified** (volatile, reverts to the panel value in ~26 s) |
| `26` | party mode flag (bit `04`) | `00` off, `04` on (bit `40` pulses every ~111 s) | read: follows the panel's party key after 6-12 s; **write accepted (ack 00) but recomputed within ~1.5 s**, so it is a status, not a switch; held writes every ~2.4 s on an idle boiler did not start heating |
| `55` | party room temperature | integer C | **confirmed**: `14` (20) -> `16` (22) after changing the party temperature on the panel; not volatile like the knob values (not yet tested for writes) |
| `65` | heating curve slope | /10 (`0E` = 1.4) | confirmed |
| `64` | heating curve shift | signed | confirmed (0) |
| `56` | max boiler (CH) temperature | integer C | confirmed (76, 75, 74), write works but is volatile (reverts in ~26 s) |
| `51` | operating mode | `03` heating+DHW, `00` DHW only (seen twice), `05` off | confirmed against the panel mode; write persistence not tested |
| `4D` | room temperature measured by the panel | /2 + 6 degC | **confirmed** against the panel display (21 and 28 degC); derived from `67`, recomputed with a delay |
| `67` | room temperature, fine resolution | (value + 39) / 8 degC | **confirmed**; **write works** (volatile, reverts at the next refresh) |
| `69`, `71` | calculated flow setpoint | /2 | hypothesis: follows room setpoints and curve (fell from 66 to 33 C when day/night were set to 11/10, to 20 C in DHW-only/off) |
| `22` | "burner status" per vito.xml | - | **no**: `00` both with burner running and off, `02` in other states |
| `44` | return temperature per vito.xml | - | **no**: always `FF` (probably no sensor) |
| `17` | burner hours per vito.xml (2 bytes) | - | read as single byte only, unverified |
| `B0` | pump speed per vito.xml | - | read ok (`31`), unit unknown |
| `3F` | error history entry 1 per vito.xml | - | read ok (`00`), encoding unknown |
| `41`, `63` | circuit M2 flow | /2 | `00`, circuit not present |

The room temperature measured by the panel has no entry for this device in the community file;
`4D` and `67` were found by scan diff, see [findings.md](findings.md).

Names and scales come from the community `vito.xml` for device ID 2053 (vcontrold); only the
rows marked confirmed were checked on this boiler.

## Scans in `data/`

- `physical_CB_full_coMax76.csv` / `..._coMax75.csv`: full `CB` scans 00-FF, burner running
  all the time; only `56` (76 -> 75) and noise changed.
- `eeprom_AE_full.csv`: `AE` scan; data only in `00-3F` (plus `BB BC BF`), rest `FF`.
  Address `32` shows empty in scans (answer arrives after the 0.4 s window); a single read gave `88`.
- `eeprom_AE_00-3F_coMax74.csv`: same block with C.O. max 74; identical to the 75 scan,
  i.e. the block does not contain that setting.
- `be_9E_full.csv`: `9E` scan, all `FF`.

## Burner status (found with burner_diff.py and a live watch)

| addr | OFF | ON | note |
| --- | --- | --- | --- |
| `27` | `00` | `02` | **used as burner status** (bit 02) |
| `23` | `20` | `24` | flips together with `27` |
| `28`, `3D` | `04` | `02` | same event |
| `73` | `04` | `05` | same event |
| `98` | `FB` | `FD` | same event |
| `77` | pulses `00`/`04` | pulses | not a status, ignore |

All six flipped within the same ~10 s window, about 10-18 s after the burner was heard switching
off (post-purge), so they look like one operating-state value mirrored in several places.
Burner modulation (power) is not in these bytes. Still to check: the ignition phases
(fan, spark, flame) and DHW-only operation.

