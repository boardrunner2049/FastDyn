#!/usr/bin/env bash
# Build the native pieces needed by Trebuchet's Cortex-M application runner on Ubuntu 24.04.
set -euo pipefail
root=$(git rev-parse --show-toplevel)
case $# in
    0) catalog= ;;
    2) if [[ $1 != --helper-catalog ]]; then echo "usage: $0 [--helper-catalog variants.json]" >&2; exit 2; fi
       catalog=$(realpath -e "$2") ;;
    *) echo "usage: $0 [--helper-catalog variants.json]" >&2; exit 2 ;;
esac
cd "$root"
git submodule update --init --depth 1 third_party/common/qemu
qemu=$root/third_party/common/qemu
mkdir -p "$qemu/build-sc"
(
    cd "$qemu/build-sc"
    # QEMU's decoder generator iterates sets of independent fields.
    export PYTHONHASHSEED="${PYTHONHASHSEED:-0}"
    ../configure --target-list=arm-softmmu --enable-plugins --disable-docs --enable-supercache
    ninja -j"${BUILD_JOBS:-3}" qemu-system-arm
)
executable=$qemu/build-sc/qemu-system-arm
if [[ -n $catalog ]]; then
    bundle=$qemu/build-sc/scopt-helper-catalog.o
    PYTHONPATH="$root/tools/scopt${PYTHONPATH:+:$PYTHONPATH}" python3 -m scopt.helper_spec.link_catalog \
        --manifest "$catalog" --qemu-source "$qemu" --output "$bundle" --link-build "$qemu/build-sc"
    executable=$qemu/build-sc/scopt/qemu-system-arm
fi
mkdir -p build
meson setup build -Ddevice_models=true -Dqemu_path="$qemu"
ninja -C build -j"${BUILD_JOBS:-3}"
"$executable" --version
sha256sum "$executable" build/libfastdyn.so
