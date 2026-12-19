"""Scan an address range: python scan_range.py TYPE START END out.csv   (hex)
Silent while running (prints 'done' at the end). ~1.2 s per address."""
import os
import sys

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
typ, start, end = (int(x, 16) for x in sys.argv[1:4])
out = open(sys.argv[4], "w")
ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=2)
addr = start
while addr <= end:
    if ser.read(1) == b"\x05":
        ser.write(bytes([0x01, typ, addr, 0x01, 0x04]))
        ser.timeout = 0.4
        r = ser.read(1)
        ser.timeout = 2
        out.write(f"{addr:02X},{r.hex() if r else ''}\n")
        out.flush()
        addr += 1
print("done")
