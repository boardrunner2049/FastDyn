# Asynchronous heap leak sanitizer

`leak_sanitizer` is an opt-in conservative reachability checker. It copies live
allocation payloads and program roots at a firmware operation boundary, then scans
that immutable snapshot in a persistent worker. It uses the guarded allocator's
single authoritative ledger. It adds no callbacks or checks to ordinary guest
loads/stores and does not change heap placement, nonreuse or revocation.

A complete result means that traversal finished under the declared pointer/root
model. Its unmarked objects are **conservative leak candidates**, not precise
faulting instructions. No allocation is freed by the detector.

## Build and run

From the checkout root, use the existing environment and patched QEMU build:

```sh
source fastdyn-env/bin/activate
source setup.sh --build-qemu
git clone --branch V11.1.0 --depth 1 https://github.com/FreeRTOS/FreeRTOS-Kernel.git /tmp/fastsan-kernel
git -C /tmp/fastsan-kernel checkout --detach dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel
fastdyn run -c configs/leak_sanitizer/left.toml -o /tmp/leak-left
fastdyn run -c configs/leak_sanitizer/right.toml -o /tmp/leak-right
```

GNU Arm Embedded GCC, Python dependencies from setup, Linux Unix-domain sockets,
and the QEMU capture dependency are required. Generated firmware, caches, snapshots
and logs belong in ignored/output directories. The [generic dependency review
request](reviews/ImmutableCapture.md) describes the public contracts. Setup applies
the capture patch after the existing heap patches; it does not change the public
submodule pin.

Both examples use the real FreeRTOS STM32F429 queue workload and its actual
`pvPortMalloc`/`vPortFree` entry points. Indirect calls reach the same allocator
replacement. The original allocator is bypassed. No independent allocator
observer, ObjectSan callbacks, or second lifetime registry is enabled.
The workload performs 64 queue create/send/receive/delete operations from two LED
tasks and reaches two `vTaskDelay` boundaries. It exercises 70 allocations and 64
frees, retaining the three task stacks and three task control blocks. At the first
boundary the other task can still own a queue; that object is legitimately rooted.

## Supported profile

`freertos_queue_v1` is a specific CPU-only, single-vCPU, 32-bit little-endian
Cortex-M3/M4 FreeRTOS profile, validated on the supplied Cortex-M4 workload.
It requires direct physical guest pointers, the classic GPIO/clock model, no DMA,
no externally retained guest pointers, no external memory writers, and no TLS,
static tasks, task deletion/suspension, secure-state switching or heap execution.
The firmware vector, writable image ranges and scheduler layouts are checked.
Unknown companion plugins and incompatible execution modes are rejected.
This profile is an explicit target contract, not automatic discovery of every
possible reference held by arbitrary firmware or custom devices.

| State | Captured roots and validation |
| --- | --- |
| Current CPU | All named architectural registers, including full-width FP state; every read checked. |
| Tasks | Ready, both delayed and pending-ready lists traversed using DWARF offsets; unique TCB count must equal `uxCurrentNumberOfTasks`. |
| Task stacks | TCB and stack owners explicitly retained; complete requested stack allocations scanned. Current PSP and saved stack tops checked against owners. |
| Exceptions | MSP through the initial vector stack top, plus saved exception/FP frames in task stacks. Bounds must fit known SRAM above globals. |
| Globals | Writable allocated ELF sections; `ucHeap` carved out. Scheduler roots remain included. Original heap bookkeeping is unused because its allocator is bypassed. |
| Devices | Explicit empty provider for the validated GPIO/clock-only workload. DMA/host-pointer integrations need a real provider and writer barrier. |
| Pointer model | Direct guest-width values, every byte offset, interior and exact one-past pointers. No arbitrary tag masking or host pointers. |

Full stack scanning can retain allocations through stale stack bytes, including
bytes below the active SP when a stack owner is traversed. Integers, padding and
uninitialized bytes resembling pointers can also hide leaks. Unsupported encodings
or missing roots could cause false candidates; known missing coverage produces an
incomplete result. The detector does not clear stacks or modify firmware bytes to
improve its apparent precision.

Only positive `pvPortMalloc` and `vPortFree` semantics are claimed. The shared
allocator handles failed capacity as resource exhaustion, zero-size allocation as
NULL, `free(NULL)`, and rejects invalid frees. `calloc`, `realloc`, C++ allocators,
custom pools and output-pointer APIs are unsupported by this profile. Managed
allocation coverage is at the FreeRTOS allocator layer, including queue/task
clients; queue substructures are not duplicate ledger objects.

