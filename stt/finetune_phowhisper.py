"""Fine-tune PhoWhisper-base on your own voice (recorded on the Galaxy A15), on a Mac.

Data: ~/phone-llm/dataset/metadata.csv  (lines "000.wav|Nhắn mẹ trên Zalo là ...")
      ~/phone-llm/dataset/clips/*.wav   (16 kHz mono, made by vivi.py --collect)
Out:  ~/phone-llm/phowhisper-base-me/   (Hugging Face format, converted to ggml after)

Prints word error rate (WER) on held-out clips before and after training.
"""
import os
import random

import evaluate
import soundfile as sf
import torch
from transformers import (Seq2SeqTrainer, Seq2SeqTrainingArguments,
                          WhisperForConditionalGeneration, WhisperProcessor)

BASE = "vinai/PhoWhisper-base"
DATA = os.path.expanduser("~/phone-llm/dataset")
OUT = os.path.expanduser("~/phone-llm/phowhisper-base-me")
PROMPT = "Nhắn mẹ trên Zalo là tối con về muộn. Mở YouTube. Bật đèn pin. Hẹn giờ năm phút. Báo thức sáu giờ sáng."

rows = [l.rstrip("\n").split("|", 1) for l in open(f"{DATA}/metadata.csv", encoding="utf-8") if "|" in l]
random.Random(0).shuffle(rows)
n_test = max(8, len(rows) // 7)
test, train = rows[:n_test], rows[n_test:]
print(f"{len(train)} train clips, {len(test)} test clips")

processor = WhisperProcessor.from_pretrained(BASE, language="vi", task="transcribe")
model = WhisperForConditionalGeneration.from_pretrained(BASE)
model.generation_config.language = "vi"
model.generation_config.task = "transcribe"
model.generation_config.forced_decoder_ids = None
device = "mps" if torch.backends.mps.is_available() else "cpu"


def features(fname):
    audio, sr = sf.read(f"{DATA}/clips/{fname}", dtype="float32")
    assert sr == 16000, f"{fname} is {sr} Hz"
    return processor.feature_extractor(audio, sampling_rate=16000).input_features[0]


class Clips(torch.utils.data.Dataset):
    def __init__(self, rows):
        self.items = [(features(f), processor.tokenizer(t).input_ids) for f, t in rows]

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        f, l = self.items[i]
        return {"input_features": f, "labels": l}


def collate(batch):
    feats = processor.feature_extractor.pad(
        [{"input_features": b["input_features"]} for b in batch], return_tensors="pt")
    labels = processor.tokenizer.pad([{"input_ids": b["labels"]} for b in batch], return_tensors="pt")
    ids = labels["input_ids"].masked_fill(labels["attention_mask"].ne(1), -100)
    if (ids[:, 0] == model.config.decoder_start_token_id).all():
        ids = ids[:, 1:]
    feats["labels"] = ids
    return feats


wer = evaluate.load("wer")


def norm(t):
    return " ".join(t.lower().replace(".", " ").replace(",", " ").split())


def test_wer(m):
    m.eval().to(device)
    preds, refs = [], []
    for f, t in test:
        x = torch.tensor(features(f))[None].to(device)
        with torch.no_grad():
            ids = m.generate(x, max_new_tokens=64, num_beams=5)
        preds.append(norm(processor.batch_decode(ids, skip_special_tokens=True)[0]))
        refs.append(norm(t))
    for p, r in list(zip(preds, refs))[:5]:
        print(f"   ref: {r}\n   got: {p}")
    return wer.compute(predictions=preds, references=refs)


print(f"\nWER before: {test_wer(model):.1%}")

args = Seq2SeqTrainingArguments(
    output_dir=f"{OUT}-ckpt", per_device_train_batch_size=8, learning_rate=1e-5,
    warmup_steps=10, num_train_epochs=8, logging_steps=5, save_strategy="no",
    eval_strategy="no", report_to="none", fp16=False, remove_unused_columns=False,
)
trainer = Seq2SeqTrainer(model=model, args=args, train_dataset=Clips(train), data_collator=collate)
trainer.train()

print(f"\nWER after:  {test_wer(model):.1%}")
model.save_pretrained(OUT)
processor.save_pretrained(OUT)
print(f"Saved to {OUT}")
