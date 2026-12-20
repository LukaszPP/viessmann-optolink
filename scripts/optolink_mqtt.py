"""Optolink (GWG_VBEM) <-> MQTT bridge for Home Assistant.

Reads confirmed datapoints, publishes them to MQTT (with HA MQTT discovery) and accepts
guarded writes of the room setpoints.

How setpoints work (observed on the boiler):
The controller refreshes its parameters from the panel about every 26 s, so a value written
over Optolink only lasts until the next refresh. To make an HA setting stick the bridge holds
it: it keeps reading the held address and rewrites it right after the controller reverts it
("override"). The value is volatile, so the override ends by itself (within ~26 s) when the
bridge stops.
- <prefix>/set/<name>      start an override with this value (guarded: range, min gap, per hour)
- <prefix>/override/<name> ON re-asserts the last HA value, OFF returns control to the panel
- <prefix>/policy/<name>   knob (default): turning the panel knob ends the override;
                           ha: the override stays, the new knob value is only reported
- while an override is active the bridge writes the held value every ~2.4 s (blind writes, so
  the gap in which the controller sees the panel value stays short) and reads it back in between;
  normal sensor reads continue at a lower rate
- hold writes have their own cap (HOLD_MAX_PER_HOUR) and are dropped after repeated failures
- burner short-cycle guard: if the burner status changes CYCLE_LIMIT times within CYCLE_WINDOW
  seconds while an override is active, all overrides are released (the panel takes over)

Configuration is read from environment variables (see deploy/optolink.env.example).
"""
import json
import os
import queue
import signal
import sys
import time

import paho.mqtt.client as mqtt
import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
BROKER = os.environ.get("MQTT_HOST", "127.0.0.1")
BROKER_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER") or None
MQTT_PASS = os.environ.get("MQTT_PASS") or None
PFX = os.environ.get("MQTT_PREFIX", "viessmann")
WRITE_NIGHT = os.environ.get("WRITE_NIGHT", "0") == "1"   # enable only after a manual write test

# (name, address, signed, divisor) -- read with type CB (physical)
READS = [
    ("temp_zewnetrzna", 0x6F, True, 2),
    ("temp_kociol", 0x70, False, 2),
    ("temp_cwu", 0x42, False, 2),
    ("cwu_zadana", 0x5C, False, 2),
    ("pokoj_dzien", 0x53, False, 1),
    ("pokoj_noc", 0x54, False, 1),
    ("krzywa_nachylenie", 0x65, False, 10),
    ("krzywa_przesuniecie", 0x64, True, 1),
    ("co_max", 0x56, False, 1),
    ("tryb_kod", 0x51, False, 1),
    ("stan_palnika", 0x27, False, 1),   # 00 = burner off, bit 02 set = burner running (observed)
    ("temp_pokoj", 0x67, False, 8),     # panel room temperature = (raw + 39) / 8 degC; FF = out of range
]
MODES = {0x00: "tylko_cwu", 0x03: "co_cwu", 0x05: "off"}

# writable setpoints: name -> (min, max, write enabled)
SETPOINTS = {
    "pokoj_dzien": (5, 30, True),
    "pokoj_noc": (5, 30, WRITE_NIGHT),
}

MIN_GAP = 30             # s between user writes of the same setpoint
MAX_PER_HOUR = 12        # user writes per hour in total
HOLD_FAST = os.environ.get("HOLD_FAST", "0") == "1"       # write on almost every telegram (~1.2 s gap, experimental)
HOLD_MAX_PER_HOUR = int(os.environ.get("HOLD_MAX_PER_HOUR", "3500" if HOLD_FAST else "2000"))  # override re-writes per hour
OVERRIDE_MAX_MIN = int(os.environ.get("OVERRIDE_MAX_MIN", "0"))  # auto-release an override after N minutes (0 = off)
CYCLE_LIMIT = int(os.environ.get("CYCLE_LIMIT", "6"))      # burner on/off changes ...
CYCLE_WINDOW = int(os.environ.get("CYCLE_WINDOW", "300"))  # ... within this many seconds
HOLD_FAIL_LIMIT = 5      # consecutive failed hold writes before the override is dropped
ENQ_TIMEOUT = 30         # s without ENQ (05) before the link is declared broken
MISS_LIMIT = 10          # consecutive empty answers before status goes offline

