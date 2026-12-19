#!/usr/bin/env python3
"""Phone wakeword server.

Phone app streams mic audio as raw PCM (16 kHz, s16le, mono) over TCP.
Pipeline mirrors the Mumble keyword-bot:
  energy gate -> Alkove Spot (counts wake words) -> rolling buffer ->
  GigaAM local ASR -> fuzzy phrase match -> Telegram / ntfy notification.
"""
import argparse
import difflib
import logging
import os
import queue
import socket
import threading
import unicodedata
from collections import deque

import alkove
import numpy as np
import requests
import yaml

log = logging.getLogger("wakeword")
BLOCK = 960  # 30 ms @ 16 kHz int16


def norm_words(s):
    """Lowercase, strip diacritics and punctuation -> list of word tokens."""
    s = unicodedata.normalize("NFD", s.lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    s = "".join(c if c.isalnum() else " " for c in s)
    return [w for w in s.split() if w]


def phrase_match(target_words, hyp_words, word_sim=1.0, exact_short=True, ordered=False):
    """(ratio, matched target words). Same matcher as the keyword-bot:
    each target word fuzzy-matches a DISTINCT hypothesis word; extra words
    between anchors are tolerated. exact_short: <= 3-char words need >= 0.85.
    ordered=True enforces left-to-right order."""
    if not target_words:
        return 0.0, []
    hit, matched, pos, used = 0, [], 0, set()
    for tw in target_words:
        thr = max(word_sim, 0.85) if (exact_short and len(tw) <= 3) else word_sim
        best, bi = -1.0, -1
        for i in range(pos if ordered else 0, len(hyp_words)):
            if i in used:
                continue
            r = difflib.SequenceMatcher(None, tw, hyp_words[i], autojunk=False).ratio()
            if r > best:
                best, bi = r, i
        if best >= thr:
            hit += 1
            matched.append(tw)
            used.add(bi)
            if ordered:
                pos = bi + 1
    return hit / len(target_words), matched


def is_hallucination(hyp_words, max_repeats=2, max_words=30):
    """Repeated words/bigrams or too-long output = ASR loop on noise."""
    if len(hyp_words) > max_words:
        return True
    for n in (1, 2):
        grams = [tuple(hyp_words[i:i + n]) for i in range(len(hyp_words) - n + 1)]
        if any(grams.count(g) > max_repeats for g in set(grams)):
            return True
    return False


def trim_silence(pcm, threshold, head=0.2, tail=0.4):
    """Drop leading silence (keep head s) and trailing silence (keep tail s)."""
    frame = 960
    voiced = [i for i in range(0, len(pcm) - frame + 1, frame)
              if _rms(pcm[i:i + frame]) >= threshold]
    if not voiced:
        return pcm
    start = max(0, voiced[0] - int(32000 * head))
    end = min(len(pcm), voiced[-1] + frame + int(32000 * tail))
    return pcm[start:end]


def _rms(pcm):
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(x * x))) if x.size else 0.0


