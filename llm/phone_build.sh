#!/data/data/com.termux/files/usr/bin/bash
# Build llama.cpp inside Termux for this phone's CPU.
# The CPU features are read from /proc/cpuinfo by cpu_profile.sh. On the Galaxy A15 (Helio G99:
# 2x Cortex-A76 + 6x Cortex-A55) that gives armv8.2-a+dotprod+fp16; older chips get plain armv8-a.
#
# Run in Termux:  bash phone_build.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"

yes | pkg upgrade -y
pkg install -y git cmake clang make ninja util-linux python termux-api

cd ~
if [ ! -d llama.cpp ]; then
  git clone --depth 1 https://github.com/ggml-org/llama.cpp
fi
cd llama.cpp

. "$HERE/cpu_profile.sh"
echo "CPU: $N_CORES cores, fast cores $BIG_CORES, arch $ARM_ARCH"

# GGML_NATIVE=OFF + explicit arch: exactly the features this chip has.
#   dotprod -> fast int8 dot products (used by Q4_0/Q8_0 kernels)
#   fp16    -> half precision math
# KleidiAI = Arm's optimized micro-kernels, they accelerate Q4_0 models.
cmake -B build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DBUILD_SHARED_LIBS=OFF \
  -DGGML_NATIVE=OFF \
  -DGGML_CPU_ARM_ARCH="$ARM_ARCH" \
  -DGGML_CPU_KLEIDIAI=ON \
  -DGGML_OPENMP=ON \
  -DLLAMA_CURL=OFF

cmake --build build -j "$N_CORES" --target llama-cli llama-server llama-bench

echo
echo "Built:"
ls -la build/bin/llama-cli build/bin/llama-server build/bin/llama-bench
echo
echo "Big cores (Cortex-A76 = CPU part 0xd0b):"
grep -E "processor|CPU part" /proc/cpuinfo | paste - - | grep 0xd0b