ADDR = {n: a for n, a, _, _ in READS}
last_seen, last_write = {}, {}
override = {}            # name -> value HA wants held
override_since = {}      # name -> start time of the current override
panel_val = {}           # name -> last value the panel itself had (what the controller reverts to)
last_desired = {}        # name -> last value HA asked for (for override ON)
hold_fail = {}
hold_log = []
policy = {n: "knob" for n in SETPOINTS}
write_log = []
write_q = []             # [(name, value, is_hold)]
verify = []              # [(name, value)] after a user write acked with 00
slot = 0                 # position in the 4-slot fast-hold pattern
widx = 0                 # round robin over held names (writes)
rdx = 0                  # round robin over held names (reads)
fast_tick = 0            # counts the burner/sensor slot in HOLD_FAST
nslot = 0                # alternates burner read / normal rotation in the pattern
ridx = 0
burner_on = None
burner_changes = []
cmds = queue.Queue()
link_ok = False
misses = 0

DEVICE = {
    "identifiers": ["viessmann_wb2_optolink"],
    "name": "Viessmann Vitodens 200 WB2",
    "manufacturer": "Viessmann",
    "model": "Vitodens 200 WB2 (GWG_VBEM 2053)",
}
SENSORS = [
    ("temp_zewnetrzna", "temperatura zewnętrzna", "temperature"),
    ("temp_kociol", "temperatura kotła", "temperature"),
    ("temp_pokoj", "temperatura pomieszczenia", "temperature"),
    ("temp_cwu", "temperatura CWU", "temperature"),
    ("cwu_zadana", "CWU zadana", "temperature"),
    ("co_max", "C.O. maksymalna", "temperature"),
    ("krzywa_nachylenie", "krzywa nachylenie", None),
    ("krzywa_przesuniecie", "krzywa przesunięcie", None),
]

try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
except AttributeError:          # paho-mqtt 1.x
    client = mqtt.Client()


class NoEnq(Exception):
    pass


def event(msg):
    print("EVENT:", msg, flush=True)
    client.publish(f"{PFX}/event", msg)


def set_link(ok):
    global link_ok
    if ok != link_ok:
        link_ok = ok
        client.publish(f"{PFX}/status", "online" if ok else "offline", retain=True)


def publish_discovery():
    base = {"availability_topic": f"{PFX}/status", "device": DEVICE}

    def put(component, key, cfg):
        cfg = {**base, "unique_id": f"viessmann_wb2_{key}", **cfg}
        client.publish(f"homeassistant/{component}/viessmann_wb2/{key}/config",
                       json.dumps(cfg, ensure_ascii=False), retain=True)

    for key, label, dclass in SENSORS:
        cfg = {"name": f"Piec {label}", "state_topic": f"{PFX}/{key}",
               "state_class": "measurement"}
        if dclass:
            cfg.update(device_class=dclass, unit_of_measurement="°C")
        put("sensor", key, cfg)
    put("sensor", "tryb", {"name": "Piec tryb pracy", "state_topic": f"{PFX}/tryb"})
    put("binary_sensor", "palnik", {"name": "Piec palnik", "state_topic": f"{PFX}/palnik",
                                    "device_class": "running",
                                    "payload_on": "ON", "payload_off": "OFF"})
    put("sensor", "stan_palnika", {"name": "Piec stan palnika (bajt 27)",
                                   "state_topic": f"{PFX}/stan_palnika",
                                   "entity_category": "diagnostic"})
    put("sensor", "event", {"name": "Piec zdarzenie", "state_topic": f"{PFX}/event"})
    for name, (lo, hi, enabled) in SETPOINTS.items():
        label = "dzień" if name == "pokoj_dzien" else "noc"
        put("sensor", f"raw_{name}", {
            "name": f"Piec nastawa {label} (odczyt pieca)", "state_topic": f"{PFX}/raw/{name}",
            "device_class": "temperature", "unit_of_measurement": "°C",
            "state_class": "measurement"})
        if enabled:
            put("number", name, {
                "name": f"Piec nastawa {label}", "state_topic": f"{PFX}/{name}",
                "command_topic": f"{PFX}/set/{name}", "min": lo, "max": hi, "step": 1,
                "mode": "box", "device_class": "temperature", "unit_of_measurement": "°C"})
            put("select", f"policy_{name}", {
                "name": f"Piec priorytet {label}", "options": ["knob", "ha"],
                "state_topic": f"{PFX}/policy_state/{name}",
                "command_topic": f"{PFX}/policy/{name}", "retain": True})
            put("switch", f"override_{name}", {
                "name": f"Piec nadpisanie {label}", "state_topic": f"{PFX}/override_state/{name}",
                "command_topic": f"{PFX}/override/{name}",
                "payload_on": "ON", "payload_off": "OFF"})
        else:
            put("sensor", name, {
                "name": f"Piec nastawa {label}", "state_topic": f"{PFX}/{name}",
                "device_class": "temperature", "unit_of_measurement": "°C",
                "state_class": "measurement"})


