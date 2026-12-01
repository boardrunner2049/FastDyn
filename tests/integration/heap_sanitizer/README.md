# Heap sanitizer integration fixtures

`probe.c` is a freestanding Cortex-M adversarial fixture built by `check.py`. It deliberately defines allocator and completion functions that never return; passing therefore proves that the sanitizer hook redirects the translated block, not just its PC. The harness checks structured results for both placements, guards, temporal revocation, translation pressure, allocator misuse, exhaustion, alignment padding, and known page-granularity misses.

Run it from the repository root after building FastDyn:

```sh
python tests/integration/heap_sanitizer/check.py /tmp/heap-probes
```

`queue_workload.c` is the meaningful FreeRTOS firmware workload used for the example configurations and measurements. It creates, uses, and deletes queues in a task-delay wrapper to exercise genuine FreeRTOS allocation call sites. Regenerate its checked-in ELF with:

```sh
tests/integration/heap_sanitizer/build-queue.sh /path/to/FreeRTOS-Kernel
```

The script requires FreeRTOS-Kernel v11.1.0 commit `dbf70559b27d39c1fdb68dfb9a32140b6a6777a0`, `arm-none-eabi-gcc`, and `ld`.
