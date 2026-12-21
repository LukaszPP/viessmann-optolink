# Viessmann Vitodens 200 WB2 (Comfortrol, GWG) over Optolink

Local read **and write** access to an old Viessmann Vitodens 200 WB2 (Comfortrol panel,
protocol GWG, device `GWG_VBEM`, ID `2053`) using a DIY Optolink head, Python and MQTT
(Home Assistant). No cloud, no ESP needed.

Everything below was verified on **one** boiler unless marked otherwise. Treat other units
with care and start read-only. Measurements, the experiment log and the open questions are in
[docs/findings.md](docs/findings.md).

**Short version of what works and what does not:** read-out, writes (volatile, held by the
bridge), HA control with the panel knob in charge, and burner status work. A remote raise
only keeps the burner running while the house is colder than the knob value, so "panel at
the low away setting (6 degC), heat remotely" does **not** work (see
[Known limitation](#known-limitation-remote-heating-with-the-knob-at-the-low-away-setting)).
The panel's party mode (own temperature, not the knob) was also investigated as a way around it:
`55` is the party temperature and `26` bit `04` mirrors the party state, but the real trigger
stays in the panel and cannot be set over Optolink (see
[docs/findings.md](docs/findings.md), section 6).

## Hardware

- Genuine Viessmann Optolink cable or DIY optical head: 940 nm IR LED + daylight-filtered phototransistor, 3d printed holder, light-tight
  divider between LED and phototransistor, on a 3.3 V USB-UART adapter.
- Serial: **4800 baud, 8 data bits, even parity, 2 stop bits**.
- Reference circuit (no inversion needed): phototransistor collector -> RX with a 4.7-10 kOhm
  pull-up to 3.3 V, emitter to GND. LED: 3.3 V -> ~100 Ohm -> anode, cathode -> TX
  (UART idle high = LED off). Optional PNP driver for ~20-30 mA.
- Sanity checks that worked: pointing TX LED at the RX phototransistor loops bytes back;
  on the boiler, RX shows `05` about every 1.2 s.
- The Vitoconnect 100 (OPTO1) did **not** detect this boiler with the DIY cable. Viessmann's
  compatibility lists name only Vitotronic 200 types (HO*/KW*); whether the cause is the
  unsupported controller or the cable was not determined.

## Protocol (GWG) as observed

- The controller sends `05` (ENQ) periodically. A telegram must be sent **immediately** after
  an `05` (tens of ms); only one telegram per `05`.
- Frame: `01 TYPE ADDR LEN [DATA...] 04`, 1-byte address.
- Reads: `01 CB ADDR 01 04` (physical) works for all datapoints below. `01 C7 F8 04 04`
  (virtual read) returns the device ID `20 53 01 2B`.
- **Write (verified): `01 C8 ADDR 01 VALUE 04` -> boiler answers `00`**, read-back shows the new
  value and the boiler reacts (see below). `04` comes after the data.
- Address spaces are per access type (`CB` physical, `C7` virtual, `AE` eeprom, `9E` be).
- Public references: openv wiki `Protokoll-GWG`, VitoWiFi, esphome_vitohome.

## Verified datapoints (physical, `CB`)

See [docs/datapoints.md](docs/datapoints.md).

## Writing

- Write frame: `01 C8 ADDR 01 VAL 04`, the controller acknowledges with `00`.
- **Written values are volatile.** The controller refreshes its parameters from the panel about
  every 26 s, so a value written over Optolink only lasts until the next refresh (measured with
  `scripts/watch_addr.py` on `53`, `54` and `56`). While it lasts, the controller uses it:
  writing 6 to `53` switched the burner off, 27 started it again.
- The panel does **not** display written values and the knob value is what the controller
  returns to. Nothing in `AE`, `9E`, `C5`, `43` or `33` holds a persistent copy of the setpoints
  (scans in [data/](data/); `43` and `33` do not answer at all): the real store is in the panel.
- To make a value stick, the bridge holds it (re-writes right after each refresh). Verified on the
  boiler for `53` (day) and `54` (night): hold works, releasing it returns to the panel value
  within ~30 s, `knob` and `ha` policies behave as described below.
- `56` (C.O. max) was written and reverts the same way. Not tested: `5C`, `51`.
- esphome_vitohome's notes state that on GWG only EEPROM/BE types are writable and that the
  position of the `04` byte in write frames is unconfirmed. On this unit physical write
  (`C8`) with `04` last works.
- Hold re-writes assume the written area is RAM (values vanish without any write). Not proven.

## Known limitation: remote heating with the knob at the low away setting

Wanted: panel knob at 6/6 while away (5 is the panel's frost-protection value; the owner keeps
it 1 degC above that), raise the room setpoint from HA (e.g. 22) before arriving. Measured on the boiler: with knob 6 and a held override of 22 the burner starts and
stops every 10-30 s (random, not tied to the 26 s refresh), also with `HOLD_FAST=1`. With knob 16
or 15 and the house at 14.5-15 degC the burner runs steadily; at knob 15 it went out when the
house reached 15 degC. Hypothesis: the burner is requested only while the setpoint the controller
sees is above the room temperature, so the knob acts as a ceiling for the override. Details,
the table of runs and the options are in [docs/findings.md](docs/findings.md). Lowering a
setpoint from HA below the knob works fine.

Cause of the cuts (measured): while the knob value is in force between a panel refresh and our next
write, the controller sometimes recalculates the boiler setpoint (`71`) to 0 (knob 6) or to 20 degC
(knob 7), and the burner stops. This is random: it hit every refresh in one run and one in seven in
another, with the same writes. `71` itself cannot be held by writing it (the controller recomputes it
within seconds). The panel's party mode would avoid the problem, but it can only be started with the
panel key.

Measured pre-heat (knob 6/6, override 24 degC, 3 h, house 14.1 degC): +0.4 degC, while the knob at full demand
gives about 1 degC per hour. The override at knob 6 is therefore not a practical way to pre-heat a cold house;
see [docs/external-demand-plan.md](docs/external-demand-plan.md) for the next idea.

With the final `HOLD_FAST` the cycling at knob 6 becomes tolerable for a short "heat before arrival"
session: the burner is cut about every 70 s on average and relights after ~4 s (about 94% heating
duty). Combine it with `OVERRIDE_MAX_MIN` so that the override cannot stay on by accident. It is not
meant as a permanent mode (about 50 burner starts per hour).

Next idea, not tried yet: the boiler's own external-demand contact (`X4.1-X4.2`, codings `011`, `027`,
`0A2`), see [docs/external-demand-plan.md](docs/external-demand-plan.md).

