#!/usr/bin/env bash
# Download PhoWhisper (Vietnamese Whisper by VinAI, ggml format for whisper.cpp)
# and push it to the Galaxy A15.
#   base: 74M params, more accurate (main)
# Run on Mac:  bash mac_get_phowhisper.sh   (~200 MB download)
set -e
source ~/hf-venv/bin/activate
mkdir -p ~/phone-llm/stt && cd ~/phone-llm/stt

hf download dongxiat/ggml-PhoWhisper-base --include "*.bin" --local-dir base

cp "$(ls base/*.bin | head -1)" phowhisper-base.bin
ls -lh phowhisper-*.bin

adb shell mkdir -p /sdcard/Download/stt
adb push phowhisper-base.bin /sdcard/Download/stt/
echo "Done."
