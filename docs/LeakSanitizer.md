# Asynchronous heap leak sanitizer

`leak_sanitizer` reports live allocations that it cannot reach from the guest's
roots at the end of a firmware operation. A separate Linux process analyzes an
immutable snapshot while the guest continues. The vCPU copies the snapshot and
sends it at the boundary. A third outstanding checkpoint waits for a snapshot
slot, and the harness waits for the last scan before reporting success.

The release profile covers the supplied Cortex-M4 FreeRTOS queue firmware with
the guarded heap. The allocator's host ledger supplies allocation identities,
sizes, sites and lifetimes in both placements. Ordinary translated guest loads
and stores execute without leak callbacks. A completed scan can contain leak
candidates. Conservative retention can hide a semantic leak.

## Build and run

From the checkout root on Linux, install the project's usual build prerequisites
and the GNU Arm Embedded toolchain. Build the QEMU capture dependency and the
firmware with its DWARF information.

```sh
source setup.sh --build-qemu
source fastdyn-env/bin/activate
git clone --branch V11.1.0 --depth 1 https://github.com/FreeRTOS/FreeRTOS-Kernel.git /tmp/fastsan-kernel
git -C /tmp/fastsan-kernel checkout --detach dbf70559b27d39c1fdb68dfb9a32140b6a6777a0
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel
fastdyn run -c configs/leak_sanitizer/left.toml -o /tmp/leak-left
fastdyn run -c configs/leak_sanitizer/right.toml -o /tmp/leak-right
```

Each process handles one placement and has its own mutable state. The workload
runs 64 FreeRTOS queue create/send/receive/delete operations from two LED tasks
and reaches two `vTaskDelay` boundaries. It makes 70 allocations and 64 frees
through `pvPortMalloc` and `vPortFree`. Both entry points are replaced before
use. The six objects live at the final checkpoint are the three task control
blocks and their stacks. An operation still in progress on another task can
legitimately keep a queue reachable at the first boundary.

## Admission and roots

The `freertos_queue_v1` profile requires a single `cortex-m4` CPU with the
validated floating-point register set, direct little-endian 32-bit pointers, and
the `cortexm` machine. The reset vector is at `0x08000000`. The main memory bank
is 192 KiB of private anonymous SRAM starting at `0x20000000`. Configure
`backend = "ram"` and `share = false`. The approved device window is
`0x40000000..0x5fffffff` using the classic peripheral model. Machine admission
rejects shared or file-backed SRAM, extra banks, external device connections
and unverified writer or execution capabilities before starting the worker or
guest. Examples include attached host services, user instruction overrides,
and debugging configurations.

The firmware's globals, scheduler list addresses and member offsets come from
ELF/DWARF. Its contract requires an audited queue workload using dynamic tasks,
the declared allocator entry points, CPU-only buffers, no TLS and direct guest
references. Supporting another image, allocator, RTOS, device-held reference
or pointer representation requires a corresponding profile and validation.
The recorded SHA-256 identifies the binary used for a particular result.
Admission checks the machine and layout. Operators must verify that a deployed
image matches the reviewed firmware build and its root assumptions.

| Root source | Evidence required for a completed production scan |
| --- | --- |
| Current CPU | Exactly the validated 40 Cortex-M4F descriptors with their expected names, provider and widths, including all sixteen 64-bit FP registers. |
| Globals | All writable static ranges declared by preflight, after carving the original heap storage `ucHeap` out of the broad roots. The scheduler's globals remain roots. |
| Running and suspended tasks | Ready, both delayed, and pending-ready lists. The worker reconstructs the task set from copied RAM, checks the current task and task count, and reconciles its TCB and stack owners with the supplied roots. PSP and saved stack tops must lie inside the appropriate allocations. |
| Interrupt state | The complete range from MSP to initial stack top, plus saved exception frames in task stacks. |
| Devices | An explicit provider accounts for zero device-held references on this CPU-only GPIO/clock profile. DMA devices and host services retaining buffers are outside this profile. |

The allocator tracks all successful positive-size allocations through its
declared layer, treats `free(NULL)` as a no-op, and returns NULL for a zero-size
request. Arena or history exhaustion ends the execution. This profile does not
cover `realloc`, `calloc`, C++ allocation, custom pools or output-pointer APIs.

## Runtime and snapshot contract

Host preparation validates the machine and the firmware layout, creates the
worker, and waits for it to open the result stream and acknowledge readiness.
Native initialization prepares the two buffers, reads the plan and connects to
the worker during QEMU device setup. Scheduler entry checks activation. The heap
ledger starts at reset, so this sequence preserves the origins of earlier
allocations. Each instance runs in a fresh emulator process with generation 1.
Boot allocations receive the same reachability treatment as later allocations.

