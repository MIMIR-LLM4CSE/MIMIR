#!/bin/bash
# One trial's steps on a compute node, with nothing but a shell: each step's exit code,
# wall time and peak memory go to results/, its output to logs/, the node's facts to
# machine.txt, the job's own span to results/job.<plan name>. The server reads them back and does the rest.
#
# Usage: trial.sh <trial dir> <plan>
# A plan line is tab-separated: "env NAME VALUE" (VALUE shell-quoted), or
# "<build|run|aside|check> <case> <draw> <cwd> <timeout s> <argv, shell-quoted>", aside (no
# argv) moving a draw's outputs to draws/<draw>/ unless the draw before wrote the same, whose
# check is then skipped. A failed build or run ends the trial; a failed aside or check does not.
set -u
dir=$1
plan=$2
name=$(basename "$plan" .plan)
mkdir -p "$dir/results" "$dir/logs"

now() {
    local t
    t=$(date +%s.%N 2>/dev/null)
    case $t in *N|'') t=$(date +%s) ;; esac
    printf '%s' "$t"
}

started=$(now)
{
    echo "host=$(hostname 2>/dev/null || uname -n)"
    echo "arch=$(uname -m)"
    echo "cpu_model=$(grep -m1 -E '^(model name|cpu)[[:space:]]*:' /proc/cpuinfo 2>/dev/null | sed 's/^[^:]*:[[:space:]]*//')"
    if command -v nvidia-smi >/dev/null 2>&1; then
        nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | sed 's/^/gpu=/'
    fi
    # What states the job's GPUs, only where it is set: unset and empty are two answers.
    for v in CUDA_VISIBLE_DEVICES ROCR_VISIBLE_DEVICES SLURM_GPUS_ON_NODE SLURM_JOB_GPUS SLURM_JOB_ID; do
        [ -n "${!v+x}" ] && echo "env.$v=${!v}"
    done
} > "$dir/machine.txt"

# Peak memory when GNU time is there; a timeout when coreutils' is.
timed=""
if [ -x /usr/bin/time ] && /usr/bin/time -f %M -o /dev/null true 2>/dev/null; then
    timed=1
fi
bounded=""
command -v timeout >/dev/null 2>&1 && bounded=1

step() {
    local phase=$1 label=$2 draw=$3 cwd=$4 limit=$5 argv=$6 log res t0 t1 rc
    case $phase in
        build) log="$dir/logs/build.log" ;;
        check) log="$dir/logs/$label.$draw.check.log" ;;
        *) log="$dir/logs/$label.$draw.log" ;;
    esac
    res="$dir/results/$phase.$label.$draw"
    rm -f "$res.rss"
    t0=$(now)
    (
        cd "$cwd" || exit 126
        eval "set -- $argv"
        wrap=()
        if [ -n "$bounded" ] && [ "$limit" != "0" ]; then wrap+=(timeout "$limit"); fi
        if [ -n "$timed" ]; then wrap+=(/usr/bin/time -f %M -o "$res.rss"); fi
        exec ${wrap[@]+"${wrap[@]}"} "$@"
    ) < /dev/null > "$log" 2>&1
    rc=$?
    t1=$(now)
    {
        echo "rc=$rc"
        echo "started=$t0"
        echo "ended=$t1"
        [ -s "$res.rss" ] && echo "rss_kb=$(grep -E '^[0-9]+$' "$res.rss" | tail -n 1)"
    } > "$res"
    rm -f "$res.rss"
    return $rc
}

# Whether the case's outputs are those of its draw set aside last; no when nothing can tell.
same() {
    local before
    before=$(cat "$dir/draws/last.${1//\//_}" 2>/dev/null) || return 1
    diff -r "$dir/draws/$before/outputs/$1" "$dir/outputs/$1" >/dev/null 2>&1
}

aside() {
    local label=$1 draw=$2 out="$dir/outputs/$1" to="$dir/draws/$2/outputs/$1"
    if same "$label"; then
        rm -rf "$out"
    else
        mkdir -p "$(dirname "$to")" && rm -rf "$to" && mv "$out" "$to" && echo "$draw" > "$dir/draws/last.${label//\//_}"
    fi
    mkdir -p "$out"
}

stopped=""
while IFS=$'\t' read -r phase label draw cwd limit argv; do
    [ -z "$phase" ] && continue
    if [ "$phase" = env ]; then
        eval "export $label=$draw"
        continue
    fi
    [ -n "$stopped" ] && continue
    if [ "$phase" = aside ]; then
        aside "$label" "$draw"
        continue
    fi
    # A draw that wrote what the one before did was not set aside: nothing is left to check.
    if [ "$phase" = check ]; then
        case $argv in *"$dir/draws/$draw/"*) [ -d "$dir/draws/$draw/outputs/$label" ] || continue ;; esac
    fi
    if ! step "$phase" "$label" "$draw" "$cwd" "$limit" "$argv"; then
        case $phase in check) ;; *) stopped="$phase.$label.$draw" ;; esac
    fi
done < "$plan"

{
    echo "started=$started"
    echo "ended=$(now)"
    echo "stopped=$stopped"
} > "$dir/results/job.$name"
