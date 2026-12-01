# Leak detector corpus

Use the pinned FreeRTOS kernel and Arm toolchain in
[the feature guide](../../../docs/LeakSanitizer.md). The baseline queue workload is
unchanged; `build-queue.sh` accepts an optional third argument `introduced-leak`
which links this directory's `introduced.c` wrapper around queue deletion. It
abandons two 24-byte objects deliberately. This is detection evidence, not a known
vulnerability or performance comparison. No generated firmware is committed.

```sh
source fastdyn-env/bin/activate
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel
python tests/integration/leak_sanitizer/check.py /tmp/leak-checks --kernel /tmp/fastsan-kernel
```

The runner builds the introduced variant into the output directory, generates
concrete configurations and runs both placements with cold/reused private caches.
It checks baseline retention, introduced findings, unused preallocated bins,
complete versus incomplete captures, fresh-process identity isolation and offline
replay of every saved complete snapshot. An incomplete-capture case intentionally
uses a 1 KiB snapshot budget; it must never report a completed clean analysis.

The configurations in `configs/leak_sanitizer/` are normal `fastdyn run` inputs.
The benchmark uses the baseline firmware and saves final machine-readable results
separately under `benchmarks/leak_sanitizer/`.
