"""Read the 4-byte device ID (virtual read of 0xF8). Expected here: 20 53 01 2b."""
import os

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=2)
while True:
    if ser.read(1) == b"\x05":
        ser.write(bytes([0x01, 0xC7, 0xF8, 0x04, 0x04]))
        ser.timeout = 0.5
        print(ser.read(4).hex(" ") or "no answer")
        break
