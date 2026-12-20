"""Logic tests for scripts/optolink_mqtt.py against a fake boiler and a fake MQTT client.
The fake boiler reproduces the observed behaviour: every ~26 s the controller refreshes its
parameters from the panel, so a value written over Optolink only lasts until the next refresh.
Run: python tests/test_bridge.py
"""
import importlib.util
import json
import os
import sys
import time

os.environ["OPTOLINK_PORT"] = "FAKE"
spec = importlib.util.spec_from_file_location(
    "bridge", os.path.join(os.path.dirname(__file__), "..", "scripts", "optolink_mqtt.py"))
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


class FakeClient:
    def __init__(self):
        self.pub = []
    def publish(self, topic, payload=None, retain=False, **kw):
        self.pub.append((topic, payload))
    def last(self, topic):
        for t, p in reversed(self.pub):
            if t == topic:
                return p
    def events(self):
        return [p for t, p in self.pub if t == "viessmann/event"]


class FakeBoiler:
    """Answers one byte per telegram; emits ENQ before each."""
    def __init__(self, mem):
        self.mem = mem            # addr -> live byte
        self.panel = dict(mem)    # addr -> value the panel holds (what refresh restores)
        self.writes = []
        self.buf = b""
        self.timeout = 2
        self.silent = False
        self.nack = False
        self.wrote = False
    def refresh(self):
        self.mem.update(self.panel)
    def read(self, n=1):
        if self.buf:
            self.wrote = False
            r, self.buf = self.buf[:1], self.buf[1:]
            return r
        if self.wrote:
            self.wrote = False
            return b""            # no answer within the window
        return b"\x05"            # next read is ENQ
    def write(self, frame):
        self.wrote = True
        if self.silent:
            return
        assert frame[0] == 1 and frame[-1] == 4, frame
        typ, addr = frame[1], frame[2]
        if typ == 0xCB:
            self.buf = bytes([self.mem[addr]])
        elif typ == 0xC8:
            self.writes.append((addr, frame[4]))
            if self.nack:
                self.buf = b"\x01"
            else:
                self.mem[addr] = frame[4]
                self.buf = b"\x00"
        else:
            raise AssertionError(frame)


def fresh(mem=None):
    b.client = FakeClient()
    for d in (b.last_seen, b.last_write, b.override, b.panel_val, b.last_desired, b.hold_fail):
        d.clear()
    for l in (b.write_q, b.verify, b.write_log, b.hold_log):
        l.clear()
    b.policy.update({n: "knob" for n in b.SETPOINTS})
    b.misses = 0; b.link_ok = False; b.slot = 0; b.widx = 0; b.rdx = 0; b.nslot = 0; b.ridx = 0
    b.burner_on = None; b.burner_changes.clear()
    while not b.cmds.empty():
        b.cmds.get()
    m = {a: 0 for _, a, _, _ in b.READS}
    m.update({0x6F: 0xFC, 0x70: 85, 0x53: 26, 0x54: 21, 0x65: 14, 0x51: 3, 0x27: 2})
    m.update(mem or {})
    return FakeBoiler(m)


def run(s, n):
    for _ in range(n):
        b.step(s)


def churn(s, n):
    """The controller refreshes right after every telegram: any read sees the panel value."""
    for _ in range(n):
        b.step(s)
        s.refresh()


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        ok.failed = True
ok.failed = False


# 1. read scaling and status
s = fresh(); run(s, 12)
ok(b.client.last("viessmann/temp_zewnetrzna") == -2.0, "outdoor signed /2")
ok(b.client.last("viessmann/temp_kociol") == 42.5, "boiler /2")
ok(b.client.last("viessmann/krzywa_nachylenie") == 1.4, "slope /10")
ok(b.client.last("viessmann/pokoj_dzien") == 26, "day setpoint integer")
ok(b.client.last("viessmann/tryb") == "co_cwu", "mode decoded")
ok(b.client.last("viessmann/status") == "online", "link online")
ok(b.client.last("viessmann/palnik") == "ON" and b.client.last("viessmann/stan_palnika") == "02", "burner ON from byte 27")
s.mem[0x27] = 0; run(s, 12)
ok(b.client.last("viessmann/palnik") == "OFF", "burner OFF from byte 27")