See [docs/home-assistant.md](docs/home-assistant.md) for dashboard cards and scripts (pre-heat, cancel,
warning while an override is on).

## Scripts

| Script | Purpose |
| --- | --- |
| `scripts/test_enq.py` | prints raw bytes for 5 s (expect `05` every ~1.2 s) |
| `scripts/read_id.py` | reads the device ID |
| `scripts/read_addr.py` | read bytes: `python read_addr.py CB 6F 70 42` |
| `scripts/scan_range.py` | scan an address range into CSV |
| `scripts/diff_scans.py` | diff two scans, or two baselines plus one changed scan |
| `scripts/write_addr.py` | careful single write (dry run by default) |
| `scripts/burner_diff.py` | from two OFF and two ON scans, lists addresses that follow the burner state |
| `scripts/watch_addr.py` | poll addresses over time, optionally after one write (shows when the controller reverts a value) |
| `scripts/optolink_mqtt.py` | MQTT bridge: reads, guarded writes of the day (and optionally night) setpoint with hold, knob-vs-HA conflict events, burner short-cycle guard |

Set the port with `OPTOLINK_PORT` (default `COM10`; on a Pi use `/dev/serial/by-id/...`).
`optolink_mqtt.py` is configured only through environment variables (see below).
Only one program may use the port at a time. `pip install -r requirements.txt`.

### MQTT bridge (Raspberry Pi + Home Assistant)

**Observed:** the controller refreshes its parameters from the panel about every 26 s, so a value
written over Optolink only lasts until the next refresh (measured with `scripts/watch_addr.py`;
the day/night setpoints and C.O. max all behave like this, and none of the address spaces
`AE`, `9E`, `C5`, `43`, `33` holds a persistent copy). The real store is in the panel.
So the bridge *holds* a value set from HA: while an override is active it re-writes the held
value every ~2.4 s (every ~1.2 s with `HOLD_FAST=1`, so the gap in which the controller sees the
panel value is only 1-2 s) and reads it back in between to notice knob changes (a knob turn is therefore detected with some
delay, typically within a minute or two). The value is volatile, so when the bridge stops the
override ends by itself within ~26 s and the panel is in charge again.

Topics (prefix `viessmann`, change with `MQTT_PREFIX`):

