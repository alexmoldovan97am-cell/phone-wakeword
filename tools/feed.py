#!/usr/bin/env python3
"""Trimite un fișier PCM brut (16 kHz s16le mono) la serverul de wakeword,
în cadre de 20 ms, ca să testezi fără telefon.

    python3 feed.py 127.0.0.1 9011 wake.raw
"""
import socket
import sys
import time

host, port, path = sys.argv[1], int(sys.argv[2]), sys.argv[3]
pcm = open(path, "rb").read()
s = socket.create_connection((host, port), timeout=10)
for i in range(0, len(pcm), 640):
    s.sendall(pcm[i:i + 640])
    time.sleep(0.02)
time.sleep(1.5)
s.close()
print("sent %d bytes" % len(pcm))
