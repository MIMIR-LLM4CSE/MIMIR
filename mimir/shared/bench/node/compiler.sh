#!/bin/bash
# A compiler asked for line tables as well: reached under its own name through a directory
# put first on PATH, it runs the real one with the flag that adds them and changes no code
# (GCC and Clang -g1, through an MPI wrapper too). Any other compiler runs as it is, and so
# does every one unless MIMIR_LINE_TABLES names the file where the compilers run are listed.
here=$(cd "$(dirname "$0")" && pwd -P)
name=$(basename "$0")
real=
IFS=:
for dir in $PATH; do
    [ -x "$dir/$name" ] && [ ! -d "$dir/$name" ] || continue
    [ "$(cd "$dir" 2>/dev/null && pwd -P)" = "$here" ] && continue
    real=$dir/$name
    break
done
unset IFS
[ -n "$real" ] || { echo "$name: command not found" >&2; exit 127; }
[ -n "${MIMIR_LINE_TABLES:-}" ] || exec "$real" "$@"
echo "$name" >> "$MIMIR_LINE_TABLES"
for arg in "$@"; do
    case $arg in -g*) exec "$real" "$@" ;; esac
done
case $("$real" --version 2>/dev/null | head -n 3) in
    *Intel*|*NVIDIA*|*nvidia*|*PGI*|*Cray*) ;;
    *"Free Software Foundation"*|*clang*|*flang*) exec "$real" -g1 "$@" ;;
esac
exec "$real" "$@"
