# Viessmann Vitodens 200 WB2 (Comfortrol, GWG) over Optolink

Local read **and write** access to an old Viessmann Vitodens 200 WB2 (Comfortrol panel,
protocol GWG, device `GWG_VBEM`, ID `2053`) using a DIY Optolink head, Python and MQTT
(Home Assistant). No cloud, no ESP needed.

Everything below was verified on **one** boiler unless marked otherwise. Treat other units
with care and start read-only.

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

- `53` (room setpoint, day) was written `26 -> 27 -> 26` and `26 -> 6 -> 27`: read-back matched
  every time; at 6 the burner switched off, at 27 it started again after a while.
- The panel does **not** display values written over Optolink (the knob shows its own copy),
  and turning the knob overwrites them.
- Not verified: write to `54`, `5C`, `51`, `56`.
- esphome_vitohome's notes state that on GWG only EEPROM/BE types are writable and that the
  position of the `04` byte in write frames is unconfirmed. On this unit physical write
  (`C8`) with `04` last worked, and the EEPROM block `00-3F` holds no setpoints (scans in
  [data/](data/)): `AE` reads are static, `9E` returns `FF` everywhere.
- Writes land in controller memory with a limited number of cycles. Never write in a loop.

## Scripts

| Script | Purpose |
| --- | --- |
| `scripts/test_enq.py` | prints raw bytes for 5 s (expect `05` every ~1.2 s) |
| `scripts/read_id.py` | reads the device ID |
| `scripts/read_addr.py` | read bytes: `python read_addr.py CB 6F 70 42` |
| `scripts/scan_range.py` | scan an address range into CSV |
| `scripts/diff_scans.py` | diff two scans, or two baselines plus one changed scan |
| `scripts/write_addr.py` | careful single write (dry run by default) |
| `scripts/watch_addr.py` | poll addresses over time, optionally after one write (shows when the controller reverts a value) |
| `scripts/optolink_mqtt.py` | MQTT bridge: reads, guarded writes of `pokoj_dzien`, knob-vs-HA conflict events |

Set the port with `OPTOLINK_PORT` (default `COM10`; on a Pi use `/dev/serial/by-id/...`).
`optolink_mqtt.py` is configured only through environment variables (see below).
Only one program may use the port at a time. `pip install -r requirements.txt`.

### MQTT bridge (Raspberry Pi + Home Assistant)

**Observed:** the controller refreshes its parameters from the panel about every 26 s, so a value
written over Optolink only lasts until the next refresh (measured with `scripts/watch_addr.py`;
the day/night setpoints and C.O. max all behave like this, and none of the address spaces
`AE`, `9E`, `C5`, `43`, `33` holds a persistent copy). The real store is in the panel.
So the bridge *holds* a value set from HA: it reads the held address every ~2.4 s and rewrites
it right after the controller reverts it. The value is volatile, so when the bridge stops the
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
  (`HOLD_MAX_PER_HOUR`, default 400), the override is dropped after 5 consecutive failed hold
  writes, queued writes are dropped when the serial link breaks.
- The night setpoint (`54`) is read-only until you enable it with `WRITE_NIGHT=1`, after
  testing it by hand with `scripts/write_addr.py`.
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
`python tests/test_bridge.py`. The bridge is tested against mocks, not yet on the boiler.

## Safety

Reads are low-risk. Writes can leave you without heat or hot water if you use the wrong
address or value. Note the original value first, change one thing at a time, and restore it.

## License

MIT, see [LICENSE](LICENSE).