class Detector:
    """Spot wake-word gate. Feed it 16 kHz s16le PCM; get events back."""

    def __init__(self, w, asr_enabled=False):
        self.langs = list(w.get("langs", ["ro", "en"]))
        self.threshold = float(w.get("score_threshold", -2.0))
        self.min_words = int(w.get("min_words", 1))
        self.arm_window = float(w.get("arm_window", 5.0))
        self.cooldown = float(w.get("cooldown_seconds", 8.0))
        self.preroll = int(32000 * float(w.get("preroll_seconds", 3.0)))
        self.context = w.get("context", "anywhere")
        self.energy_gate = bool(w.get("energy_gate", True))
        self.gate_hangover = float(w.get("gate_hangover_seconds", 0.5))
        self.asr_enabled = asr_enabled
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
        self.buf = bytearray()
        self.armed = False
        self.armed_at = 0.0
        self.silence = 0.0
        self.hangover_until = 0.0
        self.seen_speech = False
        self.armed_words = []
        self.armed_score = 0.0

    def push(self, pcm16, w_cfg=None, a_cfg=None):
        a = a_cfg or {}
        max_buf = self.preroll * 2 + int(32000 * float(a.get("max_utterance_seconds", 5.0)))
        energy_thr = int(a.get("energy_threshold", 40))
        self.pending.extend(pcm16)
        events = []
        while len(self.pending) >= BLOCK:
            block = bytes(self.pending[:BLOCK])
            del self.pending[:BLOCK]
            self.clock += 0.03
            self.buf.extend(block)
            if len(self.buf) > max_buf:
                del self.buf[:len(self.buf) - max_buf]
            rms = _rms(block)
            if rms >= energy_thr:
                self.hangover_until = self.clock + self.gate_hangover
                self.seen_speech = True
            # keep leading audio: Spot mis-detects when its stream starts on a voiced block
            skip = self.energy_gate and self.seen_speech and self.clock > self.hangover_until
            if skip:
                # reset acoustic state across silence; never splice old speech in
                self.listener = None
                heard_list = []
            else:
                if self.listener is None:
                    self.listener = alkove.Listener(self.models, self.words, context=self.context)
                audio = np.frombuffer(block, dtype=np.int16).astype(np.float32) * np.float32(1 / 32768)
                heard_list = self.listener.push(audio)
            for heard in heard_list:
                for word, score in heard.scores:
                    if score >= self.threshold:
                        self.recent.append((self.clock, word, float(score)))
            while self.recent and self.clock - self.recent[0][0] > self.arm_window:
                self.recent.popleft()
            is_speech = rms >= energy_thr
            if self.armed:
                self.silence = 0.0 if is_speech else self.silence + 0.03
                if (self.silence >= float(a.get("silence_seconds", 0.35))
                        or self.clock - self.armed_at >= float(a.get("max_utterance_seconds", 5.0))):
                    events.append({
                        "type": "fragment", "pcm": bytes(self.buf),
                        "words": self.armed_words, "score": self.armed_score,
                    })
                    self.armed = False
                    self.buf.clear()
                    self.cooldown_until = self.clock + self.cooldown
                continue
            distinct = {w for _, w, _ in self.recent}
            if len(distinct) >= self.min_words and self.clock >= self.cooldown_until:
                best = max(s for _, _, s in self.recent)
                self.recent.clear()
                if not self.asr_enabled:
                    self.cooldown_until = self.clock + self.cooldown
                    events.append({"type": "hit", "words": sorted(distinct), "score": best})
                else:
                    self.armed = True
                    self.armed_at = self.clock
                    self.armed_words = sorted(distinct)
                    self.armed_score = best
                    self.silence = 0.0
        return events


class AsrConfirm:
    """GigaAM confirmation: transcribe a fragment and fuzzy-match the wake phrase."""

    def __init__(self, cfg, phrases):
        from gigaam_asr import GigaAM
        self.model = GigaAM(cfg["model_path"], cpu_threads=int(cfg.get("cpu_threads", 8)))
        self.language = cfg.get("language", "ro")
        self.word_sim = float(cfg.get("word_sim", 1.0))
        self.min_match = float(cfg.get("min_match", 1.0))
        self.order = bool(cfg.get("match_order", False))
        self.exact_short = bool(cfg.get("exact_short_words", True))
        self.min_speech = float(cfg.get("min_speech_seconds", 0.4))
        self.min_rms = float(cfg.get("min_fragment_rms", 30))
        self.energy_thr = int(cfg.get("energy_threshold", 40))
        self.max_hyp = int(cfg.get("max_hyp_words", 30))
        self.max_rep = int(cfg.get("max_word_repeats", 2))
        self.phrases = list(phrases)

    def confirm(self, ev):
        pcm = trim_silence(ev["pcm"], self.energy_thr)
        if len(pcm) < int(32000 * self.min_speech):
            log.info("REJECT reason=insufficient_speech dur=%.2fs", len(pcm) / 32000.0)
            return None
        rms = _rms(pcm)
        if rms < self.min_rms:
            log.info("REJECT reason=too_quiet rms=%.0f", rms)
            return None
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        text = self.model.transcribe(audio, language=self.language).strip()
        hyp = norm_words(text)
        if not hyp:
            log.info("REJECT reason=empty_transcription")
            return None
        if is_hallucination(hyp, max_repeats=self.max_rep, max_words=self.max_hyp):
            log.info("REJECT reason=hallucination heard=%r", text)
            return None
        best = (0.0, [], "")
        for phrase in self.phrases:
            ratio, matched = phrase_match(norm_words(phrase), hyp, self.word_sim,
                                          exact_short=self.exact_short, ordered=self.order)
            if ratio > best[0]:
                best = (ratio, matched, phrase)
        ratio, matched, phrase = best
        if ratio >= self.min_match:
            return {"words": matched or norm_words(phrase), "score": ev["score"],
                    "text": text, "ratio": ratio}
        log.info("REJECT heard=%r best=%.2f", text, ratio)
        return None