## Capture, identity and worker lifetime

The allocator starts at reset. Leak capture activates at scheduler entry and
subscribes to the allocator harness's completed-operation boundary. It sees each
committed allocation transition; there is no pending allocator call to race.
A boundary is reached before any teardown and after the current queue batch. It
is not an all-task-idle assertion: other pending work remains rooted.

The generic capture API requires synchronized architectural state and acquires
BQL synchronously on the only vCPU. SRAM, sparse live payloads, registers, task
state and ledger therefore represent one safe point for this profile. MMIO is
never read to discover roots. Every copy is checked. Guards, retired payloads,
unused slots and page padding are never captured as program roots.

The producer reserves one of two snapshot slots before acquiring BQL. One worker
process starts during host preparation and acknowledges readiness before guest
launch. A slot remains owned until its result acknowledgement, covering capture,
transport, queueing and analysis. A third checkpoint blocks outside BQL. No worker
is forked from QEMU. Socket I/O has deadlines and uses no borrowed guest pointers.
The worker receives immutable binary bytes and cannot query live emulator state.

There are exactly two logical snapshots in flight. Each has the configured byte
limit. QEMU reserves two buffers; the transport and Python decoder make additional
bounded copies of those same snapshots. The limits are not a claim that total RSS
equals two times the snapshot limit. The scanner separately bounds traversal bytes
and index size; timeouts, malformed input, worker loss and missing providers remain
explicit failures. Queue waiting, copying, transport and final drain are measured.

Each snapshot carries a random execution-instance namespace, generation, checkpoint
sequence, allocation IDs and origin boundary intervals. The only supported reset
is a fresh process. A new process may reuse addresses but has a new namespace.
No allocation exists in the fresh starting state, so `starting_state_member` is
false. Allocations before the first boundary have origin interval zero; this is
not a boot-time exemption. Delayed results cannot modify a later execution.
Snapshots stay stable after live payloads change or their allocations are freed.

Normal completion drains every requested checkpoint before the harness succeeds.
Reports retain the original instance, input and checkpoint. A candidate does not
terminate an unrelated later operation. Missing captures, crashes or analysis
failures make the campaign incomplete. An optional CI consumer can fail a campaign
on nonempty candidates. `capture_only` is an explicitly incomplete diagnostic,
never a leak-clean result.

## Snapshot and traversal

Wire version 1 uses explicit little-endian length fields, independently recording
the guest pointer width/endianness. It has an 88-byte header and length-delimited
object, root, named-register, provider-status and immutable run-manifest records.
There are no native structs, host addresses or base64 memory dumps. Payloads contain
only requested bytes. Failed capture discards partial records and emits an
incomplete snapshot. Metadata JSON is small configuration metadata, not the memory
transport. Finding snapshots are written by the worker after the capture barrier.

The scanner uses a page-to-object index with per-page candidate lists for ordinary
packed heaps, plus an exact-end index. Every candidate is checked against requested
extents. It retains both objects when an address is one object's
end and another's base. Zero-size non-NULL tokens can match their recorded base.
Roots seed traversal; newly reached objects enter a work queue and are scanned
once. Unreachable objects never seed it, so disconnected cycles are candidates.
Freed objects and allocator metadata cannot root anything. Contiguous root segments
are merged for candidates crossing record boundaries; gaps are never bridged.
The synchronous mode and asynchronous worker call the same scanner.

