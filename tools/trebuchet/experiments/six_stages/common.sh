# Shared locations for the six-stage experiment. Source from the stage scripts.
set -eu
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd -- "$here/../../../.." && pwd)
cd "$repo"
: "${WORK:?Set WORK to a fresh, absolute directory outside this repository}"
: "${QEMU_SRC:?Set QEMU_SRC to the patched FastDyn QEMU source directory}"
: "${PIN_QEMU:?Set PIN_QEMU to the unmodified FastDyn pin executable}"
export FIRMBOLT_SRC=${FIRMBOLT_SRC:-${FIRMBOLT_REPO:-"$repo/third_party/firmbolt"}}
export TREBUCHET_FASTDYN="$repo" FASTDYN_SRC="$repo" EVAL_ROOT="$WORK" GUEST_WORK="$WORK/guest"
export TREBUCHET_WORK="$WORK/frames" TREBUCHET_QEMU="$QEMU_SRC/build/qemu-system-arm"
export FORK_QEMU_SRC="$QEMU_SRC" FORK_QEMU="$TREBUCHET_QEMU" STOCK_QEMU=/usr/bin/qemu-system-arm
export FIRMBOLT_BOLT=${FIRMBOLT_BOLT:-"$FIRMBOLT_SRC/third_party/preflight/llvm-build/bin/llvm-bolt"}
export RELEASE_PLUGIN="$WORK/release-build/libfastdyn.so"
py="$repo/fastdyn-env/bin/python"
export PATH="$repo/fastdyn-env/bin:$PATH"
runner="$repo/tools/trebuchet/runner"
scripts="$here/../o4_fixed_point"
export PYTHONPATH="$repo/tools/scopt:$repo/tools/trebuchet/lib:$runner${PYTHONPATH:+:$PYTHONPATH}"
for f in "$PIN_QEMU" "$TREBUCHET_QEMU" "$FIRMBOLT_BOLT" "$py" "$RELEASE_PLUGIN"; do
    test -f "$f" || { echo "Missing prerequisite $f" >&2; exit 1; }
done
case "$(realpath -m "$WORK")/" in "$repo/"*) echo "WORK must be outside FastDyn" >&2; exit 1;; esac
