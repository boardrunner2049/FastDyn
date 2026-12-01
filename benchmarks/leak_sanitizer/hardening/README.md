# FreeRTOS leak detector release measurements

FastDyn `422ddaf1e5a83e9100326c8e7596638d6cbdc8ea` runs the FreeRTOS V11.1.0 queue workload on one Cortex-M4 vCPU with private SRAM. A link-time harness in the board's LED demo makes each task create, use and delete 32 FreeRTOS queues. Each process captures two completed batches at `vTaskDelay`. Every timing mode uses the same ELF. The detection test builds its deliberately leaking variant separately.

## Elapsed time

Against the guarded heap alone (B), asynchronous leak checking (E) added **3.1% left and 3.9% right** to the mean warm guest interval. The elapsed interval through the final drain increased **66.3% left and 72.4% right**. Whole-command wall time increased **10.3% and 11.2%**. Both guest-interval means met the 5% workload target in this experiment. These observations cover one target and two checkpoints per process.

A uses the original allocator. B enables the guarded allocator. C captures and transfers bytes without traversal and reports diagnostic coverage. D waits for each traversal before resuming. E lets the guest continue while the worker traverses the snapshot. Values below are means in milliseconds, except for total process-tree CPU-seconds. Each cell gives left / right.

| Cache | Mode | Guest interval | Through final drain | Whole command | CPU-seconds |
| --- | --- | ---: | ---: | ---: | ---: |
| warm | A | 0.832 / 0.843 | 0.832 / 0.843 | 889.0 / 872.3 | 0.878 / 0.863 |
| warm | B | 1.313 / 1.392 | 1.313 / 1.392 | 884.5 / 888.1 | 0.876 / 0.880 |
| warm | C | 1.406 / 1.480 | 1.595 / 1.718 | 974.3 / 987.3 | 0.970 / 0.970 |
| warm | D | 2.678 / 2.849 | 2.685 / 2.857 | 979.8 / 985.9 | 0.980 / 0.973 |
| warm | E | 1.354 / 1.446 | 2.184 / 2.399 | 975.3 / 987.4 | 0.970 / 0.974 |
| cold | A | 6.005 / 5.988 | 6.005 / 5.988 | 964.1 / 953.5 | 0.878 / 0.869 |
| cold | B | 4.944 / 5.090 | 4.944 / 5.090 | 987.9 / 968.3 | 0.896 / 0.879 |
| cold | C | 5.215 / 4.932 | 6.014 / 5.532 | 1075.1 / 1074.5 | 0.990 / 0.994 |
| cold | D | 6.439 / 6.441 | 6.447 / 6.449 | 1069.2 / 1066.2 | 0.986 / 0.984 |
| cold | E | 4.922 / 4.912 | 6.225 / 6.443 | 1082.4 / 1070.0 | 0.995 / 0.992 |

Warm E spent a mean of 37–38 µs copying both snapshots and 9–10 µs sending them. Per-checkpoint median copy pauses were 18.4 µs left and 20.2 µs right. Each process sent about 15.1 kB. The average final drain was 0.830 ms left and 0.953 ms right. With this short workload, much of the worker's final traversal occurs after the guest finishes.

Each placement had ten cold repetitions and nine measured warm repetitions per mode. Warm guest-interval standard deviations were 0.051 ms (B) and 0.071 ms (E) on the left, and 0.185 ms (B) and 0.177 ms (E) on the right. Warm B and E matched within each block on peak objects, peak requested bytes and cumulative requested bytes. Cold scheduling changed peak concurrency across runs. A small negative cold guest delta therefore cannot establish a speedup. The summaries also provide medians, ranges and operations per wall-clock second. [Left samples](left.jsonl.gz) · [Right samples](right.jsonl.gz)

An earlier independent 200-run series using the same native binary produced warm guest deltas of +1.8% left and +4.1% right. It preceded the final host-side reconciliation changes. That series includes pronounced elapsed-time outliers, including a 1.06-second synchronous cold run. The raw samples preserve them. [Earlier left samples](initial-left.jsonl.gz) · [Earlier right samples](initial-right.jsonl.gz)

The guest interval includes allocation, free and checkpoint capture. The completion interval adds the time after the final guest boundary to drain the scanner. Whole-command elapsed time also includes preparation, the worker launch, QEMU startup and final report reconciliation. The guest can continue after each immutable snapshot has been copied and submitted. A third outstanding snapshot would have to wait for a slot. There are only two checkpoints in the short timed workload.

## Workload and machine

Each B–E execution checks 70 allocations and 64 frees. The reports record 7,940 cumulative requested bytes. A exercises the same firmware with the original allocator and work counter. It has no allocator hooks to count allocations. Six task-related objects remain live at the final boundary. Scheduling can change the first checkpoint and peak simultaneous queue allocations. The raw results retain the observed peaks and each analyzed checkpoint's live object/byte counts.

