#!/usr/bin/env bash
# Pull your voice clips from the phone, fine-tune PhoWhisper-base on the Mac (Apple GPU),
# convert to ggml for whisper.cpp, push to the phone.
# Run on Mac (Samsung on cable):  bash mac_finetune.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
cd ~/phone-llm

# 1. data from phone (vivi.py --collect saves into the phone's Download folder)
rm -rf dataset
adb pull /sdcard/Download/dataset .
echo "$(wc -l < dataset/metadata.csv) clips"

# 2. train (~1 GB of Python packages the first time)
source ~/hf-venv/bin/activate
pip install -q torch transformers datasets soundfile evaluate jiwer accelerate
python "$HERE/finetune_phowhisper.py"

# 3. convert to ggml
[ -d whisper.cpp ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp
[ -d openai-whisper ] || git clone --depth 1 https://github.com/openai/whisper openai-whisper
python whisper.cpp/models/convert-h5-to-ggml.py phowhisper-base-me openai-whisper .
mv ggml-model.bin phowhisper-base-me.bin
ls -lh phowhisper-base-me.bin

# 4. to phone
adb push phowhisper-base-me.bin /sdcard/Download/stt/
echo "Done. In Termux: quantize it, then compare with --stt-test."
