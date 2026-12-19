"""Compare Vietnamese speech recognisers on your own recorded sentences.

  PhoWhisper-base (whisper.cpp, same as on the phone)
  Zipformer-vi (sherpa-onnx, int8)

Prints the WER (word error rate) of each model and a few example mistakes.
"""
import os
import re
import subprocess
import sys
import time

import jiwer
import sherpa_onnx
import soundfile as sf

ROOT = os.path.expanduser(os.environ.get("WORK_DIR", "~/phone-llm"))
DATA = f"{ROOT}/dataset"
ZDIR = f"{ROOT}/stt/sherpa-onnx-zipformer-vi-int8-2025-04-20"
BIG = f"{ROOT}/stt/zipformer-gigaspeech2-vi"   # zzasdf's large model (has a training checkpoint for fine-tuning)
SKIP_PHO = "--no-pho" in sys.argv
PHO = f"{ROOT}/stt/phowhisper-base.bin"
HINT = "Nhắn mẹ trên Zalo là tối con về muộn. Mở YouTube. Bật đèn pin. Hẹn giờ năm phút. Báo thức sáu giờ sáng."


def norm(t):
    t = re.sub(r"[^\w\s]", " ", t.lower())
    return " ".join(t.split())


rows = [l.rstrip("\n").split("|", 1) for l in open(f"{DATA}/metadata.csv", encoding="utf-8") if "|" in l]
print(f"{len(rows)} sentences")


def find(d, name):
    hits = []
    for root, _, files in os.walk(d):
        hits += [os.path.join(root, f) for f in files if f.startswith(name) and f.endswith(".onnx")]
    hits.sort(key=lambda f: "int8" not in f)
    return hits[0]


def make_zip(d):
    tokens = next(os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs if f == "tokens.txt")
    rec = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=find(d, "encoder"), decoder=find(d, "decoder"), joiner=find(d, "joiner"),
        tokens=tokens, num_threads=4, decoding_method="modified_beam_search")

    def run(path):
        audio, sr = sf.read(path, dtype="float32")
        s = rec.create_stream()
        s.accept_waveform(sr, audio)
        rec.decode_stream(s)
        return s.result.text
    return run


zipformer = make_zip(ZDIR)


def phowhisper(path):
    # Write the result to a .txt file: whisper-cli stdout can split Vietnamese UTF-8 characters.
    out = "/tmp/pho_out"
    subprocess.run(["whisper-cli", "-m", PHO, "-f", path, "-l", "vi", "-t", "8", "-nt", "-np",
                    "-bs", "5", "-bo", "5", "--prompt", HINT, "-otxt", "-of", out],
                   capture_output=True)
    return " ".join(open(out + ".txt", encoding="utf-8", errors="replace").read().split())


results = {}
MODELS = [("Zipformer-vi", zipformer)]
if not SKIP_PHO:
    MODELS.insert(0, ("PhoWhisper-base", phowhisper))
if os.path.isdir(BIG):
    MODELS.append(("Zipformer-big", make_zip(BIG)))
for name, fn in MODELS:
    refs, hyps = [], []
    t0 = time.time()
    for f, text in rows:
        refs.append(norm(text))
        hyps.append(norm(fn(f"{DATA}/clips/{f}")))
    w = jiwer.wer(refs, hyps)
    results[name] = (w, refs, hyps)
    print(f"\n{name}: WER {w:.1%}  ({(time.time() - t0) / len(rows):.2f}s per sentence on this computer)")

print("\nExample mistakes:")
names = list(results)
refs = results[names[0]][1]
shown = 0
for i, r in enumerate(refs):
    outs = [results[n][2][i] for n in names]
    if any(o != r for o in outs):
        print(f"  reference : {r}")
        for n, o in zip(names, outs):
            print(f"  {n[:12]:12}: {o}")
        print()
        shown += 1
        if shown >= 8:
            break
