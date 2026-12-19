#!/data/data/com.termux/files/usr/bin/bash
# One-time setup inside Termux on any 64-bit Android phone (arm64, 4 GB RAM or more).
# Builds llama.cpp and sherpa-onnx for this phone's CPU, downloads the models, and starts Vivi.
# Safe to run again: finished steps are skipped.
#
#   termux-setup-storage          (once, so Termux can read Download/)
#   bash ~/storage/downloads/vivi/setup_termux.sh
set -e
SRC="$HOME/storage/downloads/vivi"
[ -d "$SRC" ] || SRC="$(cd "$(dirname "$0")" && pwd)"

echo "== 1/6 packages"
yes | pkg upgrade -y >/dev/null
pkg install -y git cmake clang make ninja python ffmpeg curl termux-api util-linux >/dev/null

echo "== 2/6 copying Vivi files into ~"
for f in vivi.py start_server.sh cpu_profile.sh phone_build.sh phone_build_sherpa.sh \
         phone_build_sttd.sh stt_daemon.c tts_daemon.c phone_build_ttsd.sh; do
  [ -f "$SRC/$f" ] && cp -f "$SRC/$f" "$HOME/$f"
done
mkdir -p ~/.termux ~/models
grep -q "^allow-external-apps *= *true" ~/.termux/termux.properties 2>/dev/null \
  || echo "allow-external-apps = true" >> ~/.termux/termux.properties
termux-reload-settings 2>/dev/null || true
. ~/cpu_profile.sh
echo "   CPU: $N_CORES cores, fast cores $BIG_CORES, arch $ARM_ARCH"

echo "== 3/6 llama.cpp"
[ -x ~/llama.cpp/build/bin/llama-server ] || bash ~/phone_build.sh

echo "== 4/6 language model (Qwen3.5-0.8B, ~550 MB)"
LLM=~/models/qwen35-0.8b-Q4_K_M.gguf
if [ ! -f "$LLM" ]; then
  name=$(curl -s https://huggingface.co/api/models/unsloth/Qwen3.5-0.8B-GGUF \
         | grep -o '"rfilename":"[^"]*Q4_K_M[^"]*\.gguf"' | head -1 | cut -d'"' -f4)
  [ -n "$name" ] || { echo "Could not find the Q4_K_M file on Hugging Face"; exit 1; }
  curl -L --fail -o "$LLM.part" "https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/$name"
  mv "$LLM.part" "$LLM"
fi

echo "== 5/6 speech recognition (sherpa-onnx + Zipformer-vi, ~80 MB)"
[ -x ~/sherpa-onnx/build/bin/sherpa-onnx-offline ] || bash ~/phone_build_sherpa.sh
[ -x ~/sherpa-onnx/build/bin/stt-daemon ] || bash ~/phone_build_sttd.sh
Z=sherpa-onnx-zipformer-vi-int8-2025-04-20
if [ ! -d ~/models/$Z ]; then
  curl -L --fail -o ~/models/$Z.tar.bz2 \
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$Z.tar.bz2"
  tar xjf ~/models/$Z.tar.bz2 -C ~/models && rm ~/models/$Z.tar.bz2
fi

echo "== 6/6 neural voice (optional)"
if [ -d ~/storage/downloads/vieneu-phone ] && [ ! -x ~/sherpa-onnx/build/bin/tts-daemon ]; then
  bash ~/phone_build_ttsd.sh
else
  echo "   skipped: Vivi will use the phone's own text-to-speech voice"
fi

echo
echo "Done. Start Vivi with:  bash ~/start_server.sh && python ~/vivi.py --serve"
echo "or just open the Vivi app, it starts the server by itself."