This follows established [LeakSanitizer reachability](https://github.com/google/sanitizers/wiki/AddressSanitizerLeakSanitizerDesignDocument)
and [kmemleak](https://www.kernel.org/doc/html/latest/dev-tools/kmemleak.html)
principles. Page isolation resolves ownership but is not a leak test by itself.

## Configuration and artifacts

Add this table beside an enabled, compatible heap sanitizer:

```toml
[CPU.cpu0.plugins.leak_sanitizer]
enabled = true
root_profile = "freertos_queue_v1"
checkpoint = "heap_boundary"
analysis_mode = "async"          # async, sync, or diagnostic capture_only
worker_count = 1
snapshot_slots = 2
queue_policy = "block"
pointer_scan_stride = 1
retain_one_past = true
snapshot_bytes = 1048576         # per logical slot; 1 KiB .. 64 MiB
scan_bytes = 4194304             # traversal/index budget
worker_timeout_seconds = 30
save_finding_snapshots = true
save_all_snapshots = false       # optional reproduction samples
# worker_cpu = 4                # optional Linux CPU affinity
```

Unsupported fixed values and unknown settings are rejected. Configuration help is
registered through the normal run-preprocessor API. The default is disabled.
Left and right workers have independent ledgers, socket names, artifacts and
writable caches. The existing paired runner can use these example configurations;
it remains a process-based pilot, not shared mutable VM state.

`run-artifacts/leak_sanitizer/` contains the manifest, capture metrics, pause samples,
worker summary and `results.jsonl`. Each result separates status/provider coverage
from candidates and includes firmware/configuration identity, source revisions,
placement, generation, input, checkpoint and allocation origin/site. Finding
snapshots have instance/generation/checkpoint filenames and SHA-256 hashes.
Worker summaries deduplicate allocation identities and group them by allocation
site; repeated checkpoints do not add the same object's bytes repeatedly.
Requested candidate bytes are separate from guarded spans and snapshot memory.

Replay a saved snapshot without FastDyn or QEMU:

```sh
python virtuals/leak_sanitizer/host/scanner.py /path/to/finding.fdleak
```

## Correctness and detection reproduction

```sh
python -m pytest -q tests/unit
python tests/integration/leak_sanitizer/check.py /tmp/leak-checks --kernel /tmp/fastsan-kernel
python tests/integration/heap_sanitizer/check.py /tmp/heap-regression
python tests/integration/heap_sanitizer/check.py /tmp/bin-regression --preallocate
fastdyn -q run -c configs/minimal.toml
```

The scanner tests cover rooted chains/cycles, disconnected cycles, interior/end/
unaligned pointers, 32/64-bit little/big endian, zero tokens, shared endpoints,
root owners, contiguous/split roots, conservative integer retention, invalid wire
lengths/extents, incomplete providers/bytes/budgets and immutable reset identities.
Native transport tests force two-slot saturation and peer failure. SDK tests verify
composable subscribers. The real integration checks both placements with cold and
reused supercache files, retained task objects, introduced leaks, offline identity
agreement and intentionally incomplete captures.

The introduced case adds two abandoned 24-byte allocations in the real queue path.
It is a detection fixture, not a discovered vulnerability or the performance corpus:

```sh
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel /tmp/leak.elf introduced-leak
```

Ordinary memory access stays unchanged structurally: the feature registers one
scheduler-entry callback and subscribes to existing completion boundaries. It
registers no memory, TB-translation, per-instruction trace, or pointer-propagation
callback. The QEMU dependency changes only plugin API implementations/exports;
TCG load/store generation, TLB fast paths and supercache code are unchanged.
Optimized paths remain enabled in integration and measurement; the existing heap
mapping invalidation behavior still applies.

## Measurements

See `benchmarks/leak_sanitizer/` for the driver, raw final measurements and findings.
The commands compare the same unmodified firmware and inputs:

```sh
python benchmarks/leak_sanitizer/measure.py /tmp/leak-measure-left --blocks 10 --vcpu-core 3 --worker-core 4
python benchmarks/leak_sanitizer/measure.py /tmp/leak-measure-right --blocks 10 --placement right --vcpu-core 3 --worker-core 4
```

A is ordinary FastDyn/original allocator. B is the same guarded allocator with
leak checks disabled. C captures/transports and discards without reachability.
D performs the same scan synchronously. E uses the asynchronous worker. B–E keep
the allocator/layout, two checkpoints, firmware and optimization settings fixed.
A–E all use one vCPU core. C–E additionally reserve one worker core. C is diagnostic;
its queue behavior cannot stand in for E. Whole-command time includes preparation,
worker startup, guest execution, final draining and cleanup. Interval time and
final drain are separate raw fields; do not omit the drain from a completion claim.

The [measured engineering report](../benchmarks/leak_sanitizer/README.md) contains
all A–E tables, variability, resource accounting, cache diagnostics and exact
commands. On the validated short workload, asynchronous completion adds 19–23%
in cold runs and 61–67% in warmed runs relative to the guarded baseline, including
final drain. Warm completion grows from roughly 1.31 ms to 2.11–2.19 ms. Whole-command
time increases 8–13%. Median capture pauses are about 20 µs. These are measured
prototype costs, not a negligible-overhead claim.

The delivery passes 402 unit tests, 14 real firmware integration executions,
34 heap and 38 prepared-bin regressions, and the ordinary minimal example.
Version-5 cache reuse is verified. Version-6 specialized artifacts, general RTOS
profiles, SMP, DMA-held roots, TLS, encoded pointers, partial snapshot reset and
original-allocator observation without the guarded allocator remain unsupported
or unvalidated. The capture implementation itself does not disable optimized
memory paths. A future optimization must retain complete root capture and final
worker draining when comparing runtime.