# 2. HA write starts an override that survives controller refreshes
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
ok(s.writes[:1] == [(0x53, 10)], "write frame 01 C8 53 01 0A 04")
ok(any("zapis 10 OK" in e for e in b.client.events()), "first write verified by read-back")
ok(b.override == {"pokoj_dzien": 10}, "override active")
n = len(s.writes)
s.refresh(); run(s, 6)                                   # controller reverts to panel value
ok(s.mem[0x53] == 10 and len(s.writes) > n, "hold re-wrote the value after the refresh")
ok(b.client.last("viessmann/pokoj_dzien") == 10, "HA state shows the held value")
ok(b.client.last("viessmann/override_state/pokoj_dzien") == "ON", "override switch ON")
for _ in range(5):
    s.refresh(); run(s, 6)
ok(s.mem[0x53] == 10, "value held across repeated refreshes")
ok(not any("pokretlo" in e for e in b.client.events()), "panel refresh is not reported as knob")

# 3. knob turned, policy knob: override ends, panel wins
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4); s.refresh(); run(s, 6)
s.panel[0x53] = 24; churn(s, 8)
ok(any("pokretlo" in e for e in b.client.events()), "knob event published")
ok("pokoj_dzien" not in b.override, "knob policy: override released")
ok(b.client.last("viessmann/override_state/pokoj_dzien") == "OFF", "override switch OFF")
n = len(s.writes); s.refresh(); run(s, 6)
ok(len(s.writes) == n and s.mem[0x53] == 24, "no more writes after release")
ok(b.client.last("viessmann/pokoj_dzien") == 24, "state follows the panel again")

# 4. policy ha: override continues, knob only reported once
s = fresh(); run(s, 12)
b.policy["pokoj_dzien"] = "ha"
b.request_write("pokoj_dzien", 10); run(s, 4)
s.panel[0x53] = 24; churn(s, 8); run(s, 3)
ev = sum("pokretlo" in e for e in b.client.events())
ok(ev == 1 and b.override.get("pokoj_dzien") == 10 and s.mem[0x53] == 10, "ha policy keeps holding")
churn(s, 8)
ok(sum("pokretlo" in e for e in b.client.events()) == 1, "same knob value not reported again")

# 5. release from HA
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
b.cmds.put(("override", "pokoj_dzien", "OFF")); run(s, 2)
n = len(s.writes); s.refresh(); run(s, 6)
ok("pokoj_dzien" not in b.override and len(s.writes) == n and s.mem[0x53] == 26, "OFF returns control to the panel")
b.cmds.put(("override", "pokoj_dzien", "ON")); b.last_write.clear(); run(s, 4)
ok(b.override.get("pokoj_dzien") == 10 and s.mem[0x53] == 10, "ON resumes the last HA value")

# 6. hold write cap and failures
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
b.hold_log[:] = [time.time()] * b.HOLD_MAX_PER_HOUR
s.refresh(); run(s, 6)
ok("pokoj_dzien" not in b.override and any("limit zapisow przytrzymania" in e for e in b.client.events()),
   "hold cap releases override")
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
s.nack = True
for _ in range(10):
    s.refresh(); run(s, 4)
ok("pokoj_dzien" not in b.override and any("odrzucane" in e for e in b.client.events()),
   "repeated failed hold writes release override")


# 6b. fast hold cadence and normal reads continue while an override runs
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
n = len(s.writes); run(s, 40)
ok(len(s.writes) - n >= 18, f"blind re-writes every ~2.4 s ({len(s.writes) - n} in 40 telegrams)")
s.mem[0x6F] = 0xF8; run(s, 100)
ok(b.client.last("viessmann/temp_zewnetrzna") == -4.0, "sensor reads continue during an override")

# 6b2. HOLD_FAST: writes at least every 2.4 s, max gap check
b.HOLD_FAST = True
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
n = len(s.writes); run(s, 40)
ok(len(s.writes) - n >= 36, f"HOLD_FAST: >= 36 writes in 40 telegrams ({len(s.writes) - n})")
s.mem[0x6F] = 0xF8; run(s, 1500)
ok(b.client.last("viessmann/temp_zewnetrzna") == -4.0, "HOLD_FAST: sensor reads continue")
b.HOLD_FAST = False

# 6b3. override time limit
b.OVERRIDE_MAX_MIN = 1
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
ok("pokoj_dzien" in b.override, "override active before the time limit")
b.override_since["pokoj_dzien"] = time.time() - 120; run(s, 3)
ok("pokoj_dzien" not in b.override and any("limit czasu" in e for e in b.client.events()), "override released after OVERRIDE_MAX_MIN")
b.OVERRIDE_MAX_MIN = 0

