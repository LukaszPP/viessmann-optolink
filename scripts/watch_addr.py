"""Watch addresses over time, optionally after one write, to see when the controller reverts them.

Usage (stop the optolink service first, the port has one user):
  python watch_addr.py SECONDS TYPE ADDR[,ADDR...]                      # just watch
  python watch_addr.py SECONDS TYPE ADDR[,ADDR...] --write ADDR VALUE   # write once, then watch
  ... --write ADDR VALUE --hold N      # also repeat the write every N seconds (override keep-alive)

Example: write 10 degC to the day setpoint (53) and watch 53 and the boiler temp (70) for 120 s:
  python watch_addr.py 120 CB 53,70,51 --write 53 10
VALUE is decimal. Port from OPTOLINK_PORT.
"""
import os
import sys
import time

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")


def telegram(ser, frame, wait=0.4):
    deadline = time.time() + 5
    while ser.read(1) != b"\x05":
        if time.time() > deadline:
            raise SystemExit("no ENQ (05) within 5 s, check head/port")
    ser.write(frame)
    ser.timeout = wait
    r = ser.read(1)
    ser.timeout = 2
    return r


def main():
    args = sys.argv[1:]
    if len(args) < 3:
        raise SystemExit(__doc__)
    secs = int(args[0])
    typ = int(args[1], 16)
    addrs = [int(a, 16) for a in args[2].split(",")]
    write = None
    if "--write" in args:
        i = args.index("--write")
        write = (int(args[i + 1], 16), int(args[i + 2]))
    hold = float(args[args.index("--hold") + 1]) if "--hold" in args else None
    ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=2)
    t0 = time.time()
    print("t[s]  " + "  ".join(f"{a:02X}" for a in addrs), flush=True)

    def sample():
        vals = []
        for a in addrs:
            r = telegram(ser, bytes([1, typ, a, 1, 4]))
            vals.append(f"{r[0]:02X}" if r else "--")
        print(f"{time.time() - t0:5.1f} " + "  ".join(vals), flush=True)

    sample()
    if write:
        a, v = write
        r = telegram(ser, bytes([1, 0xC8, a, 1, v, 4]), 0.3)
        print(f"{time.time() - t0:5.1f} WRITE {a:02X} <- {v} (0x{v:02X}) ack={r.hex() or 'none'}", flush=True)
    last_w = time.time()
    while time.time() - t0 < secs:
        sample()
        if write and hold and time.time() - last_w >= hold:
            a, v = write
            r = telegram(ser, bytes([1, 0xC8, a, 1, v, 4]), 0.3)
            last_w = time.time()
            print(f"{time.time() - t0:5.1f} REWRITE {a:02X} <- {v} ack={r.hex() or 'none'}", flush=True)


if __name__ == "__main__":
    main()
