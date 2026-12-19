#!/data/data/com.termux/files/usr/bin/bash
# Detect this phone's CPU so the build and the server fit it, instead of assuming a Galaxy A15.
# Source it:  . cpu_profile.sh
# Sets:
#   N_CORES      total cores
#   BIG_CORES    the fast cores, e.g. "6,7" on the A15
#   BIG_RANGE    the same cores as "first-last", for llama.cpp's --cpu-range
#   N_BIG        how many fast cores
#   ARM_ARCH     llama.cpp arch: armv8.2-a+dotprod+fp16 on the A15, plain armv8-a on older chips
#
# Fast cores are found from the "CPU part" ids in /proc/cpuinfo: little cores (Cortex-A53, A55,
# A510, A520) are skipped. Clock speed alone is not enough: the A15's A55 cores run at 2.0 GHz
# and its A76 cores at 2.2 GHz.

N_CORES=$(nproc 2>/dev/null || echo 4)
LITTLE=" 0xd03 0xd05 0xd46 0xd80 0xd04 "   # A53 A55 A510 A520 A35

BIG_CORES=""; N_BIG=0; cpu=""
while IFS= read -r line; do
  case "$line" in
    processor*) cpu=${line##*: } ;;
    "CPU part"*)
      part=${line##*: }
      case "$LITTLE" in *" $part "*) ;; *)
        BIG_CORES="${BIG_CORES:+$BIG_CORES,}$cpu"; N_BIG=$((N_BIG + 1)) ;;
      esac ;;
  esac
done < /proc/cpuinfo 2>/dev/null

if [ "$N_BIG" -eq 0 ] || [ "$N_BIG" -gt 4 ]; then
  # Only little cores (or no part info): use up to four of the last cores.
  n=$(( N_CORES < 4 ? N_CORES : 4 ))
  BIG_CORES=$(seq -s, $((N_CORES - n)) $((N_CORES - 1))); N_BIG=$n
fi
BIG_RANGE="${BIG_CORES%%,*}-${BIG_CORES##*,}"

feat=$(grep -m1 -i '^Features' /proc/cpuinfo 2>/dev/null)
ARM_ARCH="armv8-a"
case "$feat" in *asimddp*) ARM_ARCH="armv8.2-a+dotprod" ;; esac
case "$feat" in *fphp*) [ "$ARM_ARCH" != "armv8-a" ] && ARM_ARCH="$ARM_ARCH+fp16" ;; esac
case "$feat" in *i8mm*) [ "$ARM_ARCH" != "armv8-a" ] && ARM_ARCH="$ARM_ARCH+i8mm" ;; esac

export N_CORES BIG_CORES BIG_RANGE N_BIG ARM_ARCH