# 6b4. panel room temperature sensor (67): (raw + 39) / 8
s = fresh(); run(s, 12)
s.mem[0x67] = 0x80; b.do_read(s, "temp_pokoj")
ok(b.client.last("viessmann/temp_pokoj") == 20.9, "room temperature from 67 (0x80 -> 20.9)")
s.mem[0x67] = 0xFF; b.do_read(s, "temp_pokoj")
ok(b.client.last("viessmann/temp_pokoj") == 20.9, "out-of-range room temperature (FF) is not published")
# 6c. burner short-cycling releases the override
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 10); run(s, 4)
for i in range(b.CYCLE_LIMIT + 2):
    s.mem[0x27] = 2 if i % 2 == 0 else 0
    b.do_read(s, "stan_palnika")
ok("pokoj_dzien" not in b.override and any("krotkie cykle" in e for e in b.client.events()),
   "short burner cycling releases the override")
s = fresh(); run(s, 12)
for i in range(b.CYCLE_LIMIT + 2):
    s.mem[0x27] = 2 if i % 2 == 0 else 0
    b.do_read(s, "stan_palnika")
ok(not any("krotkie cykle" in e for e in b.client.events()), "no guard action without an override")

# 7. user-write guards
s = fresh(); run(s, 12)
b.request_write("pokoj_dzien", 31); ok(not b.override, "range high rejected")
b.request_write("pokoj_dzien", 4); ok(not b.override, "range low rejected (4)")
b.request_write("pokoj_dzien", 5); ok(b.override.get("pokoj_dzien") == 5, "5 (frost protection) accepted")
b.override.clear(); b.write_q.clear()
b.request_write("pokoj_noc", 20); ok(not b.override and any("wylaczony" in e for e in b.client.events()), "night disabled by default")
b.last_write["pokoj_dzien"] = time.time(); b.request_write("pokoj_dzien", 20)
ok("pokoj_dzien" not in b.override, "min gap enforced")
b.last_write.clear(); b.write_log[:] = [time.time()] * b.MAX_PER_HOUR
b.request_write("pokoj_dzien", 20); ok("pokoj_dzien" not in b.override, "hourly cap enforced")
b.write_log.clear(); n = len(s.writes); b.request_write("pokoj_dzien", 26)
ok(b.override.get("pokoj_dzien") == 26 and not b.write_q, "same value as panel: override without a write")

# 8. no answer -> offline after MISS_LIMIT
s = fresh(); b.do_read(s, "temp_kociol")
ok(b.client.last("viessmann/status") == "online", "online before silence")
s.silent = True
for _ in range(b.MISS_LIMIT):
    b.do_read(s, "temp_kociol")
ok(b.client.last("viessmann/status") == "offline", "offline after consecutive misses")

# 9. command parsing
s = fresh(); run(s, 12)
b.cmds.put(("set", "pokoj_dzien", "21.0")); b.process_commands()
ok(b.write_q == [("pokoj_dzien", 21, False)], "set payload '21.0' parsed")
b.cmds.put(("set", "pokoj_dzien", "abc")); b.process_commands()
ok(any("zla wartosc" in e for e in b.client.events()), "bad payload rejected")
b.cmds.put(("policy", "pokoj_dzien", "ha")); b.process_commands()
ok(b.policy["pokoj_dzien"] == "ha", "policy switch")

# 10. discovery payloads are valid JSON with unique ids
c = FakeClient(); b.client = c; b.publish_discovery()
cfgs = [json.loads(p) for t, p in c.pub if t.startswith("homeassistant/")]
ids = [x["unique_id"] for x in cfgs]
ok(len(ids) == len(set(ids)) and len(ids) >= 14, f"discovery: {len(ids)} unique entities")
for comp in ("number", "select", "switch", "binary_sensor"):
    ok(any(t.startswith(f"homeassistant/{comp}/") for t, _ in c.pub), f"{comp} entity published")

# 11. ENQ timeout raises
class Dead:
    timeout = 2
    def read(self, n=1): time.sleep(0.01); return b""
b.ENQ_TIMEOUT = 0.2
try:
    b.telegram(Dead(), b"x"); ok(False, "NoEnq raised")
except b.NoEnq:
    ok(True, "NoEnq raised on silent line")

sys.exit(1 if ok.failed else 0)
