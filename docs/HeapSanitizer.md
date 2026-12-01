# Heap sanitizer

`heap_sanitizer` is FastDyn's opt-in, page-granular guarded heap checker. It is not compiler AddressSanitizer and does not claim its coverage. The first supported target is a single-vCPU Cortex-M3/M4 FreeRTOS firmware using declared `pvPortMalloc` and `vPortFree` interfaces.

## Run it

Build FastDyn and its pinned QEMU submodule, then run either placement:

```sh
fastdyn run -c configs/heap_sanitizer/left.toml -o out-left
fastdyn run -c configs/heap_sanitizer/right.toml -o out-right
python tools/heap_sanitizer_pair.py --left configs/heap_sanitizer/left.toml --right configs/heap_sanitizer/right.toml --output out-pair
```

The example configurations use the checked-in, regenerable FreeRTOS queue workload at `tests/binaries/heap_sanitizer/queue_workload.elf`. Regenerate it with `tests/integration/heap_sanitizer/build-queue.sh`; this requires an `arm-none-eabi` toolchain and FreeRTOS-Kernel v11.1.0 at commit `dbf70559b27d39c1fdb68dfb9a32140b6a6777a0`. Pass its path as the first argument or set `FREERTOS_KERNEL`.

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
```

Invalid settings are rejected before guest execution. The arena must be a 4-KiB-aligned range in Cortex-M external RAM, outside configured device ranges. The preprocessor resolves `Reset_Handler`, allocator functions, and the named finish hook from the firmware's symbols.

## Layout and lifetime

The QEMU span API reserves a faulting background MemoryRegion over the arena. Each live allocation overlays ordinary RAM for just its payload pages. The background region has higher-priority fault handling and is not an unimplemented-device fallback. Revocation removes the payload mapping; the background then catches guards and retired pages.

For requested size `n`, ABI alignment `A = 8`, and effective granule `G = max(QEMU translation page, host page)`:

```text
rounded = align_up(n, A)
payload = align_up(rounded, G)
slot = inaccessible G | accessible exclusive payload | inaccessible G
left pointer  = payload start
right pointer = payload end - rounded
```

Slots are monotonically consumed during an execution epoch. `free` revokes every payload page before returning to guest code, and a retired guest range is never made live again. Payload backing is released by QEMU and can be reused behind a different guest slot. Exhausting the arena, ledger, or mapping budget ends the execution as `resource_exhausted`; the checker never falls back to the original allocator or recycles an address.

The generic QEMU support is deliberately separate from feature policy. `qemu_plugin_get_span_api` reserves, maps, revokes, resumes after a topology change, and reports an arena fault. Mapping mutations use normal QEMU memory-topology invalidation, including the fork's soft-TLB and supercache mapping-change paths. `resume_at` exits the current translated block, so the original allocator/free body is bypassed rather than merely changing its PC in an instruction callback.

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
python -m pytest -q tests/unit/test_virtual_preprocessing.py
```

The probe suite validates both placements' valid accesses for sizes 1, 7, 8, 9, 13, 4095, 4096, 4097, and 12320; read/write guards; wide cross-boundary accesses; every large-object page after free; warm stale accesses; no slot reuse; invalid frees; exhaustion; padding; and guard-skipping expected misses. It also verifies that the original fixture allocator bodies cannot run.

## Reproducible measurements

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
