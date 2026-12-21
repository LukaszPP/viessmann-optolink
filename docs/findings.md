# Findings and experiment log

What was measured on one Vitodens 200 WB2 (Comfortrol, GWG, device `2053`) between the first
read-out and the first week of running the MQTT bridge on a Raspberry Pi 3. Everything here is
an observation on **one** boiler. Hypotheses are marked as such.

Dates are 2026; the boiler had its panel knob at 6 degC in winter (5 is the panel's frost-protection value; the owner keeps it 1 degC higher),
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

## 3. Remote heating with the knob at the low away setting (6 degC): does not work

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
  3. find another way in (section 7).
- Not tested: knob 14, 12, 8 (the hypothesis predicts cycling below the room temperature).

### What the shutdowns actually look like (watch of `71`, `70`, `27`, `53`, knob 6, `53`=22 held)

`71` is the calculated boiler setpoint (/2), `70` the boiler temperature (/2). With the knob value
in force `71` is 0 (no demand); with 22 it is 55-60 degC. Run of 120 s, reverts to the knob value
every ~24-26 s (rows marked revert):

| t [s] | `71` | `70` | `27` | `53` |
| --- | --- | --- | --- | --- |
| 10-22 | 55 degC | 25 | off | 22 (revert at ~16 s, `71` = 0 for that sample) |
| 34 | 55 | 23.5 | **on** | 22 |
| 40 | 55 | 28.5 | on | 6 (revert) |
| 45-57 | 55 | 28.5-33 | **off** | 22 |
| 63-110 | 60 | 31-35 | **on** for ~53 s | reverts at 63 and 87 did **not** stop it |
| 116 | **0** | 30.5 | on | 6 (revert, `71` recalculated to 0) |
| 122 | 60 | 30.5 | **off** | 22 |

- The boiler was at 25-35 degC while its setpoint was 55-60 degC, so the shutdowns are **not**
  thermal (not "boiler reached its setpoint").
- Both shutdowns follow, about 6 s later, a revert sample; two other reverts did not stop the
  burner. In the 116 s row `71` had been recalculated to 0. So the burner is cut when the controller
  happens to recalculate during the short window in which the knob value is in force, which makes
  the cycling **random** (10-30 s) instead of tied to the 26 s refresh. Hold writes in this run came
  only every ~5 s, so the window was long; `HOLD_FAST` shortens it.
- With `HOLD_FAST=1` and `CYCLE_LIMIT=10`, knob 6, override 22 (first 5 minutes of a 10-minute
  test, by ear): the burner died about every 60-90 s and relit after 4-5 s, against 10-30 s
  cycles before. No "short cycles" event, because fewer than 10 status changes fit in 300 s and
  because `27` is polled only every ~32 s and lags the real burner, so cuts of 4-5 s are mostly
  invisible in it.
- Measured later with the final `HOLD_FAST` (knob 6, override 22, house 17 degC, boiler 31 degC,
  so not thermal cycling): burner on for 1:46, 0:30, 0:50, 1:15, 1:40, each cut followed by a relight
  after about 4 s (by ear). Mean ~70 s between cuts, random 30-106 s; about 94% heating duty
  and roughly 50 cuts per hour. A cut is probably a single regulation stop, not a full lockout.
  An earlier stretch of the same test had cuts every ~30 s (small samples, rate varies).
- Reading `27` lags the real burner event by ~10 s, and after a cut the burner needs ~12-15 s
  before it restarts (fan sequence), so every hit costs about that long without heat.
- Consequence: the shorter the window, the fewer the shutdowns, but it cannot reach zero because at
  most one telegram fits per `05` (~1.2 s). Current `HOLD_FAST` writes on 18 of 20 telegrams.
  Whether this is good enough at knob 6 is open (see "Open questions").
- The bridge has a **short-cycle guard** (`CYCLE_LIMIT` burner state changes in `CYCLE_WINDOW`
  seconds while an override is active release all overrides), so a failed experiment ends itself.

### `71` (calculated boiler setpoint) cannot be held

Run: `watch_addr.py 180 CB 71,70,27,53 --write 53 22 --write 71 110 --hold 1`, service stopped.
Columns: `71` = calculated boiler setpoint /2, `70` = boiler temperature /2, `27` bit 0x02 = burner
(lags the real burner by ~10 s), `53` = day setpoint. In the reverted rows `53` read `07`, so this
run was at knob **7**, not 6 (not directly comparable with the knob-6 runs).

- While our `53` = 22 was in force, `71` always read `96` (150 = 75 degC), never the 110 we had just
  written (ack 00 every time). The controller recomputes `71` within seconds, so a direct write is
  overwritten. **Holding `71` does not work; idea dropped.**
- In reverted rows (`53` = 07) `71` was `28` (40 = 20 degC). In one row (67.5 s) `71` still showed
  96 with `53` = 07, so `71` follows the revert with a delay of a few seconds.
- At knob 6 `71` was 00 in the window with the knob value in force (earlier run and first row of the repeat), at knob 7 it is 20 degC. Hypothesis (unverified):
  20 degC is the minimum flow temperature (coding `038`, default 020). Why `71` is 00 at knob 6 but
  20 at knob 7 is unexplained (6 is an ordinary setting, 5 is frost protection).
- `70` rose from 25 to 35 degC in about 60 s, then fell to 32.5. `27` showed the burner on in 4 of
  12 samples (39-47 s, 67-75 s), off in between: the burner cycled roughly every 30 s here too. Both
  on-periods ended shortly after a revert row (46.4 s, 67.5 s), which fits a cut when `71` drops to
  20 degC while the boiler is at 30+ degC, but 7 s sampling cannot prove it.
- Open: why the burner starts at full power and then slows down. With `71` = 75 degC and the boiler
  at 25-35 degC a setpoint gap cannot explain the reduction. It may coincide with the revert window
  (`71` = 20 degC), but this was not verified.

#### Same test at knob 6 (override 20 instead of 22, `71` write still 110), 183 s

- `71` = 00 only in the first row (before any write). Afterwards it read `96` in **every** row,
  including the three revert rows (`53` = 06 at 67.4, 116.8, 145.1 s). Again no hold of `71`, and no
  drop of `71` was caught in a revert row this time (2 of 3 revert rows dropped at knob 7, 0 of 3 here;
  too few samples, and `71` follows the revert with a delay, so the sampling phase decides).
- Burner (`27`): on from ~30 s to ~65 s, one cut (3 s by ear at ~62.7 s, right before the revert row
  at 67.4 s; `27` showed 00 at 74.5 and 81.4 s because it lags and stays 00 longer than the audible
  outage), on again from 88.6 s to the end of the run at 183 s (>= 92 s) without a cut, although two more
  revert rows fell in that time (116.8, 145.1 s).
- So: 1 cut in 183 s at knob 6 against 2 cuts in 84 s at knob 7, with writes ~7 s apart in both
  runs. Not enough to say knob 6 is better; the cuts do not happen on every revert.
- Boiler `70` stayed at 26-37.5 degC (flat at 33.5 degC from 138 s to the end) with `71` = 75 degC.

#### Repeat at knob 6 (same command, override 20), interrupted at 132 s

Burner on/off by ear, read from the script clock: on 19, off 40, on 50, off 62, on 72, off 90,
on 100, off 112, on 123 s. That is 4 cuts in ~130 s: on 12-21 s, off ~10 s, period ~25-30 s.

- The cuts at 40, 62 and 90 s coincide with the three revert rows (`53` = 06 at 40.1, 61.3, 89.5 s);
  the cut at ~112 s fell between samples. Revert rows are 21 and 28 s apart (panel refresh).
- In two of the three revert rows `71` read **00** (40.1 and 89.5 s), the first direct samples of
  `71` = 0 in the window with the knob value in force, taken at the moment of a cut. In the third
  (61.3 s) `71` was still 96 and the burner went out about a second later.
- So the cut follows the window with the knob value in force, but not every window cuts (previous
  run: 1 cut in 183 s with the same command and write gaps; this run: a cut at every revert). The
  previous run was most likely luck, not an effect of knob 6 vs 7 or of the write gap. Hypothesis
  (unverified): the controller recalculates `71` only now and then, and a cut needs that
  recalculation to fall inside the window between the panel refresh and our next write, so the
  probability of a cut per refresh grows with the length of that window (up to ~7 s here, ~1-2 s in
  the bridge).

### Panel room temperature found: `67` (and derived `4D`)

Found with four `CB` scans (two cold, two with the panel sensor warmed by a hair dryer) and then
a live watch while it cooled, compared with the panel display:

- `4D` is the room temperature as the controller sees it: T = `4D` / 2 + 6 degC (0.5 degC steps).
- `67` is the same measurement with finer resolution: T = (`67` + 39) / 8 degC.
- Checked against the panel display at 21 degC (`4D` = `1E`) and 28 degC (`4D` = `2C`), and
  against the house at ~14.5 degC on a cold scan (`4D` = `11`). The panel sensor warms and cools
  slowly, so readings taken a few seconds apart can differ by about 1 degC.
- **`67` can be written** (ack `00`): writing 32 (= 8.9 degC) made `4D` follow to `06` (= 9 degC)
  within seconds. The value reverts at the next panel refresh like the setpoints (~20 s after the
  write). `4D` is derived from `67` and is recomputed with a delay.
- Above about 40 degC at the sensor `4D` read `00` and `67` read `FF` (out of range, same as the
  old scans). Setpoints did not change these values (write of `53` = 12 left `4D` alone).
- Not tested: whether the burner request follows the written room temperature. Since a refresh
  restores both the room value and the setpoint at the same moment, spoofing the room temperature
  alone is not expected to remove the shutdowns.

### First real pre-heat run (remote, HOLD_FAST, knob 6/6, override 24 degC)

Started 13:19, house 14.1 degC (panel sensor), 3 h limit (`OVERRIDE_MAX_MIN=180`). HA history of the
burner showed random on/off periods (resolution ~48 s, see pitfalls). After ~2 h 45 min the room
temperature had risen by only **0.4 degC**; with the knob at full demand the owner sees about
**1 degC per hour**, so the override delivers roughly 7 times less heat than its burner on-time
suggests. Likely cause (hypothesis, not yet measured): at every refresh window with the knob value in
force the controller lowers the modulation, not only sometimes cuts the burner, and needs time to
ramp up again, so the average power is a fraction of full. Other candidates to separate with data:
heating pump (`B0`, not read by the bridge) running intermittently, part of the heat going to the DHW
tank (`71` = 75 degC looks like a DHW charging setpoint), cold building mass. Conclusion for now:
the Optolink override at knob 6 is not usable as a pre-heat before arriving.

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

## 6. Party mode (Partybetrieb): investigated, closed

Idea: party heats to its own temperature, independent of the knob, and is a button rather than a
potentiometer, so it might be a latched state that Optolink could set while the knob stays at 6.
The Vitotronic 200 user manual describes party as heating to a separate, individually set party
temperature, ended by the next switch to normal room temperature or after 8 h at the latest, or
by pressing the key again; it also heats DHW and runs the circulation pump (a general manual,
not necessarily identical to this panel). `vito.xml` has no priority or mute address for device
2053 (142 commands checked); the only related one is the read-only xram `00` bit 0 ("external
operating mode switching"). It lists party (`2303`, `setBetriebPartyM1`), economy (`2302`) and a
party temperature (`2308`) without a GWG address for this device; since `2306/2307` map to
`53/54`, `55` looked like the party temperature.

What the experiments showed (service stopped, the owner pressed the panel's party key; the panel
needs a few seconds before anything reacts, also after changing the party temperature):

- **`55` is the party temperature**: `14` (20 degC) -> `16` (22 degC) after changing it on the
  panel, later `18` (24 degC). It stays after party ends (see datapoints).
- Party with knob 6/6: `53`/`54` stay 06 and nothing else in `50-57` changes. `71` went from `00`
  to `96` (75 degC) and stayed there, and the burner was on in all 8 samples (12 s apart, 82-164 s).
  The owner did not note whether it ran without interruptions, so this is not proof.
- **`26` bit `04` mirrors party**: `00` -> `04` 6-12 s after the key press, back to `00` 6-12 s
  after switching party off, unaffected by burner, pump, heat demand or the temperature change.
  It was found by comparing a scan with party on against a scan with the knobs at 22 and the burner
  running (burner, pump and demand differences drop out), then confirmed with a ~6 s watch. The DHW
  charging confounder was not excluded.
- Other differences that looked like candidates were pulses: `AC` = 01 every ~17.7 s, `25` bit `20`
  every ~35 s, `26` bit `40` rarely.
- **A write to `26` is not kept.** The controller acknowledges it (`ack=00`) and recomputes the byte
  within ~1.5 s. Writing `04` every ~6 s, and then every ~2.4 s (only `71` watched), with the boiler
  idle (`71` = `27` = 00, knob 6/6) did not start heating: `71` stayed 00 in all rows. The second run
  lasted 26 s (one panel refresh cycle), enough to rule out a fast reaction.
- Conclusion: `26` is a status computed from the real party state. The key press, its 8 h timer and
  the party flag are most likely kept by the panel, and there is no known address to set it
  remotely. A write over Optolink cannot replace the key.

Practical: party by key works as a manual pre-heat when arriving (heats DHW too), but not remotely.

Method notes for similar searches: compare a "feature on" scan with a scan in a state that has the
same side effects (here: burner and pump running through the knob), ignore addresses that differ
between two identical baselines, read `00-0F` of a scan with caution (an `05` there is a missed
sync, not data), then watch the few remaining addresses around the event with a short row time.

## 7. Open questions and ideas

- **Room temperature**: found (`67`, `4D`, section 3). Open: does the burner request depend on
  it (write a low `67` next to a held setpoint)? A refresh restores both together, so a benefit is
  doubtful.
- **Service coding as a fix**: the Comfortrol coding table in the WB2 service manual (2/2001
  edition, not necessarily identical to this unit) has no burner hysteresis or minimum
  run/pause time. Candidates to try on the panel: `038` (minimum flow temperature in heating
  mode, default 20, range 20-127), though the measured shutdowns are not thermal. A "room
  temperature hysteresis" of +-0.5 to +-4 K exists for the clock-thermostat service position.
  Record the original values before changing any coding.
- **Muting the panel / priority for Optolink**: searched the web (openv wiki, forums, HA
  community, Viessmann documents). Found nothing for GWG. Newer controllers (P300 protocol) have
  an explicit external room setpoint that disables the remote control's setpoint; the GWG list
  only has a read-only state bit in xram `00` ("external operating mode switching"). Unplugging
  the panel is unexplored and may leave the boiler in an emergency mode or with a fault. Probing
  unknown command bytes without documentation is not recommended.
- **External demand contact (found later, not tried):** the Comfortrol chapter of the WB2 service
  manual (5681389VSA00001, 2/2001, pp. 72-77, text partly garbled in the extraction, check the
  pages) describes a hardware input for external demand ("Externe Anforderung bauseits"): coding
  `011:000 -> 011:001` and `027:000 -> 027:001`; `0A2` = boiler water setpoint during external
  demand (default 75 degC, range 0-127, boiler maximum 82 degC); `0C5` (0-11, default 000) chooses
  what pumps, burner and boiler temperature do during the demand. A second input, external
  operating-program switching ("Telefonkontakt", `011:001`, `0C8`: closed = heating and DHW off by
  default, or `0C8:000` = permanently on), uses the knob values again and would not help. The German
  text names no terminals (wiring diagram pp. 79-80 is an image). The English North American manual
  (`vitodens_200_lg_si.pdf` on viessmann.ca, same functions) does: coding `011:001` = "external call
  for heat or external switching of heating program active at **X4.1 - X4.2**"; `027:000` = external
  switching of the heating program, `027:001` = external call for heat; field-supplied external
  demand needs `011:001` and `027:001`; external disable uses plug-in jumper `X6`. It prints hex digits
  as decimal pairs, so `0A2` = `102` (75 degC, 0-127, max 82), `0A8` = `108` (external blocking), `0C5` =
  `125` (external demand behaviour, default 000 = first output ON, boiler held at `102`; the column
  headings of that table are unreadable in the extracted text). Not stated anywhere: whether X4.1-X4.2
  is potential-free, its voltage, and whether "X4" is only the terminal pair or also the plug-in
  jumper X4 of the 2-wire-bus module (check the board and the wiring diagram, measure before wiring).
  Idea: a relay contact (normally open,
  with a time limit) driven from HA closes the demand input, so the boiler heats independently of the
  knob and the room setpoint. To check first: terminals, which `0C5` value runs the heating pump,
  what the original codings are (write them down before changing anything). Also in the manual:
  remote controls WS/RS (`020`, `019`) on terminals 9-14 as analog room setpoint / sensor inputs.
  The xram bit `00` bit 0 ("external operating mode switching" in `vito.xml`) probably reads one of
  these contacts.
- **Party mode (Partybetrieb)**: investigated, no remote trigger found, see section 6. Untested
  leftovers: `11`, `75` and `38` (took other values only with party on, probably recomputed).
- Write persistence of `51` (operating mode) and `5C` (DHW setpoint): not tested.
- Check `27` during a DHW-only heating cycle (compare burner state history with `42`).
- Vitoconnect 100 does not detect this boiler (cause unknown: controller type or cable).
- Burner modulation (power) is not in the status bytes.

## 8. Pitfalls met while building it

- Use a stable port path (`/dev/serial/by-id/...`), the bridge reads its config only from the
  environment file (`/etc/optolink.env`, readable by root and the service user only).
- **Burner statistics from HA or the journal are coarse.** With `HOLD_FAST` the bridge reads byte `27`
  on 4 of 8 spare slots, one spare slot per 20 telegrams (~24 s), so about every 48 s; every "off"
  sample then shows as a ~48 s grey bar (all gaps in the HA history are multiples of ~48 s), and a
  cut of 3-5 s is usually missed entirely. Byte `27` itself also lags the real burner by ~10 s and
  hides short cuts. The number of grey bars is a lower bound, the on-fraction is not exact. Only
  listening at the boiler gave the real cut lengths (relight after ~3-5 s).
- `HOLD_FAST` is only active if the line is present in that file **and** the service was restarted;
  check the live process with `sudo cat /proc/$(systemctl show -p MainPID --value optolink)/environ | tr '\0' '\n' | grep HOLD`.
- HA entity ids contain the device name (`viessmann_vitodens_200_wb2_...`); the MQTT discovery
  prefix in HA must be `homeassistant`.
- Only one program may use the serial port at a time: stop the service before running the scripts.
