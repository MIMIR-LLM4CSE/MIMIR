#!/bin/bash
# A profile's steps on a compute node: for each group, the first of its tools that works
# there and records something, with nothing but a shell. The server reads what they leave.
#
# Usage: profile.sh <dir> <steps>
# A step is tab-separated, its tool written @tool@ in an argv that is shell-quoted:
#   "take <group> <tool>[:<variant>] <cwd> <timeout s> <glob of what it records> <argv>"
#   "then <group> <tool>[:<variant>] <cwd> <timeout s> <file for its output, or -> <argv>"
# A group's later tools are passed over once one has recorded; "then" follows its own tool's
# run. results/ holds, per group, run.* (how it ended), why.* (why a tool was passed over)
# and took.* (the one that recorded).
dir=$1
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$dir/results" "$dir/logs"
declare -A paths
shopt -s globstar
active=""

now() {
    local t
    t=$(date +%s.%N 2>/dev/null)
    case $t in *N|'') t=$(date +%s) ;; esac
    printf '%s' "$t"
}

settle() {                       # say whether the tool that just ran recorded something
    local found
    if [ -n "$active" ]; then
        while IFS= read -r found; do
            if [ -s "$found" ]; then
                echo "${active#*.}" > "$dir/results/took.${active%%.*}"
                break
            fi
        done < <(compgen -G "$wanted")
    fi
    active=""
}

tool_of() {                      # the tool's path, looked for once; 1 and why.<step> without it
    local tool=${1#*.}
    tool=${tool%%:*}
    if [ -z "${paths[$tool]+x}" ]; then
        paths[$tool]=$(bash "$here/tool.sh" "$tool" 2> "$dir/results/lacks.$tool")
    fi
    path=${paths[$tool]}
    [ -n "$path" ] || cp "$dir/results/lacks.$tool" "$dir/results/why.$1"
    [ -n "$path" ]
}

bounded=""
command -v timeout >/dev/null 2>&1 && bounded=1
run() {                          # <cwd> <timeout> <argv>
    cd "$1" || exit 126
    local limit=$2 words=() word
    eval "set -- $3"
    for word in "$@"; do words+=("${word//@tool@/$path}"); done
    if [ -n "$bounded" ] && [ "$limit" != 0 ]; then exec timeout "$limit" "${words[@]}"; fi
    exec "${words[@]}"
}

while IFS=$'\t' read -r kind group tool cwd limit file argv; do
    step="$group.$tool"
    case $kind in
        take)
            settle
            [ -s "$dir/results/took.$group" ] && continue
            path=""
            case $argv in *@tool@*) tool_of "$step" || continue ;; esac
            started=$(now)
            (run "$cwd" "$limit" "$argv") < /dev/null > "$dir/logs/$step.log" 2>&1
            rc=$?
            printf 'rc=%s\nstarted=%s\nended=%s\n' "$rc" "$started" "$(now)" > "$dir/results/run.$step"
            active=$step wanted=$file ;;
        then)
            [ "$active" = "$step" ] || continue
            if [ "$file" = - ]; then
                (run "$cwd" "$limit" "$argv") < /dev/null >> "$dir/logs/$step.log" 2>&1
            else
                (run "$cwd" "$limit" "$argv") < /dev/null > "$file" 2>> "$dir/logs/$step.log"
            fi ;;
    esac
done < "$2"
settle
exit 0
