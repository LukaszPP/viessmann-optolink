# Findings and experiment log

What was measured on one Vitodens 200 WB2 (Comfortrol, GWG, device `2053`) between the first
read-out and the first week of running the MQTT bridge on a Raspberry Pi 3. Everything here is
an observation on **one** boiler. Hypotheses are marked as such.

Dates are 2026; the boiler had its panel knob at 6 degC (frost protection) in winter,
the house is not permanently occupied.

## 1. What works

| Capability | Result |
| --- | --- |
| Read-out over Optolink (4800 baud 8E2, one telegram per `05`) | works, see [datapoints.md](datapoints.md) |
| Write `01 C8 ADDR 01 VAL 04` -> `00` | works for `53`, `54`, `56`; the controller uses the value while it lasts |
| Raspberry Pi 3 bridge as a systemd service, MQTT discovery in Home Assistant | works; after a power cut everything is back about 40 s after the Pi boots |
| HA number/select/switch per setpoint (value, `knob`/`ha` policy, override on/off) | works, both policies verified on the boiler |
| Lowering a setpoint from HA while the panel knob is higher | works (10 degC from HA switched the burner off) |
| Burner status | address `27`, bit `02` (see section 4) |

## 2. Written values are volatile

- The controller re-reads its parameters from the panel about every **26 s**
  (`scripts/watch_addr.py` on `53`, `54`, `56`: written value stays, then jumps back to the
  panel value after 17-25 s; with a hold running, the pattern is hold / revert / hold in a 26 s rhythm).
- The panel never shows a written value. After an override is released, the panel value is back
  in 16-30 s.
- Looked for a persistent copy and found none: `AE` (only `00-3F` has data, not the setpoints),
  `9E` (all `FF`), `C5` (xram: no setpoint bytes), `43` and `33` (KM-BUS windows, no answer at all).
  The setpoints live in the panel.
- The bridge therefore **holds** a value: it re-writes it every ~2.4 s (every ~1.2 s with
  `HOLD_FAST=1`) and reads it back in between. A different read-back value means someone turned
  the knob: policy `knob` ends the override, policy `ha` keeps it. If the bridge dies, the
  override ends by itself within ~26 s (fail-safe).
- Assumption, not proven: the area behaves like RAM (values vanish without any write). The
  hold writes ~1500 times per hour per override (up to ~2400 with `HOLD_FAST`).

## 3. Remote heating with the knob at frost protection: does not work

Goal: leave the panel at 6/6 while away, raise the room setpoint remotely from HA (e.g. to 22)
before arrival, and have the panel return to 6 at departure. Roles are **not** inverted: the knob
stays the master, HA only raises.

| Knob (day and night) | HA override | House temperature | Result |
| --- | --- | --- | --- |
| 22 | none | - | no burner cycling |
| 6 | 22 | about 14.5 degC | burner starts and stops every 10-30 s, random, **not** phase-locked to the 26 s refresh; the short-cycle guard released the override after 6 changes in 300 s |
| 16 | 22 | about 14.5 degC | burner runs continuously for 3+ min, only slight modulation |
| 15 | 22 | 14.5 -> 15 degC | burner runs, modulates slowly about once a minute; **went out when an independent thermometer next to the controller showed 15 degC** |
| 16 | 22 | about 15 degC | burner runs, modulates as the house approaches 16 |
| 6, `HOLD_FAST=1` confirmed in the running process | 22 | about 15 degC | cycled again; guard fired about 2.5 min after the knob change |

Conclusions:

- Shortening the gap between hold writes (2.4 s -> 1.2 s) did **not** change the result at knob 6,
  so the gap after a panel refresh is not the cause. The controller reacts to the panel value
  within a second or so, and the effect is not periodic.