def publish_policies():
    for name in SETPOINTS:
        client.publish(f"{PFX}/policy_state/{name}", policy[name], retain=True)
        client.publish(f"{PFX}/override_state/{name}",
                       "ON" if name in override else "OFF", retain=True)


def on_connect(c, userdata, flags, rc, props=None):
    failed = getattr(rc, "is_failure", rc != 0)
    print(f"MQTT {'REFUSED' if failed else 'connected'}: {rc} ({BROKER}:{BROKER_PORT} as {MQTT_USER})",
          flush=True)
    if failed:
        return
    c.subscribe(f"{PFX}/set/#")
    c.subscribe(f"{PFX}/policy/#")
    c.subscribe(f"{PFX}/override/#")
    c.subscribe("homeassistant/status")
    c.publish(f"{PFX}/status", "online" if link_ok else "offline", retain=True)
    publish_discovery()
    publish_policies()


def on_disconnect(c, userdata, *args):
    print("MQTT disconnected:", [str(a) for a in args[:2]], flush=True)


def on_message(c, userdata, msg):
    payload = msg.payload.decode(errors="replace").strip()
    if msg.topic == "homeassistant/status":
        if payload == "online":
            publish_discovery()
        return
    parts = msg.topic.split("/")
    if len(parts) == 3 and parts[0] == PFX:
        cmds.put((parts[1], parts[2], payload))


def can_write(name):
    now = time.time()
    write_log[:] = [t for t in write_log if now - t < 3600]
    return (now - last_write.get(name, 0) >= MIN_GAP
            and len(write_log) < MAX_PER_HOUR)


def release_override(name, reason):
    if name in override:
        override.pop(name)
        override_since.pop(name, None)
        last_seen.pop(name, None)       # holds our own value, not the panel's
        panel_val.pop(name, None)
        client.publish(f"{PFX}/override_state/{name}", "OFF", retain=True)
        event(f"{name}: nadpisanie zakonczone ({reason}), steruje panel")
    write_q[:] = [w for w in write_q if not (w[0] == name and w[2])]


def request_write(name, val):
    lo, hi, enabled = SETPOINTS[name]
    if not enabled:
        event(f"{name}: zapis wylaczony w konfiguracji")
        return
    if not lo <= val <= hi:
        event(f"{name}: {val} poza zakresem {lo}-{hi}, odrzucono")
        return
    if not can_write(name):
        event(f"{name}: limit zapisow (odstep/godzina), odrzucono {val}")
        return
    if name not in override:
        ls = last_seen.get(name)
        # last read may still be our own earlier override value, then the panel value is unknown
        panel_val[name] = None if ls == last_desired.get(name) else ls
        client.publish(f"{PFX}/override_state/{name}", "ON", retain=True)
        override_since[name] = time.time()
    last_desired[name] = val
    override[name] = val
    hold_fail[name] = 0
    client.publish(f"{PFX}/{name}", val, retain=True)
    write_q[:] = [w for w in write_q if w[0] != name]
    if last_seen.get(name) != val:
        write_q.append((name, val, False))


def process_commands():
    while not cmds.empty():
        kind, name, payload = cmds.get()
        if kind not in ("set", "policy", "override"):
            continue
        if name not in SETPOINTS:
            event(f"nieznana nastawa: {name}")
            continue
        if kind == "policy":
            if payload in ("knob", "ha"):
                if policy[name] != payload:
                    policy[name] = payload
                    event(f"{name}: polityka = {payload}")
                client.publish(f"{PFX}/policy_state/{name}", payload, retain=True)
            else:
                event(f"{name}: zla polityka {payload!r} (knob|ha)")
            continue
        if kind == "override":
            p = payload.upper()
            if p == "OFF":
                if name in override:
                    release_override(name, "wylaczone z HA")
                else:
                    client.publish(f"{PFX}/override_state/{name}", "OFF", retain=True)
            elif p == "ON":
                if name in last_desired:
                    request_write(name, last_desired[name])
                else:
                    event(f"{name}: brak wartosci, najpierw ustaw nastawe")
                    client.publish(f"{PFX}/override_state/{name}", "OFF", retain=True)
            else:
                event(f"{name}: zla wartosc przelacznika {payload!r}")
            continue
        try:
            val = int(float(payload))
        except ValueError:
            event(f"{name}: zla wartosc {payload!r}")
            continue
        request_write(name, val)


