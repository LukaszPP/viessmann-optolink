"""Read single bytes: python read_addr.py TYPE ADDR [ADDR ...]   (hex)
TYPE: CB physical (works), C7 virtual, AE eeprom, 9E be. One address per ENQ (~1.2 s)."""
import os
import sys

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
typ = int(sys.argv[1], 16)
addrs = [int(a, 16) for a in sys.argv[2:]]
ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=2)
i = 0
while i < len(addrs):
    if ser.read(1) == b"\x05":
        ser.write(bytes([0x01, typ, addrs[i], 0x01, 0x04]))
        ser.timeout = 0.4
        r = ser.read(1)
        ser.timeout = 2
        v = r[0] if r else None
        print(f"{addrs[i]:02X}: " + ("none" if v is None else f"{v:02X} ({v}, ~={(~v) & 0xFF})"))
        i += 1
