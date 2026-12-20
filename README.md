# phone-wakeword — a wake word on your phone, keyword-bot style

A wake word on any Android phone: the app streams the microphone in real time to
a small Python server that spots the word with **Alkove Spot** (on-device,
offline open-vocabulary keyword spotting), confirms the phrase with **GigaAM**
(local offline ASR, like the keyword-bot) and sends a **Telegram** (or ntfy)
notification when you say the word you chose.

```
Phone (app "Phone Wakeword") ──TCP 9011, PCM 16 kHz──▶ Python server (Alkove Spot) ──▶ Telegram / ntfy
```

Audio is never stored: it passes through the detector in real time and is
discarded. The only thing leaving the server is the notification message.

---

## 1. What you need

- **your own Linux VPS** (any provider — Hetzner, DigitalOcean, Contabo, etc.;
  CPU-only, no GPU needed: 1 vCPU works; 2 GB RAM minimum and 4 GB comfortable
  because GigaAM peaks at ~1.2 GB; 1 GB is enough only with `asr.enabled: false`)
  with Python 3.10–3.12 and internet access
  (first run downloads the Alkove models, ~5 MB, into `~/.cache/alkove`)
- an Android phone, Android 8+ (minSdk 26)
- a Telegram bot: token from [@BotFather](https://t.me/BotFather) and your chat id
- TCP port 9011 reachable from the phone to the server (or Tailscale / VPN)

---

## 2. Your own server on a VPS — step by step

Everything below runs on **your** VPS: each user sets up their own server; there
is no shared or central server. The phone connects straight to your VPS's
public IP.

### 2.0 Deploy on your VPS

```bash
ssh root@<VPS_IP>
apt update && apt install -y python3.12 python3.12-venv git ffmpeg
ufw allow 22/tcp && ufw allow 9011/tcp     # firewall on the VPS
# and in your provider's dashboard: allow inbound TCP 9011 in the security group
```

Then clone the repo onto the VPS and continue with 2.1.

### 2.1 Install (requirements explained, with every command)

One-shot script (does everything in 2.1 + 2.2 + `--check`; add `--no-asr` to
skip the 519 MB GigaAM model):

```bash
bash install.sh
```

The manual steps the script runs:

```bash
git clone <REPO_URL> phone-wakeword && cd phone-wakeword/server
python3.12 -m venv venv                      # isolated Python env
venv/bin/pip install --upgrade pip           # optional, avoids old resolver issues
venv/bin/pip install -r requirements.txt     # installs ALL deps below in one go
```

What each line of `server/requirements.txt` is for:

| Package | Why it is needed |
|---|---|
| `alkove==0.6.0` | Alkove Spot — on-device wake-word spotting (open vocabulary, offline). Downloads its ~5 MB models on first run into `~/.cache/alkove`. |
| `numpy>=1.21` | audio buffers (float32) for Spot and GigaAM |
| `PyYAML==6.0.1` | reads `config.yml` |
| `requests==2.31.0` | sends the Telegram / ntfy notification |
| `onnxruntime>=1.23.2` | runs the GigaAM ONNX graphs on CPU |
| `sentencepiece==0.2.2` | GigaAM tokenizer (model tokens → text) |

Notifications go out to Telegram, ntfy, or **both** (`notify.backend: both`).

### 2.2 Install the GigaAM model (local ASR confirmation)

Spot only **arms** on the wake word; GigaAM then transcribes the fragment and
the full phrase must match before a notification is sent (same idea as the
keyword-bot). The model is not in git (~519 MB); download it into
`server/models/`:

```bash
venv/bin/pip install huggingface_hub          # downloader tool (one-off)
venv/bin/huggingface-cli download ai-babai/gigaam-multilingual-v2-onnx \
    --include "int4/*" --local-dir models/hf
mv models/hf/int4 models/gigaam-multilingual-v2-int4
rm -rf models/hf
cd models/gigaam-multilingual-v2-int4 && sha256sum -c --ignore-missing SHA256SUMS && cd ../..
```

Resulting layout expected by `config.yml` (`asr.model_path`):

```
server/models/gigaam-multilingual-v2-int4/
  config.json  manifest.json  SHA256SUMS
  multilingual_v2_rnnt_encoder.int4.onnx        # 496 MB
  multilingual_v2_rnnt_advance.onnx
  multilingual_v2_rnnt_mel.npz
  multilingual_v2_rnnt_e2e_tokenizer.model
  multilingual_v2_rnnt_raw_tokenizer.model
```

Precision: INT4 is the default and the best trade-off — the publisher's own
benchmark shows INT8 is *slower* and bigger with no accuracy gain (formatted
WER 5.20% INT8 vs 4.85% INT4 on 80 FLEURS clips). To try INT8 anyway, download
the root package of `ai-babai/gigaam-multilingual-v2-onnx` into
`server/models/gigaam-multilingual-v2-int8` and point `asr.model_path` to it
(both manifests are supported; ~+200 MB RAM).

Cost: CPU only (onnxruntime CPUExecutionProvider), ~1.2 GB RAM peak with
prepacking on (same as keyword-bot) — or ~700 MB with `session.disable_prepacking=1`
in `gigaam_asr.py` (~4x slower decode); ~1–2 s decode per confirmation on a
multi-core CPU, ~3–4 s on a single core. To skip
GigaAM entirely (no download, low RAM, Spot-only, more false positives) set
`asr.enabled: false` in `config.yml`.

### 2.3 Configure

```bash
cp config.example.yml config.yml
nano config.yml
```

The minimum to change:

```yaml
wake:
  words: ["computer"]        # your wake word: any word or phrase (several allowed)
  langs: ["ro", "en"]        # the language(s) you pronounce it in
notify:
  backend: telegram          # telegram, ntfy, or both
  telegram:
    bot_token: "123456:TOKEN_FROM_BOTFATHER"
    chat_id: "123456789"
```

**Pick your own wake word:** it is not fixed — put whatever word or phrase you
like in `wake.words` ("computer", "jarvis", "hey assistant", your name) and set
`wake.langs` to the language you say it in. Nothing needs training: Alkove Spot
compiles the word locally at startup. The repo example is "computer"; replace it
with yours. GigaAM confirmation is on by default (`asr.enabled: true`, model from
step 2.2); set `asr.enabled: false` to skip it (Spot-only).

**Getting `chat_id`:** send `/start` to your bot in Telegram, then:

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | grep -o '"chat":{"id":[-0-9]*'
```

### 2.4 Verify (without the phone)

```bash
# loads Alkove Spot + GigaAM and compiles the wake word from config.yml
venv/bin/python wakeword_bot.py --check
# -> OK: 1 wake word(s) compiled, threshold -2.00, asr: gigaam

# offline test: any wav saying your wake word -> raw 16 kHz, then selftest
ffmpeg -i wake.wav -ar 16000 -ac 1 -f s16le wake.raw
venv/bin/python wakeword_bot.py --selftest wake.raw
# -> hits: [{'words': ['computer'], 'score': -1.99, 'heard': 'Computer, ...', 'ratio': 1.0}]
# exit 0 = confirmed, 1 = no hit
# tip: append ~1.5 s of silence at the end of the wav so GigaAM closes the fragment
```

### 2.5 Run

```bash
venv/bin/python wakeword_bot.py -c config.yml
```

The log shows `listening on 0.0.0.0:9011 (wake words: computer, asr: gigaam)`,
`phone connected from <ip>` when the phone connects, `ARM words=[...] -> GigaAM`
when Spot hears the wake word, then `CONFIRM phrase=... ratio=1.00` (or
`REJECT heard=...`) and `NOTIFY ok`.

Open the port in your VPS firewall (e.g. `ufw allow 9011/tcp`) and in your
provider's security group — without both, the phone cannot reach the server.

### 2.6 As a systemd service (starts on boot)

```bash
sudo cp server/wakeword-bot.service /etc/systemd/system/
# adjust the paths in the unit if you did not install to /opt/phone-wakeword
sudo systemctl daemon-reload
sudo systemctl enable --now wakeword-bot
journalctl -u wakeword-bot -f
```

---

## 3. The phone app

### Option A — prebuilt APK

Download `phone-wakeword.apk` from **Releases**
(https://github.com/alexmoldovan97am-cell/phone-wakeword/releases/latest) or
use the copy in the repo (`apk/phone-wakeword.apk`):

```bash
adb install -r -g phone-wakeword.apk
```

(or copy the file to the phone and open it, allowing installs from unknown
sources).

### Option B — build from source

Open the `android/` folder in Android Studio and press **Run**, or:

```bash
cd android
ANDROID_HOME=/path/to/android-sdk gradle assembleDebug
# -> app/build/outputs/apk/debug/app-debug.apk
```

### Usage

1. Open **Phone Wakeword**.
2. Type your VPS public IP and port (9011) into the fields on screen.
3. Press **Start** and grant the microphone + notifications permissions.
4. Status should read `Live`; the slider is the microphone gain (1–16×, handy
   if the phone sits further away).
5. The server log shows `phone connected from <ip>`.

Keep the service alive in the background: **Settings → Apps → Phone Wakeword →
Battery → Unrestricted** (some phones also require "Autostart" / "Run in
background").

---

## 4. End-to-end test

With the server running and the phone connected (or without a phone, using a
raw file):

```bash
# no phone: stream a raw 16 kHz file into the server in 20 ms frames
python3 tools/feed.py <SERVER_IP> 9011 wake.raw
```

Say the word on the phone → within 1–2 s Telegram delivers
`🔔 Wake word: computer (score -1.99) — Microfon`.

### 4.1 Response time — what to expect

Latency = Spot (instant, on the same 30 ms frame) + GigaAM confirmation. Spot
is effectively free; GigaAM decode is the whole wait:

| CPU | model load (once at startup) | decode per wake (~3.6 s audio) | wake → notification |
|---|---|---|---|
| 12 cores | 7.8 s | 0.8 s | ~1 s |
| 1 core (1 vCPU VPS) | 8.3 s | 3.1 s | ~2–4 s |

So on a 1 vCPU VPS expect the Telegram/ntfy message about 2–4 s after you
finish saying the wake word; with 2+ cores ~1–2 s. The model loads once at
startup (not per wake), so the first wake is already fast. More cores help the
decode; `cpu_threads` in `asr:` caps the ONNX threads.

`install.sh` detects the core count and writes `asr.cpu_threads` in `config.yml`
(cores capped at 8: 1 core → `cpu_threads: 1`, 4 cores → `4`, 12 cores → `8`)
and prints the expected wake → notification time.

Measure it yourself on your VPS, including a simulated single core:

```bash
# full speed on this machine
server/venv/bin/python tools/bench.py server/config.yml wake.raw
# forced to 1 core (use this if your VPS has 1 vCPU)
taskset -c 0 server/venv/bin/python tools/bench.py server/config.yml wake.raw
# -> audio 3.6s | load 8.3s | decode 3.1s | 'Computer pornește sistemul'
```

---

## 5. Tuning

| Setting under `wake:` | Effect |
|---|---|
| `words` | your wake word: the list of words/phrases that trigger. Each is compiled from the language lexicon |
| `langs` | pronunciation language: `["ro"]`, `["en"]`, or both if you speak with an accent |
| `min_words` | how many distinct words from the list inside `arm_window` trigger. `1` = any; `2` = stricter, fewer false positives |
| `score_threshold` | Spot threshold (log-prob, default `-2.0`, same as keyword-bot). Lower = more sensitive; higher (e.g. `-1.0`) = stricter |
| `preroll_seconds` | audio kept before the wake word (part of the fragment GigaAM confirms) |

| Setting under `asr:` | Effect |
|---|---|
| `enabled` | `true` = GigaAM confirms before notifying; `false` = Spot-only |
| `model_path` | GigaAM package dir (relative to `config.yml`) |
| `language` | GigaAM language hint (`ro`, `en`, ...) |
| `cpu_threads` | ONNX threads (default `8`, same as keyword-bot) |
| `min_match` | fraction of `wake.words` that must match the transcription (default `1.0` = whole phrase) |
| `word_sim` | per-word fuzzy similarity threshold (default `1.0`) |
| `match_order` | `true` = wake words must appear in order (default `false`) |
| `exact_short_words` | <= 3-char words need similarity >= 0.85 (default `true`) |
| `min_speech_seconds` | reject fragments with less voiced audio (default `0.4`) |
| `min_fragment_rms` | reject fragments quieter than this (default `30`) |
| `max_hyp_words` / `max_word_repeats` | hallucination filter (defaults `30` / `2`) |
| `silence_seconds` | trailing silence that closes the fragment (default `0.35`) |
| `max_utterance_seconds` | fragment cap |
| `arm_window` | seconds within which the words must appear (default 5 s) |
| `cooldown_seconds` | pause between two notifications for the same word (default 8 s) |
| `energy_gate` | skip silence frames before Spot (~3x less CPU), default `true` |
| `gate_hangover_seconds` | keep feeding Spot this long after speech stops (default 0.5 s) |

- **Short words** ("stop", "go") can produce false positives: use `min_words: 2`
  with two words, or a longer/distinctive word.
- **Multi-word phrases**: put every word in `words` and set `min_words` to their
  count (or lower if any single word should trigger).
- **Defaults** are copied 1:1 from the working Mumble keyword-bot (Spot
  threshold `-2.0`, `arm_window: 5.0`, `preroll_seconds: 3.0`,
  `cooldown_seconds: 8.0`, `energy_gate: true` + `gate_hangover_seconds: 0.5`,
  GigaAM `cpu_threads: 8`, `min_match: 1.0`, `word_sim: 1.0`,
  `exact_short_words: true`, `silence_seconds: 0.35`, `energy_threshold: 40`,
  `min_speech_seconds: 0.4`, `min_fragment_rms: 30`, `max_hyp_words: 30`,
  `max_word_repeats: 2`). Only `wake.words` / `wake.langs` are yours to choose.

---

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| no `phone connected` in the log | wrong IP/port in the app; firewall/security group on 9011; phone and server must see each other (same LAN or VPN) |
| app shows `Live` but nothing triggers | `score_threshold` too high → lower it; the word is not pronounced as the lexicon expects (wrong `langs`); speak more clearly; check with `--selftest` on your own recording |
| false positives | raise `score_threshold` toward `-1.0`, or `min_words: 2`, or a longer `cooldown_seconds` |
| app dies in the background | Battery → Unrestricted; allow autostart (Chinese OEMs) |
| want both channels | set `notify.backend: both` and fill in both `notify.telegram` and `notify.ntfy`; each channel is sent independently (one failing does not block the other) |
| port is public | anyone can stream audio into your VPS port (only your word triggers, but it costs CPU) — restrict 9011 in the firewall to your phone's IP, or use Tailscale and set `listen.host` to the Tailscale IP |
| `--check` fails downloading models | the server has no internet on first run; Alkove models are cached in `~/.cache/alkove` |

---

## 7. How it works

- **The app** (`android/`): `AudioRecord` at 16 kHz (or 48 kHz → averaged down
  to 16 kHz), PCM s16le mono in 20 ms frames, sent over TCP with automatic
  reconnect; foreground service with a wake lock so Android does not kill it.
- **The server** (`server/wakeword_bot.py`): listens on TCP, splits into 30 ms
  blocks and feeds them to `alkove.Listener` (Spot, `anywhere` context); a
  sliding window of spotted words → when the number of distinct words ≥
  `min_words` and cooldown has passed → Spot ARMS, the rolling buffer (preroll
  + speech until trailing silence) goes to GigaAM (`server/gigaam_asr.py`), the
  transcription is fuzzy-matched against `wake.words` (`min_match`, `word_sim`)
  → notification only on match. The newest connection wins (one active source
  at a time).
- Fully offline: Spot and GigaAM run locally on CPU; ~2% of one core for Spot
  per audio stream, ~1.2 GB RAM peak for GigaAM (loaded once) and ~1–4 s per
  confirmation depending on cores. Nothing leaves the host except the Telegram/ntfy message.

## Repo layout

```
README.md
install.sh                    one-shot installer (system deps, venv, requirements, GigaAM model, --check)
server/wakeword_bot.py        the server (TCP → Spot → GigaAM confirm → notification)
server/gigaam_asr.py          GigaAM ONNX wrapper (from ai-babai/gigaam-multilingual-v2-onnx, MIT)
server/config.example.yml     example configuration
server/requirements.txt       Python dependencies (each line commented)
server/models/                GigaAM weights (download, not in git)
server/wakeword-bot.service   systemd unit
tools/feed.py                 stream a raw 16 kHz file into the server (test without phone)
tools/bench.py                measure GigaAM load + decode time (use taskset -c 0 for 1 vCPU)
android/                      Android app source (build with Gradle/Android Studio)
apk/phone-wakeword.apk        prebuilt APK
```

## License

MIT.
