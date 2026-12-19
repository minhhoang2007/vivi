#!/bin/bash
set -e
cd "$(dirname "$0")"
SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}"
AJ="${ANDROID_JAR:-$(ls "$SDK"/platforms/android-*/android.jar | tail -1)}"
BT="${ANDROID_BUILD_TOOLS:-$(ls -d "$SDK"/build-tools/* | tail -1)}"

rm -rf gen obj bin
mkdir -p gen obj bin

"$BT/aapt" package -f -m -J gen -M AndroidManifest.xml -S res -I "$AJ"
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$AJ" -classpath "$AJ" -d obj gen/io/github/minhhoang2007/vivi/R.java src/io/github/minhhoang2007/vivi/*.java
"$BT/d8" --lib "$AJ" --min-api 24 --output bin obj/io/github/minhhoang2007/vivi/*.class
"$BT/aapt" package -f -M AndroidManifest.xml -S res -I "$AJ" -F bin/unsigned.apk
(cd bin && "$BT/aapt" add unsigned.apk classes.dex >/dev/null)
"$BT/zipalign" -f 4 bin/unsigned.apk bin/aligned.apk
# Signing key stays on your computer (key.jks is git-ignored). Set KEYSTORE_PASS to use your own password.
export PASS="${KEYSTORE_PASS:-change-me-vivi}"
[ -f key.jks ] || keytool -genkeypair -keystore key.jks -alias vivi -keyalg RSA -keysize 2048 -validity 20000 -storepass "$PASS" -keypass "$PASS" -dname "CN=Vivi" >/dev/null 2>&1
"$BT/apksigner" sign --ks key.jks --ks-pass env:PASS --key-pass env:PASS --out bin/Vivi.apk bin/aligned.apk
"$BT/apksigner" verify -v bin/Vivi.apk | head -6