At a completed operation, the producer reserves one of the two slots before the
capture barrier. The sole vCPU has committed architectural registers and
synchronously acquires the QEMU big lock (BQL). In this profile, the lock and
the restrictions on other writers give RAM, registers, task state and the host
ledger the same capture instant. The producer uses checked RAM reads for root
ranges and the requested bytes of each live allocation. Guards, retired
allocations and page padding stay outside the snapshots.

The producer releases the capture barrier before sending the frame. The worker
retains only owned bytes and processes checkpoints in FIFO order. The producer
reuses a slot after its acknowledgement. Both peers check Linux Unix-socket
credentials for the current account. If the launcher exits unexpectedly, Linux
signals the worker. Run jobs and store evidence under a trusted OS account.

For unattended jobs, use a fresh output directory and a supervisor that stops
the whole process group or cgroup on cancellation. A foreground Ctrl-C preserves
completed checkpoint rows and marks unfinished coverage. Killing the launcher
with SIGKILL prevents it from writing a terminal manifest. A stalled emulator
can survive that signal when it is sent to the launcher alone. Treat a missing
or pending manifest as an unsuccessful run.

Firmware may take an arbitrary time between checkpoints. The idle worker starts
its frame deadline upon receipt of the first header byte. Incomplete frames,
failed acknowledgements, scan resource exhaustion and failed final draining
prevent complete coverage. The frame/ack timeout, traversal budget, and per-slot
byte budget bound different resources. Actual RSS also includes the worker,
socket buffers, decoded objects and indexes.

Wire version **2** has an 88-byte header, checked lengths, explicit little-endian
integer fields and a separate guest pointer model. Records contain allocation
metadata and payloads, root descriptors, named register bytes, provider statuses,
a copy of the launch manifest and independent allocation-ledger totals. The worker
checks the launch manifest against its own copy. It reconciles object IDs, object
count and requested payload bytes against allocation count, free count and live
bytes from the authoritative ledger.

The worker validates actual provider evidence before reachability analysis. It
starts from explicit roots and root owners, then scans the requested payload of
each reachable allocation once. Every byte offset can hold a candidate pointer.
The page index and exact-end index retain objects for base, interior and one-past
pointers. A value that is both an end and another object's base retains both.
Disconnected cycles remain candidates. The generic scanner also handles zero-size
tokens and packed heaps. Full stack owners are scanned, including inactive bytes
which may retain other objects. Integers, stale stack words and uninitialized
data can all resemble pointers and hide leaks.