class Notifier:
    def __init__(self, cfg):
        self.cfg = cfg
        self.backend = cfg.get("backend", "telegram")
        self.channels = ["telegram", "ntfy"] if self.backend == "both" else [self.backend]

    def send(self, source, hit):
        text = "🔔 Wake word: %s (score %.2f) — %s" % (
            ", ".join(hit["words"]), hit["score"], source)
        if hit.get("text"):
            text += "\nHeard: %s" % hit["text"]
        for ch in self.channels:
            try:
                if ch == "telegram":
                    t = self.cfg["telegram"]
                    base = t.get("api_base", "https://api.telegram.org").rstrip("/")
                    r = requests.post(
                        "%s/bot%s/sendMessage" % (base, t["bot_token"]),
                        json={"chat_id": t["chat_id"], "text": text},
                        timeout=float(t.get("timeout", 10)))
                    r.raise_for_status()
                elif ch == "ntfy":
                    requests.post(self.cfg["ntfy"]["url"], data=text.encode(), timeout=10).raise_for_status()
                else:
                    raise ValueError("unknown notify.backend: %s" % ch)
                log.info("NOTIFY ok (%s): %s", ch, text.replace("\n", " | "))
            except Exception as exc:
                log.error("NOTIFY %s failed: %s", ch, exc)


def asr_loop(asr, notifier, source, q):
    while True:
        ev = q.get()
        try:
            res = asr.confirm(ev)
        except Exception as exc:
            log.error("ASR failed: %s", exc)
            continue
        if res:
            log.info("CONFIRM phrase=%r ratio=%.2f score=%.2f",
                     " ".join(res["words"]), res["ratio"], res["score"])
            notifier.send(source, res)


def listen(cfg, detector, notifier, asr=None):
    host = cfg["listen"].get("host", "0.0.0.0")
    port = int(cfg["listen"]["port"])
    source = cfg["listen"].get("name", "Microfon")
    asr_q = None
    if asr is not None:
        asr_q = queue.Queue(maxsize=2)
        threading.Thread(target=asr_loop, args=(asr, notifier, source, asr_q),
                         daemon=True, name="asr").start()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    log.info("listening on %s:%d (wake words: %s, asr: %s)", host, port,
             ", ".join(cfg["wake"]["words"]), "gigaam" if asr else "off")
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
                    events = detector.push(data, cfg.get("wake"), cfg.get("asr"))
                for ev in events:
                    if ev["type"] == "hit":
                        log.info("WAKE words=%s score=%.2f", ev["words"], ev["score"])
                        notifier.send(source, ev)
                    elif asr_q is not None:
                        log.info("ARM words=%s score=%.2f -> GigaAM", ev["words"], ev["score"])
                        try:
                            asr_q.put_nowait(ev)
                        except queue.Full:
                            pass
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


def selftest(cfg, path, asr=None):
    """Feed a raw 16 kHz s16le file through the detector (offline check)."""
    det = Detector(cfg["wake"], asr_enabled=asr is not None)
    data = open(path, "rb").read()
    hits = []
    for i in range(0, len(data) - 1, 640):
        for ev in det.push(data[i:i + 640], cfg.get("wake"), cfg.get("asr")):
            if ev["type"] == "hit":
                hits.append({"words": ev["words"], "score": ev["score"]})
            elif asr is not None:
                res = asr.confirm(ev)
                if res:
                    hits.append({"words": res["words"], "score": res["score"],
                                 "heard": res["text"], "ratio": round(res["ratio"], 2)})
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
    asr_cfg = cfg.get("asr") or {}
    asr = None
    if asr_cfg.get("enabled"):
        if not os.path.isabs(asr_cfg["model_path"]):
            asr_cfg["model_path"] = os.path.join(
                os.path.dirname(os.path.abspath(args.config)), asr_cfg["model_path"])
        asr = AsrConfirm(asr_cfg, cfg["wake"]["words"])
        log.info("GigaAM model loaded: %s", asr_cfg["model_path"])
    if args.selftest:
        raise SystemExit(selftest(cfg, args.selftest, asr))
    det = Detector(cfg["wake"], asr_enabled=asr is not None)
    if args.check:
        log.info("OK: %d wake word(s) compiled, threshold %.2f, asr: %s",
                 len(det.words), det.threshold, "gigaam" if asr else "off")
        return
    listen(cfg, det, Notifier(cfg["notify"]), asr)


if __name__ == "__main__":
    main()
