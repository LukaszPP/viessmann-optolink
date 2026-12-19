"""Listen for 5 s and print raw bytes. A live GWG controller sends 05 about every 1.2 s."""
import os
import time

import serial

PORT = os.environ.get("OPTOLINK_PORT", "COM10")
ser = serial.Serial(PORT, 4800, 8, serial.PARITY_EVEN, serial.STOPBITS_TWO, timeout=0.2)
t = time.time()
data = b""
while time.time() - t < 5:
    data += ser.read(10)
print(data.hex(" ") or "NOTHING")
