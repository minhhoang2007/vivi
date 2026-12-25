# Vivi

Vivi is a Vietnamese voice assistant for Android that works offline. Speech recognition, the language model and the voice all run on the phone. Only web lookups go online.

## Install

You need a 64-bit phone running Android 7.0 or newer, with about 2 GB of free space and with [Termux](https://f-droid.org/packages/com.termux/) and [Termux:API](https://f-droid.org/packages/com.termux.api/) from F-Droid, and a computer with the Android SDK and `adb`.

1. On the phone, turn on USB debugging, then run `termux-setup-storage` in Termux.
2. On the computer:

   ```bash
   bash android/build.sh
   bash scripts/install.sh
   ```

3. In Termux:

   ```bash
   bash ~/storage/downloads/vivi/setup_termux.sh
   ```

4. Open Vivi and allow the microphone and "Run commands in Termux environment".

The setup turns on `allow-external-apps` in Termux. Any app you give "Run commands in Termux environment" can then run commands there, so only give it to apps you trust.

## License

MIT, see [LICENSE](LICENSE). Downloaded models keep their own licenses.
