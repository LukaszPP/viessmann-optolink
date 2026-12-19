"""Careful single-byte write: python write_addr.py TYPE ADDR VALUE [--go] [--change] [--eot-before]
Default is a DRY RUN. With --go only the CURRENT value is written (frame test) unless --change.
Verified on this boiler: TYPE C8 (physical), frame 01 C8 ADDR 01 VALUE 04, ack 00.
Writes go to controller memory with limited write cycles: never loop this."""
import os
import sys

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
READ_FOR = {0xAD: 0xAE, 0x9D: 0x9E, 0xC8: 0xCB, 0xC4: 0xC7}


def wait_enq(ser, tries=30):
    for _ in range(tries):
        if ser.read(1) == b"\x05":
            return True
    return False


def read_byte(ser, rtype, addr):
    if not wait_enq(ser):
        return None
    ser.write(bytes([0x01, rtype, addr, 0x01, 0x04]))
    ser.timeout = 0.4
    r = ser.read(1)
    ser.timeout = 2
    return r[0] if r else None


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        return
    wtype, addr, val = (int(x, 16) for x in sys.argv[1:4])
    go, change = "--go" in sys.argv, "--change" in sys.argv
    eot_before = "--eot-before" in sys.argv
    if wtype not in READ_FOR:
        print("unknown write type")
        return
    rtype = READ_FOR[wtype]
    ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=2)
    cur = read_byte(ser, rtype, addr)
    if cur is None:
        print("could not read current value, aborting")
        return
    print(f"current ({rtype:02X} @ {addr:02X}): {cur:02X} ({cur})")
    tail = [0x04, val] if eot_before else [val, 0x04]
    frame = bytes([0x01, wtype, addr, 0x01] + tail)
    print("write frame:", frame.hex(" "))
    if not go:
        print("DRY RUN: nothing sent. Add --go to send.")
        return
    if val != cur and not change:
        print("value differs from current; refusing without --change")
        return
    if not wait_enq(ser):
        print("no ENQ (05), aborting")
        return
    ser.write(frame)
    ser.timeout = 0.3
    ack = ser.read(1)
    ser.timeout = 2
    if not ack:
        print("no answer")
    elif ack == b"\x00":
        print("ack 00: OK")
    elif ack == b"\x05":
        print("05: next ENQ, i.e. the boiler did NOT answer the write")
    else:
        print("other answer:", ack.hex())
    after = read_byte(ser, rtype, addr)
    print("read-back:", None if after is None else f"{after:02X} ({after})")


main()
