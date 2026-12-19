"""Optolink (GWG_VBEM) <-> MQTT: odczyty + bezpieczny zapis nastaw.

Zasady:
- pokretlo ma priorytet: jesli ktos zmieni nastawe na panelu, a HA wczesniej
  ustawil inna wartosc, skrypt zglasza rozbieznosc (viessmann/event) i domyslnie
  PRZYJMUJE wartosc z pokretla (polityka "knob").
- HA moze zawsze nadpisac komenda viessmann/set/<nazwa>.
- polityka "ha" (viessmann/policy/<nazwa> = ha): skrypt sam przywraca wartosc z HA,
  nie czesciej niz co ENFORCE_COOLDOWN s.
- zapisy sa ograniczone zakresem, odstepem i limitem na godzine (EEPROM!).
"""
import queue
import time

import paho.mqtt.client as mqtt
import serial

PORT = "COM10"            # na Pi: np. /dev/serial/by-id/...
BROKER = "192.168.1.10"
MQTT_USER, MQTT_PASS = None, None
PFX = "viessmann"

# (nazwa, adres, ze znakiem, dzielnik) -- odczyt typem CB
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

# nastawy zapisywalne: nazwa -> (min, max, zapis_wlaczony)
# pokoj_noc wlacz dopiero po recznym tescie zapis.py na adresie 54
SETPOINTS = {
    "pokoj_dzien": (10, 30, True),
    "pokoj_noc": (10, 30, False),
}

MIN_GAP = 30             # s miedzy zapisami tej samej nastawy
MAX_PER_HOUR = 12        # zapisow lacznie na godzine
ENFORCE_COOLDOWN = 600   # s, polityka "ha": jak czesto nadpisywac pokretlo

ADDR = {n: a for n, a, _, _ in READS}
desired, last_seen, last_write, last_enforce = {}, {}, {}, {}
policy = {n: "knob" for n in SETPOINTS}
write_log = []
write_q = []             # [(nazwa, wartosc)]
verify = []              # [(nazwa, wartosc)] po zapisie z ack 00
cmds = queue.Queue()

try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
except AttributeError:
    client = mqtt.Client()


def event(msg):
    print("EVENT:", msg)
    client.publish(f"{PFX}/event", msg)


def on_connect(c, userdata, flags, rc, props=None):
    c.subscribe(f"{PFX}/set/#")
    c.subscribe(f"{PFX}/policy/#")
    c.publish(f"{PFX}/status", "online", retain=True)


def on_message(c, userdata, msg):
    parts = msg.topic.split("/")
    if len(parts) == 3:
        cmds.put((parts[1], parts[2], msg.payload.decode(errors="replace").strip()))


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
        return                                  # juz jest, nic do zapisu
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
                policy[name] = payload
                event(f"{name}: polityka = {payload}")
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
        desired.pop(name, None)                 # pokretlo wygrywa


def telegram(ser, frame, wait=0.4):
    while ser.read(1) != b"\x05":               # okno po ENQ
        pass
    ser.write(frame)
    ser.timeout = wait
    r = ser.read(1)
    ser.timeout = 2
    return r


def do_read(ser, name):
    _, addr, signed, div = next(p for p in READS if p[0] == name)
    r = telegram(ser, bytes([0x01, 0xCB, addr, 0x01, 0x04]))
    if not r:
        return None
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


def main():
    ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN,
                        serial.STOPBITS_TWO, timeout=2)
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


if __name__ == "__main__":
    if MQTT_USER:
        client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.will_set(f"{PFX}/status", "offline", retain=True)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(BROKER, 1883, 60)
    client.loop_start()
    main()
