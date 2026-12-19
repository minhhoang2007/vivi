import glob
import hashlib
import json
import os
import shutil
import struct
import numpy as np
import onnx
from onnx import TensorProto
from onnxruntime.quantization import QuantType, quantize_dynamic

MODEL_DIR = os.environ.get("MODEL_DIR", "./models/voice/merged")   # fine-tuned VieNeu model (merged LoRA)
SRC_ONNX = os.path.join(MODEL_DIR, "onnx_update")
CODEC_DIR = glob.glob(os.path.expanduser("~/.cache/huggingface/hub/models--OpenMOSS-Team--MOSS-Audio-Tokenizer-Nano-ONNX/snapshots/*"))[0]
SEA_BIN = "./sea_g2p.bin"
OUT_DIR = os.environ.get("OUT_DIR", "./vieneu-phone")
VOICE = os.environ.get("VOICE", "Bạn tôi")   # preset name in voices_v3_turbo.json

os.makedirs(OUT_DIR, exist_ok=True)
tmp_pre = "/tmp/_q_prefill.onnx"
tmp_dec = "/tmp/_q_decode.onnx"

quantize_dynamic(os.path.join(SRC_ONNX, "vieneu_prefill.onnx"), tmp_pre, weight_type=QuantType.QUInt8)
quantize_dynamic(os.path.join(SRC_ONNX, "vieneu_decode_step.onnx"), tmp_dec, weight_type=QuantType.QUInt8)

shared_name = "vieneu_backbone_int8.data"
shared_path = os.path.join(OUT_DIR, shared_name)
seen = {}

with open(shared_path, "wb") as df:
    for src_p, dst_name in [(tmp_pre, "vieneu_prefill.onnx"), (tmp_dec, "vieneu_decode_step.onnx")]:
        m = onnx.load(src_p)
        for init in m.graph.initializer:
            raw = init.raw_data
            if not raw or len(raw) < 1024:
                continue
            h = hashlib.sha1(raw).digest()
            if h not in seen:
                pos = df.tell()
                pad = (64 - (pos % 64)) % 64
                if pad:
                    df.write(b"\x00" * pad)
                    pos += pad
                df.write(raw)
                seen[h] = (pos, len(raw))
            off, ln = seen[h]
            init.ClearField("raw_data")
            init.data_location = TensorProto.EXTERNAL
            del init.external_data[:]
            for k, v in [("location", shared_name), ("offset", str(off)), ("length", str(ln))]:
                e = init.external_data.add()
                e.key = k
                e.value = v
        onnx.save_model(m, os.path.join(OUT_DIR, dst_name))

os.remove(tmp_pre)
os.remove(tmp_dec)

for fn in ["vieneu_acoustic_cached.onnx", "config.json", "tokenizer.json"]:
    shutil.copy(os.path.realpath(os.path.join(SRC_ONNX, fn)), os.path.join(OUT_DIR, fn))

for fn in ["moss_audio_tokenizer_decode_step.onnx", "moss_audio_tokenizer_decode_shared.data", "codec_browser_onnx_meta.json"]:
    shutil.copy(os.path.realpath(os.path.join(CODEC_DIR, fn)), os.path.join(OUT_DIR, fn))

shutil.copy(os.path.realpath(SEA_BIN), os.path.join(OUT_DIR, "sea_g2p.bin"))

voices = json.load(open(os.path.join(MODEL_DIR, "voices_v3_turbo.json"), encoding="utf-8"))
spk = np.asarray(voices["presets"][VOICE]["speaker_emb"], dtype=np.float32).reshape(-1)
z = np.load(os.path.join(SRC_ONNX, "vieneu_v3_heads.npz"))
text_emb = z["text_emb"].astype(np.float32)
audio_emb = z["audio_emb"].astype(np.float32)
xvec_w = z["xvec_w"].astype(np.float32)
xvec_b = z["xvec_b"].astype(np.float32)
xvec_ln_w = z["xvec_ln_w"].astype(np.float32)
xvec_ln_b = z["xvec_ln_b"].astype(np.float32)
xvec_ln_eps = float(z["xvec_ln_eps"])

v = spk @ xvec_w.T + xvec_b
v = (v - v.mean()) / np.sqrt(v.var() + xvec_ln_eps)
anchor = (v * xvec_ln_w + xvec_ln_b).astype(np.float32)

with open(os.path.join(OUT_DIR, "heads.bin"), "wb") as hf:
    hf.write(struct.pack("<4I", 0x564E5433, text_emb.shape[0], audio_emb.shape[0], audio_emb.shape[1]))
    hf.write(anchor.astype(np.float32).tobytes())
    hf.write(text_emb.astype(np.float16).tobytes())
    hf.write(audio_emb.astype(np.float16).tobytes())

tot = 0
for fn in sorted(os.listdir(OUT_DIR)):
    p = os.path.join(OUT_DIR, fn)
    if os.path.isfile(p):
        sz = os.path.getsize(p)
        tot += sz
        print(f"{fn:45s} {sz/1e6:6.2f} MB")
print(f"TOTAL: {tot/1e6:.2f} MB")
