#!/data/data/com.termux/files/usr/bin/bash
# Build "stt-daemon": keeps Zipformer loaded in RAM, so each request only decodes (no model reload).
# Run in Termux:  bash ~/storage/downloads/phone_build_sttd.sh
set -e
cd ~/sherpa-onnx
cmake --build build -j "$(nproc)" --target sherpa-onnx-c-api
LIB=$(dirname "$(find build -name 'libsherpa-onnx-c-api.so' | head -1)")
ORT=$(dirname "$(find build -name 'libonnxruntime.so' | head -1)")
[ -f ~/stt_daemon.c ] || cp ~/storage/downloads/vivi/stt_daemon.c ~/stt_daemon.c
clang -O2 -I ~/sherpa-onnx ~/stt_daemon.c -L "$LIB" -lsherpa-onnx-c-api \
  -Wl,-rpath,"$PWD/$LIB" -Wl,-rpath,"$PWD/$ORT" -o build/bin/stt-daemon
ls -lh build/bin/stt-daemon
echo "Done. Restart: pkill -f 'vivi.py --serve'; python ~/vivi.py --serve"
