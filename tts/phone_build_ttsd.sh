#!/data/data/com.termux/files/usr/bin/bash
set -e
termux-wake-lock 2>/dev/null || true

SRC_DL="/sdcard/Download"
[ -d "$HOME/storage/downloads" ] && SRC_DL="$HOME/storage/downloads"

TTS_DIR="$HOME/models/vieneu-voice"
mkdir -p "$TTS_DIR"
cp -rf "$SRC_DL/vieneu-phone/"* "$TTS_DIR/"
[ -f "$HOME/tts_daemon.c" ] || cp -f "$SRC_DL/vivi/tts_daemon.c" "$HOME/tts_daemon.c"

ORT_SO=$(find "$HOME/sherpa-onnx/build" -name "libonnxruntime.so" | head -1)
if [ -z "$ORT_SO" ]; then
  echo "Missing libonnxruntime.so in ~/sherpa-onnx/build"
  exit 1
fi
ORT_DIR=$(dirname "$ORT_SO")

# -mcpu=native: compiled on the phone itself, so it uses exactly this CPU's features.
clang -O3 -mcpu=native -I "$TTS_DIR" "$HOME/tts_daemon.c" \
  -L "$ORT_DIR" -lonnxruntime -Wl,-rpath,"$ORT_DIR" -lm \
  -o "$HOME/sherpa-onnx/build/bin/tts-daemon"

if [ ! -f "$TTS_DIR/libsea_g2p_rs.so" ]; then
  if ! command -v cargo >/dev/null 2>&1 || ! cargo --version >/dev/null 2>&1; then
    yes | pkg install -y openssl rust
  fi
  B="$HOME/.cache/sea-g2p-build"
  [ -d "$B/.git" ] || git clone --depth 1 https://github.com/pnnbao97/sea-g2p "$B"
  cd "$B"
  CARGO_BUILD_JOBS=2 CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8 \
    cargo build --release --no-default-features --features capi
  cp -f target/release/libsea_g2p_rs.so "$TTS_DIR/libsea_g2p_rs.so"
  cp -f target/release/libsea_g2p_rs.so "$SRC_DL/libsea_g2p_rs.so"
  cd "$HOME"
fi

if [ -f "$SRC_DL/vivi/vivi.py" ]; then
  [ -f "$HOME/vivi.py" ] && cp -f "$HOME/vivi.py" "$HOME/vivi.py.bak"
  cp -f "$SRC_DL/vivi/vivi.py" "$HOME/vivi.py"
fi

ls -lh "$HOME/sherpa-onnx/build/bin/tts-daemon" "$TTS_DIR/libsea_g2p_rs.so"
echo "TTS_SETUP_OK"