- Hypothesis that fits all rows: the burner request exists only while the setpoint the controller
  sees is **above the room temperature** (measured by the panel). At knob 6 the room is always
  warmer, so every moment with the panel value means "no demand". With knob K the override can
  heat the house to about K and not above. Not proven (the thermometer next to the controller is
  not the panel's own sensor, accuracy about 0.5 degC).
- Consequence: the knob is a **ceiling** for what the override can reach. "Knob at 6, raise
  remotely" does not work through `53`/`54`. Working layouts:
  1. knob = comfort level, HA lowers (roles inverted; not the wanted layout, and a dead bridge
     then heats at the knob level),
  2. a higher "away" knob value (costs gas in an empty house, the remote override then only adds
     a few degrees),
  3. find another way in (section 6).
- Not tested: knob 14, 12, 8 (the hypothesis predicts cycling below the room temperature).
- The bridge has a **short-cycle guard** (`CYCLE_LIMIT` burner state changes in `CYCLE_WINDOW`
  seconds while an override is active release all overrides), so a failed experiment ends itself.

## 4. Burner status

Found with `scripts/burner_diff.py` and live watching: `27` goes `00` -> `02` when the burner
runs. `23`, `28`, `3D`, `73`, `98` flip in the same event and look like one operating-state value
mirrored in several places. The bytes follow ~10 s after the audible fan start and ~10-18 s after
the audible shutdown. `77` pulses and is not a status. `22` (named burner status in the community
file) does **not** follow the burner on this unit. `27` fell to `00` when the panel was switched to
DHW-only with a high knob value (heating burner off); whether `27` shows the burner while it is
heating the tank is still to be checked.

## 5. Domestic hot water

- `42` is the DHW **actual** temperature and matches the panel (52 -> 23 degC while hot water was
  drawn). It is the **lower** tank sensor. The analog gauge on the tank touches the top, so it
  reads much higher (71 degC while `42` read 52 degC) and falls only when the tank is nearly used up.
- The DHW setpoint `5C` (`66` hex = 51 degC) is lower than that top reading; the tank was
  probably heated by the legionella function (to be checked on the panel).
- After 22:00 the DHW time program stops DHW heating; the lower sensor stays at its value.
  Mind scalding: the tank can hold much hotter water than the setpoint.

## 6. Open questions and ideas

- **Room temperature measured by the panel**: the community datapoint list for this controller has
  no entry for it. Plan: two `CB` scans (service stopped, about 5 min each), warm the panel
  sensor between them, diff. If found, test whether it is writable and whether the burner
  request follows it. An untested idea is to write a low room temperature next to the held
  setpoint so that "no demand" never appears, with HA as the thermostat. This changes how the
  controller sees the house; it needs careful testing and has no known precedent for GWG.
- **Muting the panel / priority for Optolink**: searched the web (openv wiki, forums, HA
  community, Viessmann documents). Found nothing for GWG. Newer controllers (P300 protocol) have
  an explicit external room setpoint that disables the remote control's setpoint; the GWG list
  only has a read-only state bit in xram `00` ("external operating mode switching"). Unplugging
  the panel is unexplored and may leave the boiler in an emergency mode or with a fault. Probing
  unknown command bytes without documentation is not recommended.
- Write persistence of `51` (operating mode) and `5C` (DHW setpoint): not tested.
- Check `27` during a DHW-only heating cycle (compare burner state history with `42`).
- Vitoconnect 100 does not detect this boiler (cause unknown: controller type or cable).
- Burner modulation (power) is not in the status bytes.

## 7. Pitfalls met while building it

- Use a stable port path (`/dev/serial/by-id/...`), the bridge reads its config only from the
  environment file (`/etc/optolink.env`, readable by root and the service user only).
- `HOLD_FAST` is only active if the line is present in that file **and** the service was restarted;
  check the live process with `sudo cat /proc/$(systemctl show -p MainPID --value optolink)/environ | tr '\0' '\n' | grep HOLD`.
- HA entity ids contain the device name (`viessmann_vitodens_200_wb2_...`); the MQTT discovery
  prefix in HA must be `homeassistant`.
- Only one program may use the serial port at a time: stop the service before running the scripts.
