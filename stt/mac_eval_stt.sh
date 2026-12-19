#!/usr/bin/env bash
# Pull your recorded sentences from the phone and compare PhoWhisper-base with Zipformer-vi.
# Run on a Mac with the phone connected over USB:  bash mac_eval_stt.sh   (~100 MB download)
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
cd ~/phone-llm
rm -rf dataset && adb pull /sdcard/Download/dataset .
echo "$(wc -l < dataset/metadata.csv) sentences"

brew list whisper-cpp >/dev/null 2>&1 || brew install whisper-cpp
source ~/hf-venv/bin/activate
pip install -q sherpa-onnx soundfile jiwer

cd stt
Z=sherpa-onnx-zipformer-vi-int8-2025-04-20
if [ ! -d "$Z" ]; then
  curl -L -o "$Z.tar.bz2" "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/$Z.tar.bz2"
  tar xjf "$Z.tar.bz2" && rm "$Z.tar.bz2"
fi
ls "$Z"
python "$HERE/eval_stt.py"
