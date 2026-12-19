#!/usr/bin/env python3
"""Phone wakeword server.

Phone app streams mic audio as raw PCM (16 kHz, s16le, mono) over TCP.
Alkove Spot spots the configured wake words on-device (no cloud, no ASR) and
the server sends a Telegram message (or ntfy POST) on match.
"""
import argparse
import logging
import socket
import threading
import time
from collections import deque

import alkove
import numpy as np
import requests
import yaml

log = logging.getLogger("wakeword")
BLOCK = 960  # 30 ms @ 16 kHz int16


class Detector:
    """Spot wake-word detector. Feed it 16 kHz s16le PCM; get hits back."""

    def __init__(self, w):
        self.langs = list(w.get("langs", ["ro"]))
        self.threshold = float(w.get("score_threshold", -1.2))
        self.min_words = int(w.get("min_words", 1))
        self.arm_window = float(w.get("arm_window", 4.0))
        self.cooldown = float(w.get("cooldown_seconds", 5.0))
        self.context = w.get("context", "anywhere")
        self.models = alkove.Models.load(["spot", "lex"], langs=self.langs)
        lex = alkove.Lex(self.models)
        self.words = [lex.compile(t, self.langs) for t in w["words"]]
        self.reset()
        self.cooldown_until = 0.0
        self.clock = 0.0

    def reset(self):
        self.listener = None
        self.recent = deque()
        self.pending = bytearray()

    def push(self, pcm16):
        self.pending.extend(pcm16)
        hits = []
        while len(self.pending) >= BLOCK:
            block = bytes(self.pending[:BLOCK])
            del self.pending[:BLOCK]
            self.clock += 0.03
            if self.listener is None:
                self.listener = alkove.Listener(self.models, self.words, context=self.context)
            audio = np.frombuffer(block, dtype=np.int16).astype(np.float32) * np.float32(1 / 32768)
            for heard in self.listener.push(audio):
                for word, score in heard.scores:
                    if score >= self.threshold:
                        self.recent.append((self.clock, word, float(score)))
            while self.recent and self.clock - self.recent[0][0] > self.arm_window:
                self.recent.popleft()
            distinct = {w for _, w, _ in self.recent}
            if len(distinct) >= self.min_words and self.clock >= self.cooldown_until:
                best = max(s for _, _, s in self.recent)
                self.cooldown_until = self.clock + self.cooldown
                self.recent.clear()
                hits.append({"words": sorted(distinct), "score": best})
        return hits


class Notifier:
    def __init__(self, cfg):
        self.cfg = cfg
        self.backend = cfg.get("backend", "telegram")

    def send(self, source, hit):
        text = "🔔 Wake word: %s (score %.2f) — %s" % (
            ", ".join(hit["words"]), hit["score"], source)
        try:
            if self.backend == "telegram":
                t = self.cfg["telegram"]
                r = requests.post(
                    "https://api.telegram.org/bot%s/sendMessage" % t["bot_token"],
                    json={"chat_id": t["chat_id"], "text": text}, timeout=10)
                r.raise_for_status()
            elif self.backend == "ntfy":
                requests.post(self.cfg["ntfy"]["url"], data=text.encode(), timeout=10).raise_for_status()
            else:
                raise ValueError("unknown notify.backend: %s" % self.backend)
            log.info("NOTIFY ok: %s", text)
        except Exception as exc:
            log.error("NOTIFY failed: %s", exc)


def listen(cfg, detector, notifier):
    host = cfg["listen"].get("host", "0.0.0.0")
    port = int(cfg["listen"]["port"])
    source = cfg["listen"].get("name", "Microfon")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    log.info("listening on %s:%d (wake words: %s)", host, port,
             ", ".join(cfg["wake"]["words"]))
    det_lock = threading.Lock()
    current = [None]

    def handle(conn, addr):
        log.info("phone connected from %s", addr[0])
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with det_lock:
            detector.reset()
        try:
            while current[0] is conn:
                data = conn.recv(BLOCK)
                if not data:
                    break
                if len(data) % 2:
                    data = data[:-1]
                with det_lock:
                    hits = detector.push(data)
                for hit in hits:
                    log.info("WAKE words=%s score=%.2f", hit["words"], hit["score"])
                    notifier.send(source, hit)
        except OSError as exc:
            log.warning("phone stream error: %s", exc)
        finally:
            if current[0] is conn:
                current[0] = None
                with det_lock:
                    detector.reset()
            conn.close()
            log.info("phone disconnected")

    while True:
        conn, addr = srv.accept()
        old = current[0]
        current[0] = conn
        if old is not None:
            try:
                old.close()  # newest connection wins
            except OSError:
                pass
        threading.Thread(target=handle, args=(conn, addr), daemon=True).start()


def selftest(cfg, path):
    """Feed a raw 16 kHz s16le file through the detector (offline check)."""
    det = Detector(cfg["wake"])
    data = open(path, "rb").read()
    hits = []
    for i in range(0, len(data) - 1, 640):
        hits += det.push(data[i:i + 640])
    print("hits:", hits)
    return 1 if not hits else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-c", "--config", default="config.yml")
    ap.add_argument("--check", action="store_true", help="load models and exit")
    ap.add_argument("--selftest", metavar="RAW", help="detect on a 16k s16le raw file")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = yaml.safe_load(open(args.config))
    if args.selftest:
        raise SystemExit(selftest(cfg, args.selftest))
    det = Detector(cfg["wake"])
    if args.check:
        log.info("OK: %d wake word(s) compiled, threshold %.2f", len(det.words), det.threshold)
        return
    listen(cfg, det, Notifier(cfg["notify"]))


if __name__ == "__main__":
    main()
