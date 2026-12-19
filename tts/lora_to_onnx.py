"""Write the backbone weights of a fine-tuned (merged) model into VieNeu v3 Turbo's original ONNX set.
The LoRA fine-tune only changes semantic_backbone, so only vieneu_backbone_shared.data is replaced.
Usage: python lora_to_onnx.py <merged dir>   -> creates <merged>/onnx_update/
"""
import glob, os, shutil, sys
import numpy as np, onnx, torch
from safetensors import safe_open

merged = sys.argv[1]
snap = glob.glob(os.path.expanduser('~/.cache/huggingface/hub/models--pnnbao-ump--VieNeu-TTS-v3-Turbo/snapshots/*'))[0]
src = f'{snap}/onnx_update'
dst = f'{merged}/onnx_update'
os.makedirs(dst, exist_ok=True)
for fn in os.listdir(src):
    if fn != 'vieneu_backbone_shared.data':
        shutil.copy(os.path.realpath(f'{src}/{fn}'), f'{dst}/{fn}')

base = safe_open(f'{snap}/update/model.safetensors', 'pt')
ft = safe_open(f'{merged}/update/model.safetensors', 'pt')
bb = [k for k in base.keys() if k.startswith('semantic_backbone.')]

data = bytearray(open(os.path.realpath(f'{src}/vieneu_backbone_shared.data'), 'rb').read())
inits = {}
for g in ['vieneu_prefill.onnx', 'vieneu_decode_step.onnx']:
    for i in onnx.load(f'{src}/{g}', load_external_data=False).graph.initializer:
        if i.data_location == onnx.TensorProto.EXTERNAL:
            ed = {e.key: e.value for e in i.external_data}
            inits[(int(ed.get('offset', 0)), int(ed['length']))] = i
NP = {onnx.TensorProto.FLOAT: np.float32, onnx.TensorProto.FLOAT16: np.float16}

# index the base weights by shape, to match initializers whose names were stripped
by_shape = {}
for k in bb:
    t = base.get_tensor(k).float().numpy()
    by_shape.setdefault(t.shape, []).append((k, t))
    if t.ndim == 2:
        by_shape.setdefault(t.T.shape, []).append((k + '#T', t.T))

done, used = 0, set()
for (off, ln), i in sorted(inits.items()):
    dt = NP[i.data_type]
    arr = np.frombuffer(bytes(data[off:off + ln]), dtype=dt).reshape(tuple(i.dims)).astype(np.float32)
    if i.name.startswith('c.'):
        cands = [('semantic_backbone.' + i.name[2:], None)]
    else:
        cands = by_shape.get(arr.shape, [])
    best = None
    for k, t in cands:
        t = base.get_tensor(k).float().numpy() if t is None else t
        if t.shape != arr.shape:
            continue
        err = float(np.abs(t - arr).max() / (np.abs(arr).max() + 1e-9))
        if best is None or err < best[0]:
            best = (err, k)
    if best is None or best[0] > 0.02:
        sys.exit(f'could not match {i.name} {arr.shape} (error {best})')
    k = best[1]; tr = k.endswith('#T'); k = k.replace('#T', '')
    if k in used and not i.name.startswith('c.'):
        sys.exit(f'{k} matched twice')
    used.add(k)
    new = ft.get_tensor(k).float().numpy()
    new = (new.T if tr else new).astype(dt)
    assert new.nbytes == ln
    data[off:off + ln] = new.tobytes()
    done += 1
open(f'{dst}/vieneu_backbone_shared.data', 'wb').write(data)
print(f'replaced {done} tensors; matched {len(used)}/{len(bb)} backbone weights -> {dst}')
