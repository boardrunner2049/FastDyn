#!/usr/bin/env bash
# Build the training profiler for the archived December 5 --emulator-profile run.
set -euo pipefail
: "${GUEST_WORK:?}" "${FIRMBOLT_SRC:?}" "${FORK_QEMU_SRC:?}"
sources=$FIRMBOLT_SRC/tool/emulator-profile
dest=$GUEST_WORK/profiler
mkdir -p "$dest"
files=(firmbolt_tbprof.c tbprof2bolt.py tbprof_report.py)
blobs=(77b0af5da62e69970c4fe937e9d6829caecb261f a3f689215e637c1c0eaa39801adc7137fb6e033a f369a7e543e1648bd7f2a58d07fcfc0c41bc2e55)
for i in "${!files[@]}"; do
    name=${files[i]}
    test "$(git hash-object "$sources/$name")" = "${blobs[i]}"
    cp "$sources/$name" "$dest/$name"
done
read -ra glib_cflags <<< "$(pkg-config --cflags glib-2.0)"
cflags=(-O2 -shared -fPIC "-I$FORK_QEMU_SRC/include/qemu" "-I$FORK_QEMU_SRC/include" "${glib_cflags[@]}")
cc "${cflags[@]}" -o "$dest/libtbprof.so" "$dest/firmbolt_tbprof.c"