- `viessmann/<name>` state (the held value while an override is active),
  `viessmann/raw/<name>` what the boiler actually reports,
  `viessmann/set/<name>` command (starts an override),
  `viessmann/override/<name>` `ON` re-asserts the last HA value, `OFF` returns control to the panel,
  `viessmann/policy/<name>` `knob` (default: turning the panel knob ends the override) or
  `ha` (the override stays, the new knob value is only reported),
  `viessmann/event`, `viessmann/status` (`online`/`offline`, also the MQTT last will).
- Home Assistant MQTT discovery is published automatically: temperature sensors, mode,
  last event, and for the day setpoint a `number`, a `select` (knob / ha), an override `switch`
  and a "boiler reading" sensor. Set the HA MQTT discovery prefix to `homeassistant`.
- Guards: allowed range (5-30 degC; 5 is the factory frost-protection setpoint), minimum gap
  and hourly cap for user writes, a separate hourly cap for hold re-writes
  (`HOLD_MAX_PER_HOUR`, default 2000, or 3000 with `HOLD_FAST`; a normal hold needs about 1500
  writes per hour), the override is dropped after 5 consecutive failed hold writes, queued writes
  are dropped when the serial link breaks.
- `HOLD_FAST=1` (experimental, default off): writes on 18 of every 20 telegrams (gap after a panel
  refresh about 0.6 s on average, up to 1.2 s) instead of every second one. Shutdowns happen when the
  controller recalculates inside that gap, so a shorter gap makes them rarer but not impossible.
  Sensor readings refresh much more slowly while it runs (burner status about every 48 s, panel room
  temperature about every 96 s, boiler temperature about every 3 min, every other sensor only about
  every 15 minutes). Consider `CYCLE_LIMIT=10` so that an occasional cut does not
  release the override. The burner status byte `27` lags the real burner by ~10 s, so cuts of
  a few seconds are **not visible** in it (and not to the cycle guard): count them by ear.
- `OVERRIDE_MAX_MIN=N` releases every override automatically after N minutes (default 0 = off),
  e.g. `120` for "heat before arrival". Every burner status change is logged as `PALNIK ON/OFF`. Note the resolution: with `HOLD_FAST` the
  burner status is read only every ~48 s, and byte `27` hides cuts of a few seconds, so the log and the
  HA history show a lower bound of the cuts, with every "off" sample drawn about 48 s wide.
- The night setpoint (`54`) is read-only until you enable it with `WRITE_NIGHT=1`, after
  testing it by hand with `scripts/write_addr.py`.
- Burner short-cycle guard: raising a setpoint far above a low panel value (e.g. knob at 6 and
  HA at 22) makes the burner start and stop every 10-30 s (see the known limitation above). If
  the burner status changes `CYCLE_LIMIT` (6) times within `CYCLE_WINDOW` (300 s) while an
  override is active, all overrides are released and the panel is in charge again. Keep the
  knob at or above the level you want to reach when you heat remotely.
- Hold re-writes assume the written area is RAM (the values vanish without any write, so they
  are very likely not flash). This is not proven.

Install on the Pi (needs the Optolink head on USB and a Mosquitto broker with the MQTT
integration enabled in HA):

```bash
git clone https://github.com/LukaszPP/viessmann-optolink && cd viessmann-optolink
sudo bash deploy/install.sh
sudo nano /etc/optolink.env      # port, broker, credentials
sudo systemctl enable --now optolink
journalctl -u optolink -f
```

Find the stable port name with `ls /dev/serial/by-id/`. Test the logic without hardware:
`python tests/test_bridge.py`. The logic is tested against mocks, and the setpoint write/hold,
the `knob`/`ha` policies and the burner guard were verified on the boiler. Settings in
`/etc/optolink.env`: `OPTOLINK_PORT`, `MQTT_HOST`, `MQTT_PORT`, `MQTT_USER`, `MQTT_PASS`,
`MQTT_PREFIX`, `WRITE_NIGHT`, `HOLD_MAX_PER_HOUR`, `HOLD_FAST`, `OVERRIDE_MAX_MIN`, `CYCLE_LIMIT`, `CYCLE_WINDOW`.
After editing the file restart the service (`sudo systemctl restart optolink`).

## Safety

Reads are low-risk. Writes can leave you without heat or hot water if you use the wrong
address or value. Note the original value first, change one thing at a time, and restore it.

## License

MIT, see [LICENSE](LICENSE).
