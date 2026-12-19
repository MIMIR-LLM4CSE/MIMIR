#!/bin/bash
# Run a command while the GPUs it was given are read a few times a second: how busy each is
# and how much memory it holds. Exits as the command does.
#
# Usage: sampled.sh <prefix> <nvidia|amd> <nvidia-smi or rocm-smi> <command...>
# Leaves <prefix>.devices.csv and, for NVIDIA, <prefix>.apps.csv (memory per process): each
# reading under a "== <n>" line, the first before the command starts, the last after it ends.
prefix=$1 vendor=$2 smi=$3
shift 3
rm -f "$prefix.devices.csv" "$prefix.apps.csv"
only=()
if [ "$vendor" = nvidia ] && [ -n "${CUDA_VISIBLE_DEVICES:-}" ] \
        && "$smi" -i "$CUDA_VISIBLE_DEVICES" -L >/dev/null 2>&1; then
    only=(-i "$CUDA_VISIBLE_DEVICES")
fi

reading() {
    echo "== $1" >> "$prefix.devices.csv"
    if [ "$vendor" = nvidia ]; then
        "$smi" "${only[@]}" --query-gpu=index,utilization.gpu,memory.used --format=csv,nounits \
            >> "$prefix.devices.csv" 2>/dev/null
        echo "== $1" >> "$prefix.apps.csv"
        "$smi" "${only[@]}" --query-compute-apps=pid,used_memory --format=csv,nounits \
            >> "$prefix.apps.csv" 2>/dev/null
    else
        "$smi" --showuse --showmeminfo vram --csv >> "$prefix.devices.csv" 2>/dev/null
    fi
}

reading 0
(
    n=1
    while :; do
        reading "$n"
        n=$((n + 1))
        sleep 0.2
    done
) &
sampler=$!
"$@"
rc=$?
kill "$sampler" 2>/dev/null
wait "$sampler" 2>/dev/null
reading end
exit "$rc"
