# Home Assistant: pre-heat with the panel knob left at the low away setting (6 degC)

Entity ids contain the device name. The ids below are what Home Assistant generated for the
discovery names (`Piec ...` on the device "Viessmann Vitodens 200 WB2"); check yours in
Settings > Devices and adjust if they differ.

Set `OVERRIDE_MAX_MIN=180` and `HOLD_FAST=1` in `/etc/optolink.env` (and `CYCLE_LIMIT=10`), then
`sudo systemctl restart optolink`. Setting the number starts the override; the switch turns it off.

Which setpoint to use: the time program switches between the day (`53`) and the night (`54`)
setpoint. The override only holds what you set, so use the one that is active now. Holding both at
once doubles the gap between writes and makes burner cuts more frequent.

## Scripts (Settings > Automations > Scripts > edit in YAML)

```yaml
dogrzej_przed_przyjazdem_dzien:
  alias: Dogrzej przed przyjazdem (dzień)
  sequence:
    - action: number.set_value
      target:
        entity_id: number.viessmann_vitodens_200_wb2_piec_nastawa_dzien
      data:
        value: 22

dogrzej_przed_przyjazdem_noc:
  alias: Dogrzej przed przyjazdem (noc)
  sequence:
    - action: number.set_value
      target:
        entity_id: number.viessmann_vitodens_200_wb2_piec_nastawa_noc
      data:
        value: 22

zakoncz_dogrzewanie:
  alias: Zakończ dogrzewanie (panel przejmuje)
  sequence:
    - action: switch.turn_off
      target:
        entity_id:
          - switch.viessmann_vitodens_200_wb2_piec_nadpisanie_dzien
          - switch.viessmann_vitodens_200_wb2_piec_nadpisanie_noc
```

## Warning card while an override is on (dashboard > edit > card > manual)

```yaml
type: conditional
conditions:
  - condition: or
    conditions:
      - condition: state
        entity: switch.viessmann_vitodens_200_wb2_piec_nadpisanie_dzien
        state: "on"
      - condition: state
        entity: switch.viessmann_vitodens_200_wb2_piec_nadpisanie_noc
        state: "on"
card:
  type: vertical-stack
  cards:
    - type: markdown
      content: >
        **Zdalne ogrzewanie włączone.** Piec grzeje wg nastawy z HA, nie z pokrętła.
        Skończy się samo po 3 h albo po przekręceniu pokrętła. Po przyjeździe ustaw pokrętło
        ręcznie i wyłącz nadpisanie.
    - type: button
      name: Zakończ dogrzewanie
      icon: mdi:radiator-off
      tap_action:
        action: perform-action
        perform_action: switch.turn_off
        target:
          entity_id:
            - switch.viessmann_vitodens_200_wb2_piec_nadpisanie_dzien
            - switch.viessmann_vitodens_200_wb2_piec_nadpisanie_noc
```

The button switches both overrides off directly (not through the script): Home Assistant derives a
script's entity id from its name when it is created (e.g. `script.zakoncz_dogrzewanie_panel_przejmuje`),
so a hard-coded `script.zakoncz_dogrzewanie` may not exist. Check ids in Developer tools > States.

## Control and history card

```yaml
type: vertical-stack
cards:
  - type: entities
    title: Dogrzewanie przed przyjazdem
    entities:
      # use the real ids of your scripts here (Developer tools > States, filter 'script.')
      - entity: script.dogrzej_przed_przyjazdem_dzien
      - entity: script.dogrzej_przed_przyjazdem_noc
      - entity: script.zakoncz_dogrzewanie
      - entity: number.viessmann_vitodens_200_wb2_piec_nastawa_dzien
      - entity: number.viessmann_vitodens_200_wb2_piec_nastawa_noc
      - entity: sensor.viessmann_vitodens_200_wb2_piec_zdarzenie
  - type: history-graph
    hours_to_show: 6
    entities:
      - entity: sensor.viessmann_vitodens_200_wb2_piec_temperatura_pomieszczenia
      - entity: sensor.viessmann_vitodens_200_wb2_piec_temperatura_kotla
      - entity: binary_sensor.viessmann_vitodens_200_wb2_piec_palnik
```

The room temperature sensor is the panel's own, which sits in the room (about 2 degC above a
separate thermometer on the cold start in our tests); it updates about every 96 s while an
override is on. The burner sensor lags the real burner by ~10 s and misses cuts of a few seconds.
