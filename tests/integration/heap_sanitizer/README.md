# Heap sanitizer integration fixtures

`probe.c` is a freestanding Cortex-M adversarial fixture built by `check.py`. It deliberately defines allocator and completion functions that never return; passing therefore proves that the sanitizer hook redirects the translated block, not just its PC. The harness checks structured results for both placements, guards, temporal revocation, translation pressure, allocator misuse, exhaustion, alignment padding, and known page-granularity misses.

Run commands from the repository root with the FastDyn environment active. Install
`git` and the GNU Arm Embedded toolchain (`gcc-arm-none-eabi` and
`binutils-arm-none-eabi` on Debian/Ubuntu). Build FastDyn with
`source ./setup.sh --build-qemu` before running the corpus.

`queue_workload.c` exercises FreeRTOS queue creation, send, receive and deletion
from two tasks. Build the firmware used by the example configurations with the
pinned FreeRTOS-Kernel v11.1.0 sources:

```sh
git clone --branch V11.1.0 --depth 1 https://github.com/FreeRTOS/FreeRTOS-Kernel.git /tmp/fastsan-freertos-kernel
git -C /tmp/fastsan-freertos-kernel checkout --detach dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-freertos-kernel
fastdyn run -c configs/heap_sanitizer/left.toml -o /tmp/heap-queue-left
fastdyn run -c configs/heap_sanitizer/right.toml -o /tmp/heap-queue-right
```

The build script verifies the kernel revision and writes
`tests/binaries/heap_sanitizer/queue_workload.elf` into an ignored directory.
An optional second argument selects another output path. Configure the firmware
path accordingly when using that option. Generated firmware, probe binaries,
logs and execution directories are local build products.

Generate and execute the adversarial corpus with:

```sh
python tests/integration/heap_sanitizer/check.py /tmp/heap-probes
python tests/integration/heap_sanitizer/check.py /tmp/heap-bin-probes --preallocate
```

Use a new output directory for each invocation. The harness compiles `probe.c`
for every case and retains its ELF, configuration and structured results there.
This corpus needs the Arm toolchain and the board linker script already in the
repository. See [HeapSanitizer.md](../../../docs/HeapSanitizer.md) for the paired
runner and the performance measurement commands.

`--preallocate` runs the checks with guarded bins and adds cases for unused
payload protection, mixed size classes and fallback after prepared slots run out.