The reachability algorithm follows established conservative leak detection.
[LeakSanitizer design](https://github.com/google/sanitizers/wiki/AddressSanitizerLeakSanitizerDesignDocument) · [Linux kmemleak](https://www.kernel.org/doc/html/latest/dev-tools/kmemleak.html)

## Configuration

Enable the plugin beside the compatible guarded allocator table. The examples
include the full machine and allocator settings.

```toml
[CPU.cpu0.plugins.leak_sanitizer]
enabled = true
root_profile = "freertos_queue_v1"
checkpoint = "heap_boundary"
analysis_mode = "async"          # async, sync or diagnostic capture_only
worker_count = 1
snapshot_slots = 2
queue_policy = "block"
pointer_scan_stride = 1
retain_one_past = true
snapshot_bytes = 1048576         # per slot, 1 KiB through 64 MiB
scan_bytes = 4194304             # traversal/index budget, 1 KiB through 512 MiB
worker_timeout_seconds = 30     # 1 through 300 seconds
save_finding_snapshots = true
save_all_snapshots = false
# worker_cpu = 4                # optional Linux CPU affinity
```

The plugin defaults to disabled. The table accepts the fixed worker count, slot
count, blocking queue policy and pointer rules shown above. `sync` uses the same
worker and scanner and waits after each capture. `capture_only` is a performance
control that skips reachability analysis. Its successful diagnostic exit produces
`diagnostic_complete = true` with incomplete analysis status.

## Results, replay and CI

Evidence is under `run-artifacts/leak_sanitizer/`. The worker writes one
`results.jsonl` row per processed checkpoint with instance, generation, sequence,
input, firmware hash, configuration hash, root model, coverage and findings.
The configuration hash covers the heap and leak plugin tables. Each candidate
carries its requested size, mapped span, allocation site and stable ID. The
worker summary deduplicates identity across checkpoints and groups by site.

The final manifest reconciles ordered checkpoint rows and their identity fields,
worker exit and drain evidence, producer acknowledgement/failure counts, total
transferred bytes, and the filenames, lengths and SHA-256 digests of required
snapshot files. Missing
evidence, a disconnected or timed-out worker, or an interrupted guest prevents a
completed campaign. Check `status`, `checkpoint_counts`, `missing_checkpoints`,
`evidence_errors` and `worker_error` in the final manifest. A pending manifest
after a killed run cannot establish clean coverage.

CI can fail on either incomplete coverage or a conservative candidate. For a
single placement, require a successful command and inspect the final manifest.
Run the same policy independently for the other required placement.

```sh
set -eu
run_dir=$(mktemp -d)
fastdyn -q run -c configs/leak_sanitizer/left.toml -o "$run_dir"
python - "$run_dir/run-artifacts/leak_sanitizer/manifest.json" <<'PY'
import json, sys
from pathlib import Path
report = json.loads(Path(sys.argv[1]).read_text())
if report.get('status') != 'completed':
    sys.exit('incomplete leak coverage')
count = report['worker']['unique_candidate_objects']
if count:
    sys.exit(f'{count} conservative leak candidates')
PY
```

Finding snapshots are published atomically with owner-only file permissions.
The associated row contains `snapshot` and `snapshot_sha256`. Store the report
in access-controlled or signed CI artifacts together with the manifest, firmware
identity and snapshot. To verify a snapshot against that trusted report and
repeat the scan locally, use its exact filename and digest.

```sh
python virtuals/leak_sanitizer/host/scanner.py "$snapshot_path" --sha256 "$snapshot_sha256"
```

Replay exits zero when traversal completes, including when it finds candidates.
A digest mismatch, malformed wire record or missing required state yields
incomplete coverage and a nonzero exit. A digest obtained from a trusted report
binds it to the saved bytes. A digest stored alongside a file under the same
writable account has the same trust boundary as that file. Replay structurally
decodes older version 1 captures and marks their evidence incomplete because
they lack independent ledger totals.

## Verification and measurement

```sh
python -m pytest -q tests/unit
setarch "$(uname -m)" -R python tests/integration/leak_sanitizer/check.py /tmp/leak-checks --kernel /tmp/fastsan-kernel
setarch "$(uname -m)" -R python tests/integration/heap_sanitizer/check.py /tmp/heap-regression
setarch "$(uname -m)" -R python tests/integration/heap_sanitizer/check.py /tmp/bin-regression --preallocate
fastdyn -q run -c configs/minimal.toml
```

The leak integration runs both placements on the baseline, an introduced leak,
preallocated guarded bins and deliberate capture exhaustion. It checks saved
snapshot replay, task retention and distinct execution identities. The replay
regression removes required evidence from a real snapshot and corrects the header
counts and lengths. The omitted CPU/FP registers, global ranges, task/IRQ roots
and ledger evidence must still prevent completion. Producer, worker and campaign
tests exercise backpressure, idle periods, partial frames, peer failures and
inconsistent completion reports.

The introduced case deliberately abandons two 24-byte allocations from the queue
deletion path. Generate it separately from the performance corpus.

```sh
bash tests/integration/heap_sanitizer/build-queue.sh /tmp/fastsan-kernel /tmp/introduced-leak.elf introduced-leak
```

The A–E driver measures the original allocator (A), guarded heap alone (B),
capture and transport (C), synchronous traversal (D), and asynchronous traversal
(E). Compare E with B for incremental leak cost, and include the final drain for
an input with a completed result. Use a separate worker core and collect both
cold and warm samples. The raw data records host and build identities.

```sh
setarch "$(uname -m)" -R python benchmarks/leak_sanitizer/measure.py /tmp/leak-measure-left --blocks 10 --vcpu-core 3 --worker-core 4
setarch "$(uname -m)" -R python benchmarks/leak_sanitizer/measure.py /tmp/leak-measure-right --blocks 10 --placement right --vcpu-core 3 --worker-core 4
```

For current measurements, see the release benchmark report.
[Release measurements and commands](../benchmarks/leak_sanitizer/hardening/README.md)

Historical measurements at FastDyn `eeeff85` used wire version 1. In those runs
the guarded baseline's warm interval was 1.31 ms. Asynchronous firmware execution
took 1.44–1.52 ms and completion including final drain took 2.11–2.19 ms.
The release changes the producer setup, transport and evidence checks, so use
release-specific samples when evaluating current performance. The historical
data includes 10 cold and 9 measured warm repetitions per mode and placement,
plus priming runs. Version-5 supercache reuse was verified in that experiment.
[Historical measurements and commands](../benchmarks/leak_sanitizer/README.md)
