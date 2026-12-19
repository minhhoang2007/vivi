#!/data/data/com.termux/files/usr/bin/bash
# Benchmark every model x quant x thread layout on the Galaxy A15, pick the fastest.
#
# What matters for a Siri-like feel:
#   pp512 = how fast it reads a 512-token prompt (system prompt + tools + question)
#   tg64  = how fast it speaks the answer (tokens/second, >8 feels smooth)
#
# Run in Termux after mac_quantize.sh pushed the models:  bash phone_bench.sh
set -e

mkdir -p ~/models
cp -n /sdcard/Download/llm/*.gguf ~/models/ 2>/dev/null || true
cd ~/llama.cpp

# Big cores = the two Cortex-A76 (CPU part 0xd0b).
BIG=$(grep -E "processor|CPU part" /proc/cpuinfo | paste - - | grep 0xd0b \
      | awk '{print $3}' | paste -sd, -)
echo "A76 cores: $BIG"

OUT=~/bench_$(date +%Y%m%d_%H%M).md
for m in ~/models/*.gguf; do
  echo "== $(basename "$m")" | tee -a "$OUT"
  # 2 threads pinned to the A76s, then 4/6/8 threads across all cores.
  taskset -c "$BIG" ./build/bin/llama-bench -m "$m" -t 2 -p 512 -n 64 -o md | tee -a "$OUT"
  ./build/bin/llama-bench -m "$m" -t 4,6,8 -p 512 -n 64 -o md | tee -a "$OUT"
done

cp "$OUT" /sdcard/Download/
echo
echo "Results saved to $OUT (copy in Download folder). Send me this file."
