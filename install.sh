#!/usr/bin/env bash
# Installs everything the wakeword server needs on a fresh Debian/Ubuntu VPS.
# Usage: bash install.sh [--no-asr]
set -euo pipefail
unset PYTHONPATH PYTHONHOME   # keep pip from "finding" packages outside the venv
cd "$(dirname "$0")/server"

ASR=1
[ "${1:-}" = "--no-asr" ] && ASR=0

SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"

# 1. system packages
if ! command -v python3.12 >/dev/null; then
  echo "== installing system packages (python3.12, venv, ffmpeg)"
  $SUDO apt-get update
  $SUDO apt-get install -y python3.12 python3.12-venv ffmpeg curl
fi

# 2. Python venv + requirements
echo "== creating venv and installing requirements"
python3.12 -m venv venv
venv/bin/pip install --upgrade pip
venv/bin/pip install -r requirements.txt

# 3. GigaAM model (local ASR confirmation)
if [ "$ASR" = 1 ]; then
  if [ ! -f models/gigaam-multilingual-v2-int4/manifest.json ]; then
    echo "== downloading GigaAM model (~519 MB)"
    venv/bin/pip install huggingface_hub
    DL="venv/bin/huggingface-cli"
    [ -x "$DL" ] || DL="venv/bin/hf"
    $DL download ai-babai/gigaam-multilingual-v2-onnx \
        --include "int4/*" --local-dir models/hf
    rm -rf models/gigaam-multilingual-v2-int4
    mv models/hf/int4 models/gigaam-multilingual-v2-int4
    rm -rf models/hf
    (cd models/gigaam-multilingual-v2-int4 && sha256sum -c --ignore-missing SHA256SUMS)
  fi
else
  echo "== skipping GigaAM (--no-asr)"
fi

# 4. config (cpu_threads = detected cores, capped at 8 like keyword-bot)
CORES=$(nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo)
THREADS=$(( CORES < 8 ? CORES : 8 ))
[ "$THREADS" -lt 1 ] && THREADS=1
if [ ! -f config.yml ]; then
  cp config.example.yml config.yml
  sed -i "s/^\(  cpu_threads:\).*/\1 $THREADS/" config.yml
  if [ "$ASR" = 0 ]; then
    sed -i 's/^  enabled: true$/  enabled: false/' config.yml
  fi
  echo "== created config.yml: detected $CORES CPU core(s) -> asr.cpu_threads: $THREADS"
  if [ "$THREADS" -ge 2 ]; then
    echo "   expect the notification ~1-2 s after the wake word"
  else
    echo "   expect the notification ~2-4 s after the wake word"
  fi
fi
echo "== detected $CORES CPU core(s), asr.cpu_threads in config: $(grep -m1 'cpu_threads' config.yml | tr -d ' ')"

# 5. verify
echo "== verifying installation"
venv/bin/python wakeword_bot.py -c config.yml --check
echo "== done. Start with: server/venv/bin/python server/wakeword_bot.py -c server/config.yml"
