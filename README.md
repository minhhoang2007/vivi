# Vivi

An offline Vietnamese voice assistant for Android. Speech recognition, command understanding, a small language model and text-to-speech all run locally on your phone.

It was developed on a Samsung Galaxy A15, and the build scripts adapt to each phone's CPU, so it should also run on other 64-bit Android phones.

## Requirements

- Android 7.0 or newer on a 64-bit (arm64) phone, ideally with 4 GB RAM or more
- About 2 GB of free storage, and Wi-Fi for the first setup
- [Termux](https://f-droid.org/packages/com.termux/) and [Termux:API](https://f-droid.org/packages/com.termux.api/), both from F-Droid
- A computer with the [Android SDK command-line tools](https://developer.android.com/tools) and `adb`

## Setup

### 1. Prepare the phone

1. Install Termux and Termux:API from F-Droid.
2. Turn on USB debugging in Developer options.
3. Open Termux once, run `termux-setup-storage` and allow access to files.

### 2. Build and install from the computer

Connect the phone over USB and accept the debugging prompt, then in this repository:

```bash
bash android/build.sh
bash scripts/install.sh
```

`android/build.sh` creates a local signing key on the first run. Set `KEYSTORE_PASS` beforehand to choose its password.

### 3. Set up Termux

In Termux:

```bash
bash ~/storage/downloads/vivi/setup_termux.sh
```

This installs the packages, builds everything for your phone and downloads the models. The first run takes a while, so keep the phone charging. If it stops halfway, run it again and it continues where it left off.

### 4. Start

1. Open the Vivi app and allow the microphone and "Run commands in Termux environment".
2. The first start takes a few seconds while the models load.
3. Optional: set Termux's battery usage to Unrestricted so Android does not stop it in the background.

### 5. Volume key shortcut

Turn on Settings > Accessibility > Installed apps > "Vivi: hold both volume keys". If Android says the setting is restricted, open Settings > Apps > Vivi, tap the menu in the top right, choose Allow restricted settings, and try again.

After that, hold Volume Up and Volume Down together to open Vivi from any screen.

### Troubleshooting

| Problem | What to do |
| --- | --- |
| The app cannot reach Termux | Check that Vivi has "Run commands in Termux environment", and that `~/.termux/termux.properties` contains `allow-external-apps = true`. Run `python ~/vivi.py --serve` in Termux to see errors. |
| It stops after closing Termux | Swipe Termux away instead of typing `exit`, and set its battery usage to Unrestricted. |
| The app says "not paired" | Run `python ~/vivi.py --unpair` in Termux, then open Vivi again. |
| A build fails | Run `pkg upgrade` and try again. |

### Your own voice (optional)

Recognition works out of the box. If it often mishears you, you can record yourself with `python ~/vivi.py --collect` and fine-tune the speech model with `stt/zipformer_finetune_colab.ipynb`, then put the result in `~/models/zipformer-vi-finetuned/`.

## How it works

```
volume keys -> Android overlay app -> local server in Termux
                                        -> speech recognition (sherpa-onnx)
                                        -> rule-based command router, small LLM (llama.cpp) as fallback
                                        -> text-to-speech
```

The Android app records audio and shows the overlay. Everything else runs in a small server inside Termux (`assistant/vivi.py`) that only listens on `127.0.0.1`.

## Repository layout

- `android/`: overlay app and volume key service
- `assistant/`: Termux server and router tests
- `llm/`: CPU detection, llama.cpp build and server scripts
- `stt/`: speech recognition builds and tools
- `tts/`: text-to-speech daemon and tools
- `scripts/`: install and setup scripts
- `benchmarks/`, `prototype/`: measurements and an early version, kept for reference

## Security and privacy

- Audio is processed on the phone. Only web lookups use the internet.
- The app and the local server pair with a random token, so other apps on the phone cannot use the server.
- `allow-external-apps` lets apps you have granted "Run commands in Termux environment" run commands in Termux. Only grant it to apps you trust.
- The accessibility service only reads the two volume keys.

## Tests

```bash
python3 assistant/test_router.py
```

## Limitations

- Vietnamese only.
- Needs Termux alongside the app.
- The volume key shortcut uses an accessibility service, so the app is meant to be installed directly rather than from Google Play.

## License

MIT, see [LICENSE](LICENSE). Downloaded models keep their own licenses.