The host was an Intel Xeon w5-3435X running Linux. The foreground process and its vCPU were pinned to logical CPU 3. The persistent worker in C–E ran on CPU 4, a separate core. Other host activity could run on the machine. Every process handled 64 queue operations. The timing order was counterbalanced with seed 174. The raw headers identify the compiler, QEMU revision, plugin, firmware and source hashes. Arm GCC 13.2.1 produced ELF SHA-256 `3f66873f09d1c7b0ee90952cedda3363bd06cbc2bac7cd62434c245f886bb553`. DWARF can encode the checkout path.

Both placements used ordinary guarded allocations. Each run in B–E reserved 16 MiB of guest arena and host backing, consumed 860,160 guest bytes and used a 6,144-byte allocation ledger. The producer reserved two 1 MiB snapshot buffers. The separate memory experiment ran three processes per mode on the left placement. The largest sampled process-tree PSS was 111.1 MiB in B and 124.4 MiB in E. The worker's largest observed kernel RSS high-water mark was 19.7 MiB. The raw file includes simultaneous PSS and per-role measurements. [Memory samples](memory.jsonl.gz)

The compiled leak plugin registers one rule at `vTaskStartScheduler`, one pre-guest initialization hook, and a subscriber to the heap completion boundary. Inspection of its rule and runtime object showed no load/store callback or translated sanitizer helper. Separate diagnostic executions read version-5 supercache files for all ten mode/placement combinations. Version-6 specialized links remain outside the measured coverage. [Cache diagnostics](supercache.jsonl.gz)

## Correctness gates

The final local run passed 432 unit and MMIO tests, including the terminal interrupt regression. One optional MMIO test skipped because its STM32 image was unavailable. Both ordinary and preallocated heap suites passed, with 34 and 38 cases respectively. The minimal FreeRTOS example returned register zero equal to three and emitted its timing line.

The release gate completed 24 full traversals across 12 real firmware executions. Four deliberately over-budget captures in two additional executions produced incomplete results and a failing process exit. The introduced case retained the task objects and identified the same two abandoned 24-byte allocations at both checkpoints, under both placements and both cache states. Removing each of the 65 records individually from an introduced-case snapshot, and repairing the enclosing counts and lengths, produced incomplete results in every case. A separate 24-checkpoint campaign completed with two slots at peak, zero pending at shutdown, and 0.128 ms of cumulative producer slot wait.

Two additional 256-checkpoint campaigns exercised process failures. Killing the worker produced exit 1, `worker_error`, two completed checkpoints and 254 missing. Sending a terminal interrupt to the whole foreground process group produced exit 130, `analysis_incomplete`, two completed and 254 missing after the interruption-classification fix. That fix affects interrupted shutdown. The completed count depends on when the signal arrives.

## Reproduction

Run from the checkout root after building FastDyn and its patched QEMU. Use new output directories. Supercache requires the Linux no-randomize personality for its process tree. The smoke runner sets it locally with `setarch`, and the timing commands below do the same. The firmware gate fetches the pinned kernel and builds both firmware variants. Retain the same baseline ELF throughout timing and cache diagnostics because a rebuild changes the cache's file fingerprint.

```sh
source fastdyn-env/bin/activate
bash tests/integration/run_leak_sanitizer_smoke.sh /tmp/fastsan-gate
setarch "$(uname -m)" -R python benchmarks/leak_sanitizer/measure.py /tmp/fastsan-left --placement left --blocks 10 --vcpu-core 3 --worker-core 4
setarch "$(uname -m)" -R python benchmarks/leak_sanitizer/measure.py /tmp/fastsan-right --placement right --blocks 10 --vcpu-core 3 --worker-core 4
python benchmarks/leak_sanitizer/summarize.py /tmp/fastsan-left/samples.jsonl /tmp/fastsan-right/samples.jsonl
setarch "$(uname -m)" -R python benchmarks/leak_sanitizer/memory.py /tmp/fastsan-left /tmp/fastsan-memory
```

An independent summary can also be computed directly from the two published gzip files. Modes use distinct writable caches. Cold executions use a fresh cache. The first warm execution primes a cache per mode and placement. Both series retain all priming runs. No timing sample was removed for its measured duration.

```sh
python benchmarks/leak_sanitizer/summarize.py benchmarks/leak_sanitizer/hardening/{left,right}.jsonl.gz
mkdir /tmp/fastsan-cache-diagnostics
for side in left right; do
  for mode in A B C D E; do
    QEMU_SC_V6_STATS="/tmp/fastsan-cache-diagnostics/$side-$mode.json" setarch "$(uname -m)" -R taskset -c 3 fastdyn -q run \
      -c "/tmp/fastsan-$side/$mode.toml" -o "/tmp/fastsan-cache-diagnostics/run-$side-$mode"
  done
done
```
