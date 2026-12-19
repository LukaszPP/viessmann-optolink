"""Optolink (GWG_VBEM) <-> MQTT bridge for Home Assistant.

Reads confirmed datapoints, publishes them to MQTT (with HA MQTT discovery) and accepts
guarded writes of the room setpoints.

Rules:
- the panel knob has priority: if someone changes a setpoint on the panel while HA had set
  another value, a conflict event is published (<prefix>/event) and by default the knob value
  is accepted (policy "knob").
- HA can always override with <prefix>/set/<name>.
- policy "ha" (<prefix>/policy/<name> = ha): the script re-asserts the HA value, at most every
  ENFORCE_COOLDOWN seconds.
- writes are limited by range, minimum gap and a per-hour cap (controller memory has limited
  write cycles). A failed write is never retried automatically.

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
]
MODES = {0x00: "tylko_cwu", 0x03: "co_cwu", 0x05: "off"}

# writable setpoints: name -> (min, max, write enabled)
SETPOINTS = {
    "pokoj_dzien": (10, 30, True),
    "pokoj_noc": (10, 30, WRITE_NIGHT),
}

MIN_GAP = 30             # s between writes of the same setpoint
MAX_PER_HOUR = 12        # writes per hour in total
ENFORCE_COOLDOWN = 600   # s, policy "ha": how often to override the knob
ENQ_TIMEOUT = 30         # s without ENQ (05) before the link is declared broken
MISS_LIMIT = 10          # consecutive empty answers before status goes offline

ADDR = {n: a for n, a, _, _ in READS}
desired, last_seen, last_write, last_enforce = {}, {}, {}, {}
policy = {n: "knob" for n in SETPOINTS}
write_log = []
write_q = []             # [(name, value)]
verify = []              # [(name, value)] after a write acked with 00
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
    put("sensor", "event", {"name": "Piec zdarzenie", "state_topic": f"{PFX}/event"})
    for name, (lo, hi, enabled) in SETPOINTS.items():
        label = "dzień" if name == "pokoj_dzien" else "noc"
        if enabled:
            put("number", name, {
                "name": f"Piec nastawa {label}", "state_topic": f"{PFX}/{name}",
                "command_topic": f"{PFX}/set/{name}", "min": lo, "max": hi, "step": 1,
                "mode": "box", "device_class": "temperature", "unit_of_measurement": "°C"})
            put("select", f"policy_{name}", {
                "name": f"Piec priorytet {label}", "options": ["knob", "ha"],
                "state_topic": f"{PFX}/policy_state/{name}",
                "command_topic": f"{PFX}/policy/{name}", "retain": True})
        else:
            put("sensor", name, {
                "name": f"Piec nastawa {label}", "state_topic": f"{PFX}/{name}",
                "device_class": "temperature", "unit_of_measurement": "°C",
                "state_class": "measurement"})


def publish_policies():
    for name in SETPOINTS:
        client.publish(f"{PFX}/policy_state/{name}", policy[name], retain=True)


def on_connect(c, userdata, flags, rc, props=None):
    failed = getattr(rc, "is_failure", rc != 0)
    print(f"MQTT {'REFUSED' if failed else 'connected'}: {rc} ({BROKER}:{BROKER_PORT} as {MQTT_USER})",
          flush=True)
    if failed:
        return
    c.subscribe(f"{PFX}/set/#")
    c.subscribe(f"{PFX}/policy/#")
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
    desired[name] = val
    if last_seen.get(name) == val:
        client.publish(f"{PFX}/desired/{name}", val, retain=True)
        return                                  # already there, nothing to write
    write_q[:] = [(n, v) for n, v in write_q if n != name]
    write_q.append((name, val))


def process_commands():
    while not cmds.empty():
        kind, name, payload = cmds.get()
        if kind not in ("set", "policy"):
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
        try:
            val = int(float(payload))
        except ValueError:
            event(f"{name}: zla wartosc {payload!r}")
            continue
        request_write(name, val)


def check_knob(name, v):
    prev = last_seen.get(name)
    last_seen[name] = v
    d = desired.get(name)
    if d is None or v == d:
        return
    if prev is not None and v != prev:
        event(f"pokretlo: {name} {prev} -> {v} (HA ustawilo {d})")
    if policy[name] == "ha":
        if time.time() - last_enforce.get(name, 0) >= ENFORCE_COOLDOWN:
            last_enforce[name] = time.time()
            request_write(name, d)
    else:
        desired.pop(name, None)                 # the knob wins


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
    if name == "tryb_kod":
        client.publish(f"{PFX}/tryb",
                       MODES.get(raw, f"nieznany_{raw:02X}"), retain=True)
        return raw
    v = int.from_bytes(r, "big", signed=signed) / div
    client.publish(f"{PFX}/{name}", int(v) if div == 1 else v, retain=True)
    if name in SETPOINTS:
        check_knob(name, raw)
    return raw


def loop(ser):
    i = 0
    while True:
        process_commands()
        if write_q:
            name, val = write_q.pop(0)
            r = telegram(ser, bytes([0x01, 0xC8, ADDR[name], 0x01, val, 0x04]), 0.3)
            now = time.time()
            last_write[name] = now
            write_log.append(now)
            if r == b"\x00":
                verify.append((name, val))
            else:
                desired.pop(name, None)
                event(f"{name}: zapis {val} nieudany, odpowiedz={r.hex() or 'brak'}")
            continue
        if verify:
            name, val = verify.pop(0)
            v = do_read(ser, name)
            if v == val:
                event(f"{name}: zapis {val} OK (potwierdzony odczytem)")
                client.publish(f"{PFX}/desired/{name}", val, retain=True)
            else:
                desired.pop(name, None)
                event(f"{name}: po zapisie odczyt={v}, oczekiwano {val}")
            continue
        do_read(ser, READS[i % len(READS)][0])
        i += 1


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
