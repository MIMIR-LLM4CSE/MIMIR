#!/bin/bash
# Where a profiler is and whether it works on this machine: its path on stdout, or why it
# cannot be used on stderr with exit 1. Looked for on PATH, then where its suite installs
# it, then in the site's modules of that suite; then tried on a command that does nothing.
#
# Usage: tool.sh <nsys|ncu|rocprofv3|rocprof|nvidia-smi|rocm-smi|perf|py-spy|valgrind>
name=${1:?tool.sh <tool>}

bounded() {
    local limit=$1
    shift
    if command -v timeout >/dev/null 2>&1; then timeout "$limit" "$@"; else "$@"; fi
}

if [ "$name" = --module ]; then
    # tool.sh --module <module> <tool>: where <tool> is once the module is loaded.
    if ! type module >/dev/null 2>&1; then
        for init in "${MODULESHOME:-/nowhere}/init/bash" /etc/profile.d/modules.sh \
                    /usr/share/Modules/init/bash /etc/profile.d/lmod.sh; do
            # shellcheck disable=SC1090
            [ -f "$init" ] && . "$init" >/dev/null 2>&1 && break
        done
    fi
    type module >/dev/null 2>&1 || exit 1
    module load "$2" >/dev/null 2>&1
    command -v "$3"
    exit
fi

beside() {                       # the directory of a compiler, where a suite puts its tools too
    local found
    found=$(command -v "$1" 2>/dev/null) && dirname "$(readlink -f "$found")"
}

suite=$name dirs=() modules=()
case $name in
    nsys|ncu)
        [ "$name" = nsys ] && suite="Nsight Systems" kit=systems || { suite="Nsight Compute"; kit=compute; }
        for root in "${CUDA_HOME:-}" "${CUDA_ROOT:-}" "${CUDA_PATH:-}" /usr/local/cuda; do
            [ -n "$root" ] && dirs+=("$root/bin" "$root"/nsight-"$kit"-*/bin "$root"/nsight-"$kit"-*)
        done
        for root in "${NVHPC_ROOT:-}" "${NVHPC:-}"/Linux_*/[0-9]* /opt/nvidia/hpc_sdk/Linux_*/[0-9]*; do
            [ -n "$root" ] && dirs+=("$root/compilers/bin" "$root"/profilers/Nsight_*/bin "$root"/profilers/Nsight_*)
        done
        dirs+=(/opt/nvidia/nsight-"$kit"*/*/bin /opt/nvidia/nsight-"$kit"*/* "$(beside nvcc)" "$(beside nvc)")
        modules=("nsight-$kit" cuda nvhpc) ;;
    nvidia-smi) suite="the NVIDIA driver" ;;
    rocprofv3|rocprof|rocm-smi)
        suite=ROCm
        for root in "${ROCM_PATH:-}" "${ROCM_HOME:-}" /opt/rocm /opt/rocm-*; do
            [ -n "$root" ] && dirs+=("$root/bin")
        done
        dirs+=("$(beside amdclang)" "$(beside hipcc)")
        modules=(rocm) ;;
    perf) suite="linux-tools"; dirs=(/usr/lib/linux-tools/"$(uname -r)"); modules=(perf) ;;
    py-spy) dirs=("${HOME:-}/.local/bin" "$(beside python3)"); modules=(py-spy) ;;
    valgrind) modules=(valgrind) ;;
esac

path=$(command -v "$name" 2>/dev/null)
if [ -z "$path" ]; then
    # Several versions installed side by side: the latest.
    for dir in "${dirs[@]}"; do
        [ -n "$dir" ] && [ -f "$dir/$name" ] && [ -x "$dir/$name" ] && echo "$dir/$name"
    done | sort -Vu > "${TMPDIR:-/tmp}/mimir-tool.$$"
    path=$(tail -n 1 "${TMPDIR:-/tmp}/mimir-tool.$$")
    rm -f "${TMPDIR:-/tmp}/mimir-tool.$$"
fi
if [ -z "$path" ]; then
    for module in "${modules[@]}"; do
        path=$(bounded 30 bash "$0" --module "$module" "$name" 2>/dev/null | tail -n 1)
        [ -x "$path" ] && break
        path=
    done
fi
if [ -z "$path" ]; then
    where="on PATH"
    [ ${#dirs[@]} -gt 0 ] && where="$where, in an install of its suite"
    [ ${#modules[@]} -gt 0 ] && [ -n "${MODULEPATH:-}${MODULESHOME:-}" ] && where="$where, in the modules ${modules[*]}"
    echo "$name ($suite) is not there: not found $where" >&2
    exit 1
fi

scratch=$(mktemp -d "${TMPDIR:-/tmp}/mimir-tool.XXXXXX") || exit 1
trap 'rm -rf "$scratch"' EXIT
said=$scratch/said
case $name in
    nsys)
        bounded 60 "$path" profile -t cuda -s none --force-overwrite true -o "$scratch/try" true > "$said" 2>&1
        ok=$?
        ls "$scratch"/try.* >/dev/null 2>&1 || ok=1 ;;
    rocprofv3)
        bounded 60 "$path" --kernel-trace --output-format csv -d "$scratch" -- true > "$said" 2>&1
        ok=$? ;;
    nvidia-smi)
        bounded 30 "$path" -L > "$said" 2>&1 && grep -q '^GPU ' "$said"
        ok=$? ;;
    rocm-smi)
        bounded 30 "$path" --showuse > "$said" 2>&1 && grep -q 'GPU' "$said"
        ok=$? ;;
    perf)
        bounded 30 "$path" stat -x, -e task-clock -- true > "$said" 2>&1
        ok=$? ;;
    *)  bounded 30 "$path" --version > "$said" 2>&1
        ok=$? ;;
esac
if [ "$ok" != 0 ]; then
    echo "$name is at $path and does not work here: $(grep -v '^[[:space:]]*$' "$said" | tail -n 1 | cut -c1-300)" >&2
    exit 1
fi
echo "$path"
