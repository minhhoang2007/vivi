#!/data/data/com.termux/files/usr/bin/bash
# Build sherpa-onnx (runs the Zipformer-vi speech model) inside Termux.
# Termux reports itself as Android to CMake, so sherpa-onnx downloads the Android build
# of onnxruntime, which runs fine here.
# Run in Termux:  bash ~/storage/downloads/phone_build_sherpa.sh
set -e
cd ~
[ -d sherpa-onnx ] || git clone --depth 1 https://github.com/k2-fsa/sherpa-onnx
cd sherpa-onnx
cmake -B build -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=ON \
  -DSHERPA_ONNX_ENABLE_PYTHON=OFF -DSHERPA_ONNX_ENABLE_TESTS=OFF \
  -DSHERPA_ONNX_ENABLE_CHECK=OFF -DSHERPA_ONNX_ENABLE_PORTAUDIO=OFF \
  -DSHERPA_ONNX_ENABLE_WEBSOCKET=OFF -DSHERPA_ONNX_ENABLE_TTS=OFF \
  -DSHERPA_ONNX_ENABLE_SPEAKER_DIARIZATION=OFF -DSHERPA_ONNX_ENABLE_BINARY=ON
cmake --build build -j "$(nproc)" --target sherpa-onnx-offline

mkdir -p ~/models
# Optional: your own fine-tuned model (stt/zipformer_finetune_colab.ipynb), copied to Download first.
[ -d ~/models/zipformer-vi-finetuned ] || cp -r /sdcard/Download/zipformer-vi-finetuned ~/models/ 2>/dev/null || true
ls -lh build/bin/sherpa-onnx-offline
ls ~/models
echo "Done. Test: python ~/vivi.py --stt-test"
