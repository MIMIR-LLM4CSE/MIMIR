#!/bin/bash
# A build with memory checks in: the compilers it calls by name are met first in <dir>, each
# there passing its arguments on with AddressSanitizer or the bounds checks it has.
#
# Usage: memory.sh <dir> <build argv...>
# Exits as the build does, or 97 when it called none of these compilers.
set -u
dir=$1
shift
rm -rf "$dir"
mkdir -p "$dir"
asan="-g -fsanitize=address -fno-omit-frame-pointer"

wrap() {
    local name=$1 real=$2 flags
    case $name in
        gfortran*) flags="$asan -fcheck=bounds" ;;
        ifort|ifx) flags="-g -traceback -check bounds" ;;
        nvfortran|pgfortran) flags="-g -Mbounds" ;;
        *) flags=$asan ;;
    esac
    printf '#!/bin/bash\necho "%s" >> "%s/used"\nexec "%s" "$@" %s\n' "$name" "$dir" "$real" "$flags" > "$dir/$name"
    chmod +x "$dir/$name"
}

for name in gcc g++ cc c++ clang clang++ icx icpx gfortran ifort ifx nvfortran pgfortran; do
    real=$(command -v "$name") && wrap "$name" "$real"
done
# A compiler named by its path is met here too.
for v in CC CXX FC F77 F90; do
    named=${!v:-}
    name=$(basename "${named:-none}")
    case $named in /*) [ -x "$dir/$name" ] && wrap "$name" "$named" && export "$v=$dir/$name" ;; esac
done
export PATH="$dir:$PATH"
"$@"
rc=$?
[ "$rc" -eq 0 ] && [ ! -e "$dir/used" ] && exit 97
exit $rc
