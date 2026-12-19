#!/data/data/com.termux/files/usr/bin/bash
# Start the local model server.
#   answering (tg): one thread per fast core, pinned to those cores
#   reading   (pp): all cores
# On the Galaxy A15 this is 2 threads on the Cortex-A76 cores 6-7 (~18 t/s) and 8 threads for
# prompts (~100 t/s); see benchmarks/bench_a15.md. Other phones get their own core layout.
# Thinking mode off, so it answers directly.
MODEL=${MODEL:-$HOME/models/qwen35-0.8b-Q4_K_M.gguf}
PORT=8080

if curl -s "http://127.0.0.1:$PORT/health" | grep -q ok; then
  echo "Server already running."
  exit 0
fi

termux-wake-lock 2>/dev/null || true
. "$(dirname "$(readlink -f "$0")")/cpu_profile.sh" 2>/dev/null || { N_BIG=2; BIG_RANGE=6-7; N_CORES=8; }
mkdir -p "$HOME/.cache/llm-slots"

nohup "$HOME/llama.cpp/build/bin/llama-server" \
  -m "$MODEL" \
  --host 127.0.0.1 --port $PORT \
  -t "$N_BIG" -Cr "$BIG_RANGE" --cpu-strict 1 -tb "$N_CORES" \
  -c 4096 -np 1 \
  --jinja --reasoning-budget 0 \
  --slot-save-path "$HOME/.cache/llm-slots" \
  > "$HOME/llama-server.log" 2>&1 &

echo -n "Loading model"
for i in $(seq 1 60); do
  if curl -s "http://127.0.0.1:$PORT/health" | grep -q ok; then
    echo " ready."
    exit 0
  fi
  echo -n "."
  sleep 1
done
echo
echo "Server did not start. Last log lines:"
tail -20 "$HOME/llama-server.log"
exit 1
