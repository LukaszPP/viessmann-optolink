"""Logic tests for scripts/optolink_mqtt.py against a fake boiler and a fake MQTT client.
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
        self.mem = mem            # addr -> byte
        self.writes = []
        self.buf = b""
        self.timeout = 2
        self.silent = False
        self.wrote = False
    def read(self, n=1):
        if self.buf:
            self.wrote = False; r, self.buf = self.buf[:1], self.buf[1:]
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
            self.mem[addr] = frame[4]
            self.buf = b"\x00"
        else:
            raise AssertionError(frame)


def fresh(mem=None, **over):
    b.client = FakeClient()
    for d in (b.desired, b.last_seen, b.last_write, b.last_enforce):
        d.clear()
    b.write_q.clear(); b.verify.clear(); b.write_log.clear()
    b.policy.update({n: "knob" for n in b.SETPOINTS})
    b.misses = 0; b.link_ok = False
    m = {a: 0 for _, a, _, _ in b.READS}
    m.update({0x6F: 0xFC, 0x70: 85, 0x53: 26, 0x54: 21, 0x65: 14, 0x51: 3})
    m.update(mem or {})
    return FakeBoiler(m)


def cycle(ser, n=1):
    for _ in range(n * len(b.READS)):
        b.process_commands()
        if b.write_q:
            name, val = b.write_q.pop(0)
            r = b.telegram(ser, bytes([1, 0xC8, b.ADDR[name], 1, val, 4]), 0.3)
            b.last_write[name] = time.time(); b.write_log.append(time.time())
            if r == b"\x00":
                b.verify.append((name, val))
            continue
        if b.verify:
            name, val = b.verify.pop(0)
            v = b.do_read(ser, name)
            if v == val:
                b.client.publish("viessmann/event", f"{name}: zapis {val} OK")
            continue
        yield_i = getattr(cycle, "i", 0); cycle.i = yield_i + 1
        b.do_read(ser, b.READS[yield_i % len(b.READS)][0])


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        ok.failed = True
ok.failed = False


# 1. read scaling and status
s = fresh(); cycle.i = 0; cycle(s)
ok(b.client.last("viessmann/temp_zewnetrzna") == -2.0, "outdoor signed /2")
ok(b.client.last("viessmann/temp_kociol") == 42.5, "boiler /2")
ok(b.client.last("viessmann/krzywa_nachylenie") == 1.4, "slope /10")
ok(b.client.last("viessmann/pokoj_dzien") == 26, "day setpoint integer")
ok(b.client.last("viessmann/tryb") == "co_cwu", "mode decoded")
ok(b.client.last("viessmann/status") == "online", "link online")

# 2. HA write, verified
s = fresh(); cycle.i = 0; cycle(s)
b.request_write("pokoj_dzien", 22); cycle(s, 2)
ok(s.writes == [(0x53, 22)], "write frame 01 C8 53 01 16 04")
ok(any("zapis 22 OK" in e for e in b.client.events()), "write verified by read-back")

# 3. guards
s = fresh(); cycle.i = 0; cycle(s)
b.request_write("pokoj_dzien", 40); ok(not b.write_q, "range high rejected")
b.request_write("pokoj_dzien", 4); ok(not b.write_q, "range low rejected (4)")
b.request_write("pokoj_dzien", 5); ok(len(b.write_q) == 1, "5 (frost protection) accepted"); b.write_q.clear(); b.desired.clear()
b.request_write("pokoj_noc", 20); ok(not b.write_q and any("wylaczony" in e for e in b.client.events()), "night disabled by default")
b.last_write["pokoj_dzien"] = time.time(); b.request_write("pokoj_dzien", 20)
ok(not b.write_q, "min gap enforced")
b.last_write.clear(); b.write_log[:] = [time.time()] * b.MAX_PER_HOUR
b.request_write("pokoj_dzien", 20); ok(not b.write_q, "hourly cap enforced")
b.write_log.clear(); b.request_write("pokoj_dzien", 26); ok(not b.write_q, "no write when value already equal")

# 4. knob wins (policy knob)
s = fresh(); cycle.i = 0; cycle(s)
b.request_write("pokoj_dzien", 22); cycle(s, 2)
s.mem[0x53] = 24                                # someone turns the knob
cycle(s, 1)
ok(any("pokretlo" in e for e in b.client.events()), "knob event published")
ok("pokoj_dzien" not in b.desired and not b.write_q, "knob policy: HA value dropped")

# 5. ha policy re-asserts, with cooldown
s = fresh(); cycle.i = 0; cycle(s)
b.request_write("pokoj_dzien", 22); cycle(s, 2)
b.policy["pokoj_dzien"] = "ha"; s.mem[0x53] = 24; b.last_write.clear()
cycle(s, 3)
ok(s.writes[-1] == (0x53, 22), "ha policy overwrote knob")
n = len(s.writes); s.mem[0x53] = 25; b.last_write.clear()
cycle(s, 3)
ok(len(s.writes) == n, "enforce cooldown respected")

# 6. no answer -> offline after MISS_LIMIT
s = fresh(); cycle.i = 0; b.do_read(s, "temp_kociol")
ok(b.client.last("viessmann/status") == "online", "online before silence")
s.silent = True
for _ in range(b.MISS_LIMIT):
    b.do_read(s, "temp_kociol")
ok(b.client.last("viessmann/status") == "offline", "offline after consecutive misses")

# 7. command parsing
s = fresh(); cycle.i = 0; cycle(s)
b.cmds.put(("set", "pokoj_dzien", "21.0")); b.process_commands()
ok(b.write_q == [("pokoj_dzien", 21)], "set payload '21.0' parsed")
b.cmds.put(("set", "pokoj_dzien", "abc")); b.process_commands()
ok(any("zla wartosc" in e for e in b.client.events()), "bad payload rejected")
b.cmds.put(("policy", "pokoj_dzien", "ha")); b.process_commands()
ok(b.policy["pokoj_dzien"] == "ha", "policy switch")

# 8. discovery payloads are valid JSON with unique ids
c = FakeClient(); b.client = c; b.publish_discovery()
cfgs = [json.loads(p) for t, p in c.pub if t.startswith("homeassistant/")]
ids = [x["unique_id"] for x in cfgs]
ok(len(ids) == len(set(ids)) and len(ids) >= 10, f"discovery: {len(ids)} unique entities")
ok(any(t.startswith("homeassistant/number/") for t, _ in c.pub), "number entity for day setpoint")

# 9. ENQ timeout raises
class Dead:
    timeout = 2
    def read(self, n=1): time.sleep(0.01); return b""
b.ENQ_TIMEOUT = 0.2
try:
    b.telegram(Dead(), b"x"); ok(False, "NoEnq raised")
except b.NoEnq:
    ok(True, "NoEnq raised on silent line")

sys.exit(1 if ok.failed else 0)