def hold_allowed(name):
    now = time.time()
    hold_log[:] = [t for t in hold_log if now - t < 3600]
    if len(hold_log) >= HOLD_MAX_PER_HOUR:
        release_override(name, "limit zapisow przytrzymania na godzine")
        return False
    return True


def queue_hold_write(name, want):
    if hold_allowed(name) and not any(w[0] == name and w[2] for w in write_q):
        write_q.append((name, want, True))


def check_burner_cycling(raw):
    """Release overrides when the burner switches on/off too often (short cycling)."""
    global burner_on
    on = bool(raw & 0x02)
    now = time.time()
    if burner_on is not None and on != burner_on:
        burner_changes.append(now)
        print(f"PALNIK {'ON' if on else 'OFF'} (bajt 27 = {raw:02X})", flush=True)
    burner_on = on
    burner_changes[:] = [t for t in burner_changes if now - t < CYCLE_WINDOW]
    if override and len(burner_changes) >= CYCLE_LIMIT:
        event(f"palnik zmienil stan {len(burner_changes)}x w {CYCLE_WINDOW} s: krotkie cykle")
        for n in list(override):
            release_override(n, "krotkie cykle palnika")
        burner_changes.clear()


def handle_setpoint(name, raw):
    last_seen[name] = raw
    client.publish(f"{PFX}/raw/{name}", raw, retain=True)
    want = override.get(name)
    if want is None:
        client.publish(f"{PFX}/{name}", raw, retain=True)
        return
    client.publish(f"{PFX}/{name}", want, retain=True)   # show the held value
    if raw == want:
        return
    pv = panel_val.get(name)
    if pv is None:                                       # first revert: this is the panel value
        panel_val[name] = raw
    elif raw != pv:                                      # the panel itself changed: knob turned
        event(f"pokretlo: {name} panel {pv} -> {raw} (HA trzyma {want})")
        panel_val[name] = raw
        if policy[name] == "knob":
            release_override(name, "pokretlo ma priorytet")
            client.publish(f"{PFX}/{name}", raw, retain=True)
            return
    queue_hold_write(name, want)                          # controller reverted: put it back


def telegram(ser, frame, wait=0.4):
    deadline = time.time() + ENQ_TIMEOUT
    while ser.read(1) != b"\x05":               # the window opens after ENQ
        if time.time() > deadline:
            raise NoEnq(f"no ENQ (05) for {ENQ_TIMEOUT} s")
    ser.write(frame)
    ser.timeout = wait
    r = ser.read(1)
    ser.timeout = 2
    return r


def do_read(ser, name):
    global misses
    _, addr, signed, div = next(p for p in READS if p[0] == name)
    r = telegram(ser, bytes([0x01, 0xCB, addr, 0x01, 0x04]))
    if not r:
        misses += 1
        if misses >= MISS_LIMIT:
            set_link(False)
        return None
    misses = 0
    set_link(True)
    raw = r[0]
    if name == "stan_palnika":
        check_burner_cycling(raw)
        client.publish(f"{PFX}/palnik", "ON" if raw & 0x02 else "OFF", retain=True)
        client.publish(f"{PFX}/stan_palnika", f"{raw:02X}", retain=True)
        return raw
    if name == "tryb_kod":
        client.publish(f"{PFX}/tryb",
                       MODES.get(raw, f"nieznany_{raw:02X}"), retain=True)
        return raw
    if name in SETPOINTS:
        handle_setpoint(name, raw)
        return raw
    if name == "temp_pokoj":
        if raw == 0xFF:                 # sensor out of range (above ~40 degC)
            return raw
        client.publish(f"{PFX}/{name}", round((raw + 39) / 8, 1), retain=True)
        return raw
    v = int.from_bytes(r, "big", signed=signed) / div
    client.publish(f"{PFX}/{name}", int(v) if div == 1 else v, retain=True)
    return raw


def do_write(ser, name, val, hold):
    r = telegram(ser, bytes([0x01, 0xC8, ADDR[name], 0x01, val, 0x04]), 0.3)
    now = time.time()
    if hold:
        hold_log.append(now)
    else:
        last_write[name] = now
        write_log.append(now)
    if r == b"\x00":
        hold_fail[name] = 0
        if not hold:
            verify.append((name, val))
    elif hold:
        hold_fail[name] = hold_fail.get(name, 0) + 1
        if hold_fail[name] >= HOLD_FAIL_LIMIT:
            release_override(name, "zapisy odrzucane przez piec")
    else:
        release_override(name, f"zapis {val} nieudany, odpowiedz={r.hex() or 'brak'}")


