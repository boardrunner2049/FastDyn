# Heap sanitizer

`heap_sanitizer` is FastDyn's opt-in, page-granular guarded heap checker. It is not compiler AddressSanitizer and does not claim its coverage. The first supported target is a single-vCPU Cortex-M3/M4 FreeRTOS firmware using declared `pvPortMalloc` and `vPortFree` interfaces.

> **Measured single-worker result — 7.9% faster with left placement and 9.3% faster with right placement in the FreeRTOS queue workload interval.** Across 30 runs per configuration, mean interval time fell from 5.179 ms to 4.771 ms / 4.697 ms with UAF and guard checking enabled. Whole-command wall time, including startup and reporting, increased by **0.7% / 2.1%** respectively. These results measure the combined effect of allocator replacement and protection on this one workload. A fully checked input requires both placements, and the paired pilot averaged **1.187 s wall time**. [Measurement details and reproduction commands](#queue-workload-performance)

## Run it

Build with `source ./setup.sh --build-qemu` from the checkout root. The submodule pin is the published QEMU revision `957530a`. Setup applies the tracked RAM-span, sparse-window, prepared-span and capture patches in order and builds the matching runtime. The QEMU `FastSan` review branch contains the same code. Build the queue firmware with the pinned kernel before running either placement.

```sh
git clone --branch V11.1.0 --depth 1 https://github.com/FreeRTOS/FreeRTOS-Kernel.git /tmp/fastsan-freertos-kernel
git -C /tmp/fastsan-freertos-kernel checkout --detach dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-freertos-kernel
fastdyn run -c configs/heap_sanitizer/left.toml -o out-left
fastdyn run -c configs/heap_sanitizer/right.toml -o out-right
python tools/heap_sanitizer_pair.py --left configs/heap_sanitizer/left.toml --right configs/heap_sanitizer/right.toml --output out-pair
```

The build generates `tests/binaries/heap_sanitizer/queue_workload.elf` in an ignored directory. It requires the GNU Arm Embedded toolchain (`gcc-arm-none-eabi` and `binutils-arm-none-eabi` on Debian/Ubuntu). Pass the kernel path as the first argument or set `FREERTOS_KERNEL`. The [corpus instructions](../tests/integration/heap_sanitizer/README.md) also describe how to generate the adversarial fixtures in a separate output directory.

The feature is off by default. Its table accepts only these settings:

```toml
[CPU.cpu0.plugins.heap_sanitizer]
enabled = true
placement = "left"             # or "right"
allocator_model = "freertos"
arena_base = 0x60000000
arena_size = 0x01000000
history_limit = 1024
finish_at = "vTaskDelay"
finish_hits = 2
input_id = "optional-stable-input-name"
# Optional, empty by default. Each slot is consumed once per epoch.
preallocate = [{size = 4096, count = 128}]
```

Invalid settings are rejected before guest execution. The arena must be a 4-KiB-aligned range in Cortex-M external RAM, outside configured device ranges. The preprocessor resolves `Reset_Handler`, allocator functions, and the named finish hook from the firmware's symbols.

## Layout and lifetime

The QEMU span API reserves one guest window and one private RAM backing for the epoch. During address translation the window resolves each live page to ordinary RAM. Guards and retired pages resolve to the window's fault handler. A cached live load or store uses the usual TCG RAM instruction sequence. The page-state lookup occurs on refill. On Linux the backing requests base pages so touching a small payload avoids transparent huge-page allocation and compaction.

For requested size `n`, ABI alignment `A = 8`, and effective granule `G = max(QEMU translation page, host page)`:

```text
rounded = align_up(n, A)
payload = align_up(rounded, G)
slot = inaccessible G | accessible exclusive payload | inaccessible G
left pointer  = payload start
right pointer = payload end - rounded
```

Slots are monotonically consumed during an execution epoch. Free retires every payload page before returning to guest code. The backend keeps backing for touched pages until process exit and reports reserved, revoked, and reclaimed bytes separately. The example reserves 16 MiB of guest address space, 16 MiB of host RAM address space and a 16 KiB page-state table. Host RSS depends on the pages touched. Exhausting the slot or history budget yields `resource_exhausted`.

Initial reservation changes the QEMU memory topology. The reset hook exits to the outer CPU loop so pending dispatch updates complete. Subsequent map and revoke operations publish page-state changes and synchronously call the existing full TLB flush on the sole vCPU. That flush covers the main and victim entries across MMU contexts, clears the jump cache, and notifies supercache. The allocator hooks set the ABI result and Thumb PC and use FastDyn's control-flow-changing callback flag to emit an unconditional translated-block exit.

## Optional guarded bins

`preallocate` accepts an array of `{size, count}` tables. Sizes must be distinct
positive multiples of 4096 and counts must be positive integers. Preparation
sorts bins by size and checks their combined history and arena budgets. At
runtime each payload capacity is rounded up to the effective enforcement
granule. Every slot has its own leading and trailing guards.

The generic QEMU span API v3 adds `prepare` and `activate` operations. At reset,
the plugin prepares each slot's descriptor, host-owned ledger entry and populated
RAM backing. Prepared payloads and guards stay inaccessible to the guest.
Allocation consumes the next unused slot from the smallest available bin that
fits, then activates that payload and returns the correctly aligned pointer.
Requests outside the available bins use fresh on-demand slots after the bin
reservations. Free revokes the payload permanently for the epoch. Bin counts
therefore describe cumulative allocation capacity. A freed slot remains retired.

Both activation and free retain the established TLB and supercache invalidation.
The ordinary translated live-access path is identical for both allocation modes.
The ledger remains sorted by slot address and records allocation IDs separately,
so a large-bin allocation followed by a small-bin allocation is attributed
correctly. An access to a prepared but unissued payload reports `unallocated_arena`.

Prepared slots consume arena and history capacity immediately. The reported
`arena_used` includes their guards and payload spans, including unused slots.
`preallocated_payload_bytes` records the populated payload backing,
`preallocated_slots` counts prepared slots, and `preallocated_hits` counts those
issued to the guest. `preallocation_ns` is part of `reservation_ns` and the
complete `guest_interval_ns`. `execution_after_setup_ns` records the interval
after initial preparation. Whole-command timing includes every phase.

## Coverage matrix

| Area | Current status |
| --- | --- |
| CPU translated data reads/writes to live payload pages | Supported through ordinary RAM with no sanitizer callback or metadata check per access. |
| Leading/trailing guards, cross-page accesses, retired payload pages | Supported through the arena fault mapping. |
| Warm translated stale access and TLB/supercache pressure | Exercised by the probe suite with `supercache_flat = true`. |
| `pvPortMalloc(size)` / `vPortFree(pointer)` | Supported, including `free(NULL)`, exact/interior/foreign/double free checks, and zero-size allocation returning NULL. |
| Paired left/right pilot | Supported as two isolated QEMU processes. |
| Cortex-M call/return adapter | Thumb returns only; no exception-return allocator entry. |

The run manifest records firmware hash, epoch, allocator APIs, page sizes, arena, placement, reset method, capabilities, optimizer state, and final status. Result data includes allocation/free counts, mapping/revocation operations and time, memory accounting, and structured violation diagnostics. The allocation ledger is host-owned.

## Limits and rejected configurations

This milestone rejects multiple guest CPUs, non-Cortex-M3/M4 CPUs, external memory-access/device-DMA modes, fuzzing/FMU/twintrace/finline combinations, and additional runtime plugins that could create an unchecked access path. It does not support `calloc`, `realloc`, aligned/output-pointer allocators, C++ allocation, custom pools, executable heap pages, guest DMA, host-retained raw heap pointers, aliases outside the protected mapping, or in-process reset.

It uses a fresh QEMU process as its complete epoch/reset boundary. A paired pilot shares immutable firmware and input artifacts only; guest RAM, mappings, ledgers, QEMU state, cache paths, ports, and artifacts are private.

The mechanism checks page/granule reachability, not byte provenance:

- An intra-object overwrite remains accessible.
- Alignment padding can be accessible. For `n=13`, `A=8`, right placement leaves three accessible bytes after the object; the probe demonstrates that expected miss and the result reports `tail_slack`.
- A large out-of-bounds access can skip finite guards and land in another live payload. The probe demonstrates that known miss.
- A supported split access can complete its initial segment before QEMU faults the segment reaching a guard; no rollback is claimed.

The target's FreeRTOS heap implementation is deliberately bypassed, so this tests clients of that allocator rather than its internal free-list logic.

## Diagnostics and access paths

A guard or retired payload access ends the affected process with status `violation` and reason `spatial_guard` or `use_after_free`. Double, interior, and foreign frees report `double_free`, `interior_free`, or `invalid_free`. Records include PC, fault address, direction, width, CPU, placement, allocator identity, requested/rounded sizes, tail slack, payload/guard bounds, allocation/free return PCs, and allocation ID when known.

`completed`, `resource_exhausted`, `unsupported`, and a missing result remain distinct from a finding. The paired runner records a sibling it stops as `cancelled`, never as successfully checked.

| Access path | Enforcement / validation |
| --- | --- |
| Normal translated RAM access | Live payload is QEMU RAM; guards and retired slots fall through to the fault region. |
| Large allocation later page | Probe frees and accesses all three pages. |
| Unaligned/wide cross boundary | Probe executes a 32-bit load/store whose final bytes enter a guard. |
| Cached translations | Probe executes live, frees, pressures translations, then executes the same stale instruction with supercache enabled. |
| MMIO fallback | Arena uses higher-priority regions over the broad Cortex-M fallback; the fault callback is exercised. |
| DMA, device host pointers, execution from heap | Unsupported and not claimed. |

## Verification

Run the focused suite after building:

```sh
python tests/integration/heap_sanitizer/check.py /tmp/heap-sanitizer-probes
python tests/integration/heap_sanitizer/check.py /tmp/heap-sanitizer-bin-probes --preallocate
python -m pytest -q tests/unit/test_virtual_preprocessing.py
```

The probe suite validates both placements' valid accesses for sizes 1, 7, 8, 9, 13, 4095, 4096, 4097, and 12320; read/write guards; wide cross-boundary accesses; every large-object page after free; warm stale accesses; no slot reuse; invalid frees; exhaustion; padding; and guard-skipping expected misses. It also verifies that the original fixture allocator bodies cannot run.

The bin variant also validates inaccessible unissued payloads, mixed size-class
allocation order, exhaustion of prepared slots followed by fallback, and
nonreuse after free. The 38 bin cases and 34 on-demand cases pass with both
placements represented. The repository unit suite passes 378 tests, and the
ordinary FreeRTOS example and a paired bin execution complete successfully.

## Queue workload performance

The acceptance threshold was at most 5% added mean elapsed time in the single-worker FreeRTOS queue interval. Each run starts at reset and ends at the second task-delay entry, including arena reservation, 70 allocations and 64 frees. Each of 30 blocks ran the original allocator, guarded left and guarded right sequentially on the same host core. The order rotated through all six permutations. All 90 runs completed. The original build used FastDyn `5f2ed335` and QEMU `957530a`. The sparse-window QEMU change is `9b5518a`. The workload ELF was identical across builds.

| Mode | Mean interval | Interval time change | Mean whole-command wall | Whole-command time change |
| --- | ---: | ---: | ---: | ---: |
| Original FreeRTOS allocator | 5.179 ms | reference | 966.5 ms | reference |
| Guarded left | 4.771 ms | −7.9% | 972.8 ms | +0.7% |
| Guarded right | 4.697 ms | −9.3% | 987.0 ms | +2.1% |

Both placements met the threshold on this workload. A paired-block percentile bootstrap of the ratio of means (10,000 resamples, seed 803) gives 95% intervals of −12.5% to −2.4% for left and −12.6% to −5.9% for right. The replacement bypasses the original FreeRTOS heap bookkeeping. The comparison measures the net effect of replacement and protection. Mean reservation cost was 0.18 ms and map plus revoke cost was 0.20 ms per run. The guest-interval clock stops at the workload endpoint, before writing the report. Whole-command wall time includes preparation, reporting and shutdown.

Eight additional two-core trials per configuration measured **1.187 s wall and 2.007 child CPU-seconds per checked left/right pair**. Two independent original runs took 1.031 s wall and 1.915 child CPU-seconds combined. This gives 0.84 fully checked inputs/s versus 1.94 original-allocator executions/s on the same two-core budget.

Reproduce from the FastSan root with the venv active and a separately built original checkout at the revisions above. Select available host CPUs with `taskset`. Each output directory must be new. Individual measurements and host details accompany the benchmark in [sparse.jsonl](../benchmarks/heap_sanitizer/sparse.jsonl).

```sh
taskset -c 3 python benchmarks/heap_sanitizer/compare.py /path/to/original out-single --blocks 30
taskset -c 3,4 python benchmarks/heap_sanitizer/compare.py /path/to/original out-pairs --blocks 0 --pairs 8
```

## Guarded-bin measurement

Thirty fresh-process trials per mode compared the same build with on-demand
slots and a prepared bin of 128 slots, each with a 4096-byte payload. Runs used
host CPU 3 and rotated through the permutations of the four modes. Every run
completed 70 allocations and 64 frees. All 70 allocations in each bin run used
prepared slots. The bin populated 512 KiB of payload backing and reserved
1.5 MiB of guest slot space including guards.

| Placement and mode | Setup | Execution after setup | Complete guest interval | Whole-command wall |
| --- | ---: | ---: | ---: | ---: |
| Left, on demand | 0.169 ms | 4.261 ms | 4.431 ms | 959.8 ms |
| Left, prepared bins | 0.339 ms | 4.280 ms | 4.619 ms | 968.4 ms |
| Right, on demand | 0.169 ms | 4.267 ms | 4.436 ms | 964.9 ms |
| Right, prepared bins | 0.329 ms | 4.233 ms | 4.562 ms | 961.5 ms |

Preparation added about 0.16–0.17 ms. Complete guest-interval means increased
4.2% left and 2.8% right. After setup, the mean changes were +0.4% and −0.8%.
A paired-block bootstrap of the ratio of means (10,000 resamples, seed 803)
gave 95% intervals of −4.1% to +6.4% and −4.7% to +3.3% for those after-setup
changes. This experiment found no clear execution-time benefit on the short
queue workload. Preparation moves host allocation and page population into
startup, while each activation and revocation still invalidates cached access.
The option is disabled by default. Longer steady-state workloads remain
unmeasured.

Reproduce with the corpus already built and an available host core selected.
The harness generates local configurations and logs in a new output directory.
Final samples and executable hashes are in
[preallocation.jsonl](../benchmarks/heap_sanitizer/preallocation.jsonl).

```sh
taskset -c 3 python benchmarks/heap_sanitizer/preallocation.py out-bins --blocks 30 --count 128
```

## Earlier per-allocation MemoryRegion backend

The initial real-firmware workload is a queue create/send/receive/delete loop. It performs 70 allocations and 64 frees per run. Five runs used FastDyn `5f2ed335` as the original-allocator baseline and QEMU `957530a`; cold process startup is included. `guest_interval` is the instrumented guest interval and `vCPU` is its thread CPU time. Values are mean plus/minus sample standard deviation, milliseconds unless stated.

| Configuration | Guest interval | vCPU | End-to-end wall | Process CPU | Peak RSS |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original allocator, one worker | 6.091 ± 0.245 | — | 940 ± 33 | 932 ± 27 | 96,218 KiB |
| Guarded left, one worker | 18.563 ± 0.597 | 16.476 ± 0.652 | 966 ± 34 | 960 ± 32 | 96,701 KiB |
| Guarded right, one worker | 19.395 ± 0.883 | 17.486 ± 0.565 | 966 ± 13 | 960 ± 12 | 97,633 KiB |
| Two original workers, equal two-core budget | 5.740 ± 0.685 per worker | — | 968 ± 30 | 1,920 ± 46 | 97,373 KiB |
| Left + right paired workers | 17.887 ± 1.026 per worker | 16.336 ± 0.514 | 1,072 ± 18 | 2,026 ± 22 | 97,170 KiB |

The guarded workers consumed 860,160 bytes of guest arena cumulatively, had 32,768 bytes peak mapped payload, reclaimed 262,144 bytes of payload backing, and performed 70 mappings plus 64 revocations. Mapping/revocation topology work accounted for 10.612 ± 0.880 ms left and 11.280 ± 1.039 ms right. The effective enforcement granule and host page were 4096 bytes; QEMU's translation page was 1024 bytes. No run exhausted its arena/history budget.

The paired result includes orchestration and uses separate writable cache/RAM paths. It is a correctness pilot for complementary placement, not evidence that two replicas share translated code or mutable state. Raw repetitions and exact commands are in `benchmarks/heap_sanitizer/raw.jsonl`.


The companion [leak detector](LeakSanitizer.md) reuses this allocator's live ledger.
Runtime-only plans/manifests are now excluded from translation dependencies through
the generic `cache_artifacts` contract, so fresh execution identities do not prevent
cache reuse. The [leak evaluation](../benchmarks/leak_sanitizer/README.md) includes
actual warm version-5 cache measurements; the cold speedup above must not be
interpreted as a speedup for every cache state.
