#!/data/data/com.termux/files/usr/bin/bash
# Build whisper.cpp in Termux with the same CPU tuning as llama.cpp (Helio G99:
# ARMv8.2-A + dotprod + fp16), install ffmpeg for audio conversion, copy PhoWhisper.
# Run in Termux:  bash ~/storage/downloads/phone_build_whisper.sh
set -e
pkg install -y ffmpeg

cd ~
[ -d whisper.cpp ] || git clone --depth 1 https://github.com/ggml-org/whisper.cpp
cd whisper.cpp
cmake -B build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=OFF \
  -DGGML_NATIVE=OFF \
  -DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod+fp16 \
  -DGGML_OPENMP=ON \
  -DWHISPER_SDL2=OFF
cmake --build build -j 8 --target whisper-cli

mkdir -p ~/models
cp /sdcard/Download/stt/phowhisper-*.bin ~/models/
ls -lh build/bin/whisper-cli ~/models/phowhisper-*.bin
echo "Done. Test with: python ~/vivi.py --stt-test"
