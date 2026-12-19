#!/usr/bin/env python3
"""Measure GigaAM load + decode time on this machine.

    venv/bin/python ../tools/bench.py ../server/config.yml wake.raw
    taskset -c 0 venv/bin/python ../tools/bench.py ../server/config.yml wake.raw   # 1-vCPU VPS

wake.raw = raw 16 kHz s16le mono (ffmpeg -i wake.wav -ar 16000 -ac 1 -f s16le wake.raw)
"""
import os
import sys
import time

import numpy as np
import yaml

cfg = yaml.safe_load(open(sys.argv[1]))
a = cfg["asr"]
model_path = a["model_path"]
if not os.path.isabs(model_path):
    model_path = os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), model_path)
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[1])))

from gigaam_asr import GigaAM  # noqa: E402

t0 = time.time()
model = GigaAM(model_path, cpu_threads=int(a.get("cpu_threads", 8)))
load = time.time() - t0

audio = np.frombuffer(open(sys.argv[2], "rb").read(), dtype="<i2").astype(np.float32) / 32768.0
t0 = time.time()
text = model.transcribe(audio, language=a.get("language", "ro"))
decode = time.time() - t0

print("audio %.1fs | load %.1fs | decode %.1fs | %r" % (len(audio) / 16000.0, load, decode, text))