def ridx_next():
    global ridx
    ridx += 1
    return (ridx - 1) % len(READS)


def normal_read(ser):
    """Sensor reads while an override runs: burner status every second slot, the rest in turn."""
    global ridx, nslot
    nslot += 1
    if override and nslot % 2 == 0:
        do_read(ser, "stan_palnika")
    else:
        do_read(ser, READS[ridx % len(READS)][0])
        ridx += 1


def step(ser):
    """One telegram. Without an override: a queued write, a verify read or a normal read.
    With an override: pattern write / read held / write / normal read (one telegram ~1.2 s),
    so the held value is re-asserted every ~2.4 s."""
    global slot, widx, rdx, fast_tick
    process_commands()
    if OVERRIDE_MAX_MIN and override:
        for n in list(override):
            if time.time() - override_since.get(n, time.time()) > OVERRIDE_MAX_MIN * 60:
                release_override(n, f"limit czasu {OVERRIDE_MAX_MIN} min")
    if write_q:
        name, val, hold = write_q.pop(0)
        do_write(ser, name, val, hold)
        return
    if verify:
        name, val = verify.pop(0)
        v = do_read(ser, name)
        if v == val:
            event(f"{name}: zapis {val} OK (potwierdzony odczytem)")
        else:
            event(f"{name}: po zapisie odczyt={v}, oczekiwano {val} (piec mogl odswiezyc)")
        return
    if not override:
        normal_read(ser)
        return
    names = sorted(override)
    if HOLD_FAST:
        # 20-slot pattern: 18 writes, 1 read of the held value, 1 normal read. The controller
        # briefly shows the panel value after each refresh; the shorter that window, the less often
        # the burner is cut (measured: shutdowns happen only when a recalculation hits the window).
        pos = slot % 20
        slot += 1
        if pos == 9:
            do_read(ser, names[rdx % len(names)])
            rdx += 1
        elif pos == 19:
            # about every 24 s one read, 8 in turn: burner status on 4 of 8, room temperature on 2,
            # boiler temperature on 1, the next sensor of the rotation on 1
            fast_tick += 1
            k = fast_tick % 8
            if k in (1, 5):
                do_read(ser, "temp_pokoj")
            elif k == 3:
                do_read(ser, "temp_kociol")
            elif k == 7:
                do_read(ser, READS[ridx_next()][0])
            else:
                do_read(ser, "stan_palnika")
        else:
            name = names[widx % len(names)]
            widx += 1
            if hold_allowed(name):
                do_write(ser, name, override[name], True)
            else:
                normal_read(ser)
        return
    pos = slot % 4
    slot += 1
    if pos in (0, 2):
        name = names[widx % len(names)]
        widx += 1
        if hold_allowed(name):
            do_write(ser, name, override[name], True)
        else:
            normal_read(ser)
    elif pos == 1:
        do_read(ser, names[rdx % len(names)])
        rdx += 1
    else:
        normal_read(ser)


def loop(ser):
    while True:
        step(ser)


def run():
    while True:
        try:
            ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN,
                                serial.STOPBITS_TWO, timeout=2)
        except (serial.SerialException, OSError) as e:
            print("serial open failed:", e, flush=True)
            set_link(False)
            time.sleep(5)
            continue
        try:
            loop(ser)
        except (serial.SerialException, OSError, NoEnq) as e:
            event(f"serial: {e}")
        finally:
            try:
                ser.close()
            except Exception:
                pass
        write_q.clear()                         # never write stale commands after a break
        verify.clear()
        set_link(False)
        time.sleep(5)


def main():
    signal.signal(signal.SIGTERM, lambda s, f: sys.exit(0))
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.will_set(f"{PFX}/status", "offline", retain=True)
    client.on_connect = on_connect
    client.on_message = on_message
    client.on_disconnect = on_disconnect
    print(f"starting: serial {PORT}, broker {BROKER}:{BROKER_PORT}", flush=True)
    client.reconnect_delay_set(1, 60)
    client.connect_async(BROKER, BROKER_PORT, 60)
    client.loop_start()
    try:
        run()
    finally:
        info = client.publish(f"{PFX}/status", "offline", retain=True)
        try:
            info.wait_for_publish(2)
        except Exception:
            pass
        client.loop_stop()


if __name__ == "__main__":
    main()
