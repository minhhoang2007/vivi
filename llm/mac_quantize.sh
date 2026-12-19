#!/usr/bin/env bash
# Build CPU-tuned, task-tuned quantized models on the Mac, then push them to the Galaxy A15.
#
# Models (picked for Siri-like speed on Helio G99):
#   Qwen3.5-2B   main brain: chat, web answers, tool calls
#   Qwen3.5-0.8B fast fallback for quick commands
#
# Optimizations:
#   1. imatrix from calibration.txt (assistant chat + tool calls + web answers):
#      the quantizer keeps the weights that matter for THIS kind of use more precise.
#   2. Q4_0 and IQ4_NL: both get repacked into dotprod-friendly layouts on Arm,
#      Q4_0 is also accelerated by KleidiAI. Q4_K_M kept as a quality reference.
#   3. Embedding + output layers kept at Q8_0: small size cost, noticeably better
#      tool-call JSON and word choice for small models.
#
# Put calibration.txt next to this script. Run on Mac (Wi-Fi, ~3 GB):  bash mac_quantize.sh
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
CALIB="$HERE/calibration.txt"
[ -f "$CALIB" ] || { echo "calibration.txt not found next to this script"; exit 1; }

brew list llama.cpp >/dev/null 2>&1 || brew install llama.cpp
python3 -m venv ~/hf-venv
source ~/hf-venv/bin/activate
pip install -q -U huggingface_hub

mkdir -p ~/phone-llm && cd ~/phone-llm

# "bash mac_quantize.sh small" = only the 0.8B model (smaller download).
MODE=${1:-all}
hf download unsloth/Qwen3.5-0.8B-GGUF --include "*Q8_0*.gguf" --local-dir src-0.8b
[ "$MODE" = small ] || hf download unsloth/Qwen3.5-2B-GGUF --include "*Q8_0*.gguf" --local-dir src-2b

build () {
  local SRC=$1 NAME=$2
  [ -f "$NAME.imatrix" ] || llama-imatrix -m "$SRC" -f "$CALIB" -o "$NAME.imatrix" -c 512
  for Q in Q4_0 IQ4_NL Q4_K_M; do
    OUT="$NAME-$Q.gguf"
    [ -f "$OUT" ] || llama-quantize --allow-requantize --imatrix "$NAME.imatrix" \
      --token-embedding-type q8_0 --output-tensor-type q8_0 \
      "$SRC" "$OUT" "$Q"
  done
}
build "$(ls src-0.8b/*.gguf | grep -v mmproj | head -1)" qwen35-0.8b
[ "$MODE" = small ] || build "$(ls src-2b/*.gguf | grep -v mmproj | head -1)" qwen35-2b

ls -lh qwen35-*.gguf

echo
echo "Pushing to phone (USB debugging on, cable in)..."
adb shell mkdir -p /sdcard/Download/llm
for f in qwen35-*.gguf; do adb push "$f" /sdcard/Download/llm/; done
echo "Done. In Termux run: bash ~/storage/downloads/phone_bench.sh"
