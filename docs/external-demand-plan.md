# External demand contact: plan and checklist

Goal: heat the house remotely while the panel knobs stay at 6/6, using the boiler's own
external-demand input instead of fighting the panel with Optolink writes (see
[findings.md](findings.md), sections 3 and 7). Nothing here has been tried yet.

Sources: German service manual 5681389VSA00001 (2/2001, Comfortrol chapter pp. 65-80) and the
English North American manual `vitodens_200_lg_si.pdf` (viessmann.ca). Both texts are partly
garbled in the extraction (tables, wiring diagram). The English manual prints hex digits as
decimal pairs: `0A2` = `102`, `0A8` = `108`, `0C5` = `125`, `0C8` = `128`.

## What the manuals say

| Item | Value |
| --- | --- |
| Terminals | `X4.1 - X4.2` (external call for heat or external heating-program switching), board VR 20 |
| Enable | coding `011:000 -> 011:001`; for external demand also `027:000 -> 027:001` |
| `027` | `000` = external switching of the heating program, `001` = external call for heat |
| `0A2` / `102` | boiler water setpoint during external demand, default 75 degC, range 0-127, boiler maximum 82 degC |
| `0C5` / `125` | what pumps, burner and boiler temperature do during the demand, 000-011, default 000 (first output ON, boiler held at `0A2`); column headings unreadable |
| `0C8` / `128` | program switching contact: closed = heating and DHW off (default `001`), or on permanently (`000`) |
| `0A8` / `108` + jumper `X6` | external blocking (not needed) |
| xram `00` bit 0 | "external operating mode switching" state in `vito.xml`, maybe readable over Optolink as `C5` `00` |

Unknown: whether `X4.1-X4.2` is a potential-free low-voltage contact, its voltage, whether "X4" is
also the plug-in jumper of the 2-wire-bus module (jumpers X2-X4), which column of the `0C5` table is
the heating pump, and whether demand ignores the room temperature (probably, it heats to `0A2` until
the contact opens).

## Checklist for the first session

1. **Paperwork / photos** (send them): controller type plate, the wiring diagram (DE pp. 79-80,
   EN p. 69), the `0C5` table page (DE p. 74, EN p. 50), photos of the VR 20 board with its labels
   (X2, X3, X4, X4.1/X4.2, X6, jumpers fitted or not).
2. **Service menu, read only first.** Write down the original values of `011`, `027`, `0A2`/`102`,
   `0C5`/`125`, `0C8`/`128`, `0A8`/`108`, `019`, `020`, and the "burner hysteresis 4 K" entry
   (exact name and address). Note which notation the panel shows (`0A2` or `102`) and whether `011` and
   `027` exist at all.
3. **Measure, do not wire yet.** Boiler powered but nothing connected to `X4.1-X4.2`: DC and AC volts
   between the two terminals. Then power off and check the resistance and whether a jumper sits there.
   If it is anything but low voltage, stop and send a photo. The board carries mains nearby.
4. **Manual test with a wire, no relay.** Set `011:001`, `027:001`, a moderate `0A2` (for example 55 degC),
   leave `0C5` at 000, knobs at 6/6. Bridge the terminals for 1-2 minutes. Watch the pump (sound, pipe
   temperature), burner, boiler temperature and the radiators. Release the wire. Then restore the
   original codings if the result is bad.
5. **Watch over Optolink at the same time** (service stopped, no writes):
   `python3 scripts/watch_addr.py 150 CB 71,70,27,53` and, in another run,
   `python3 scripts/watch_addr.py 90 C5 00` to see whether bit 0 follows the contact.
   Looking for: does the burner stay on without the ~1 minute cuts, what `71` shows, does the DHW tank
   charge, does the room temperature limit anything.
6. **After release**: pump and burner stop, back to 6/6 behaviour, no error code, program switching
   (`027:000`) is no longer available (it was not used).

## Switching it from the Pi or an ESP32

Requirements: normally open dry contact (fail-safe = open), galvanic isolation, a time limit that
does not depend on Home Assistant or Wi-Fi, never closed after a reboot.

- **Switching element:** reed relay or a PhotoMOS-type opto relay if `X4` is a few volts and a few mA
  (to be confirmed by the measurement); a normal relay is fine for a clean dry contact. Coil or LED driven
  through a transistor, flyback diode on a coil.
- **ESP32 (recommended):** independent of the Pi (no SD card, no OS), local timer in firmware, restarts
  with the output off. ESPHome: switch with `restore_mode: ALWAYS_OFF` and an `on_turn_on` delay of the
  maximum time (for example 3 h), then turn off. If HA or Wi-Fi dies the timer still ends it. Place the
  ESP outside the metal boiler casing and run two thin wires to `X4`.
- **Pi GPIO:** possible with the Pi already next to the boiler (one program, the bridge can verify with
  `71`/`27`), but a hung Pi leaves the pin at its last level. A hardware timeout (monostable or an
  external watchdog) is then needed, so the ESP32 is simpler and safer.
- **HA side:** a script "heat before arrival" turns the switch on, a binary sensor shows burner and
  contact state, a warning card while the contact is closed, and an automation that turns it off
  after N hours and on arrival. The existing bridge keeps reading everything (burner, room
  temperature, `71`) and can later publish the contact state from xram if bit 0 works.

## If the contact does not work

1. Party key emulation (ESP32 + opto across the party key, closed loop through `26` bit `04`), see
   findings section 6.
2. Remote setpoint unit WS/RS (analog input on terminals 9-14, `020`, `019`): untried.
3. The existing Optolink override with `HOLD_FAST` and `OVERRIDE_MAX_MIN`, as documented in the
   README (about one cut per minute at knob 6).
