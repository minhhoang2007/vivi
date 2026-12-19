#!/bin/bash
# Copy Vivi to a phone connected over USB (adb) and install the Android app.
# Afterwards, in Termux:  bash ~/storage/downloads/vivi/setup_termux.sh
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PKG=io.github.minhhoang2007.vivi
adb wait-for-device

adb shell mkdir -p /sdcard/Download/vivi
adb push "$ROOT/assistant/vivi.py" "$ROOT/llm/start_server.sh" "$ROOT/llm/cpu_profile.sh" \
  "$ROOT/llm/phone_build.sh" "$ROOT/stt/phone_build_sherpa.sh" "$ROOT/stt/phone_build_sttd.sh" \
  "$ROOT/stt/stt_daemon.c" "$ROOT/tts/tts_daemon.c" "$ROOT/tts/phone_build_ttsd.sh" \
  "$ROOT/scripts/setup_termux.sh" /sdcard/Download/vivi/
[ -d "$ROOT/vieneu-phone" ] && adb push "$ROOT/vieneu-phone" /sdcard/Download/

APK="$ROOT/android/bin/Vivi.apk"
if [ -f "$APK" ]; then
  adb install -r "$APK" || (adb uninstall "$PKG" && adb install "$APK")
  adb shell pm grant "$PKG" android.permission.RECORD_AUDIO || true
  adb shell pm grant "$PKG" com.termux.permission.RUN_COMMAND 2>/dev/null || true
else
  echo "No APK yet: build it first with  bash android/build.sh"
fi
echo "Now open Termux and run:  bash ~/storage/downloads/vivi/setup_termux.sh"
