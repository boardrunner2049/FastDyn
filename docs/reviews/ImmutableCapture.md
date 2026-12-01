# Generic runtime dependency: capture barriers and composable boundaries

This is the separate core-maintainer review request required by
`CodingConventions.md` §1.2. The dependency contains no leak traversal, allocator
policy, root profiles, or frontend feature dispatch. Review it independently of
`virtuals/leak_sanitizer/`.

The starting checkout was FastDyn `d19e85d80d195defaa62801ad74c2aeef64292d8`
and QEMU `8307342f8254cc7314d42147522ed5fbe4e3e1dc`, on `FastSan`. FastDyn's
index pins public QEMU `957530a`; its ordered setup patches reproduce the newer
QEMU tree. The only initial parent-tree difference was that submodule checkout;
QEMU also had a generated, untracked `subprojects/.wraplock`. Neither is a source
change to discard or commit as an artifact.

## Capture contract

`qemu_plugin_get_capture_api()` discovers version 1. FastDyn exposes it through
`virtual_capture_api(ctx)`; user-mode QEMU returns NULL.

* `begin()` requires the current and only vCPU, rejects nested capture, and
  synchronously acquires BQL if the caller does not already own it. Call only
  from an execution callback with architectural registers synchronized, such as
  a FastDyn instruction rule using `QEMU_PLUGIN_CB_RW_REGS`.
* The caller must exclude RAM writers outside BQL and declare a flat physical
  address model. This is not a general device quiescence or multi-vCPU API.
* `read_ram(address, buffer, length)` resolves the physical address space,
  including sparse RAM windows, copies only ordinary RAM, checks lengths and
  overflow, and rejects MMIO/guards. It does not invoke debug-memory or device
  callbacks. Failed reads invalidate a capture; callers must discard partial
  copies. The capability does not make executable RAM a leak-detector root.
* `registers(callback, opaque)` supplies each named architectural GDB register
  with its actual byte width. It checks every read. No 32-bit truncation of
  floating point or wider state is allowed.
* `end()` releases only the BQL acquisition owned by this capture. Copied buffers
  belong to the caller; this API creates no aliases or mappings.

Acquiring BQL is the acknowledged boundary for BQL-owned device/timer writers;
a VM stop request is not used. Caller-owned allocation transitions cannot run
concurrently on the sole stopped vCPU. This API is deliberately unavailable as
a claim of safety for external DMA threads, external memory backends or SMP.
There are no changes to TCG load/store generation, TLB lookup, sparse permissions,
revocation, supercache invalidation or device fallback dispatch.

## Boundary contract

`virtual_subscribe_boundary(ctx, source, callback, opaque)` adds a subscription;
it does not replace existing consumers. Register before the source starts
publishing, on the initialization/execution thread. The process owns subscriptions
until teardown. `virtual_publish_boundary(event)` calls all matching subscribers
in registration order and aggregates errors. Events and their input bytes are
borrowed only for the callback. Consumers must copy them before asynchronous use.
The API has no implicit memory-consistency guarantee: the source defines its safe
point and subscribers needing RAM must use the capture API.

Fuzzer `completed` occurs for a consumed message before deactivation and before
any subsequent restore. The initial baseline is skipped. `before_reset` and
`reset` bracket restoration; reset increments generation. Input bytes accompany
only `completed`, avoiding stale references after backend ownership changes.
The existing device sync and restore callbacks still run. Sequence numbers are
monotonic across input activation. A failed boundary aborts the consuming harness
path. This lifecycle addition does not validate the fuzzer's existing snapshot
format for asynchronous capture; the first leak profile rejects fuzzing/reset.

`RunContext.plugins` is a read-only-by-contract snapshot of companion tables for
validating feature dependencies. Each plugin still owns and interprets its own
settings. It allows a dependent feature to reject incompatible allocator or
execution configuration without a frontend dispatch branch.

## Rule discovery and setup resource lifetime

During post-device initialization, native plugins can call
`virtual_callback_configured(ctx, callback)` to determine whether any parsed
execution rule uses that callback. The core compares function pointers under
the rule-registration lock. A plugin can establish its transport before the
first guest instruction and leave it unopened when its rules are absent.

A run preprocessor transfers ownership of its resources by returning cleanup
callbacks in `RunPrepareResult`. Preparation registers each returned callback
on an `ExitStack` before validating artifacts or resolving native libraries.
After successful preparation, the runner owns those callbacks through device
routing, launch and execution. Both setup rollback and run teardown invoke
cleanups in reverse order, even when one raises. The shared analysis session
pool closes after plugin resources. A preprocessor that raises before returning
is responsible for releasing resources it acquired locally.

## Validation and reproduction

The QEMU system build and native FastDyn build pass. The native SDK loader harness
checks two boundary subscribers, including delivery to the second after the first
returns an error. The ordered patch setup tests cover upgrades and idempotence.
The leak integration exercises full register capture, ordinary SRAM and sparse
payload reads in both placements; incomplete reads/budgets cannot become clean
results. The ordinary FreeRTOS example and heap revocation regressions remain
required delivery checks. The fuzzer lifecycle placement is source-audited; a
full fuzz campaign is outside the first supported leak profile.

The CI step runs the same FreeRTOS integration locally available with
`bash tests/integration/run_leak_sanitizer_smoke.sh /tmp/leak-ci` in the active
FastDyn environment. Supply a fresh output directory. An optional second
argument selects an existing pinned kernel checkout for offline use. The
runner builds the baseline and deliberately leaking firmware from source.

Apply `patches/qemu-fastdyn-capture.patch` after prepared spans; `setup.sh` does so.
The new header and export follow QEMU's existing plugin export generation.

## Translation-cache artifact dependency

A second generic dependency adds `RunPrepareResult.cache_artifacts`. Its default
`None` preserves hashing every artifact. An explicit subset identifies the files
whose content can affect translated code; omitted files remain normal SDK-owned
artifacts. The frontend validates the subset and still fingerprints configuration,
firmware, native libraries, generated virtual rules and device configuration.

Runtime-only files may be excluded only when their bytes are read at execution
time and cannot change translation. Both sanitizer plans/manifests meet that
contract: their callbacks are generated from the separately fingerprinted virtual
rules and read plans through the SDK during execution. Fresh diagnostic identities
and worker socket names must not invalidate otherwise reusable code. This change
was motivated by observed cache misses, and is validated with actual persisted
cache loading plus repeated warm UAF/leak checks. It does not bypass QEMU's runtime
signature, TLB or mapping invalidation checks.

## Machine state available to preprocessing

A run preprocessor can inspect the effective memory banks, including their base,
size, kind, backend and sharing flag, and the enabled device models and initial
vector. These fields come from the machine passed to QEMU and include parser
defaults and programmatic adjustments. The runner exposes a `host_processes`
capability while configured helper processes are active. Other capabilities
identify host endpoints, debugger or semihosting access, device configuration,
property overrides, additional boot media and user instruction rules.
A consumer can use these facts to admit the machine profiles its capture barrier
supports. The trusted host still owns the emulator, native libraries and monitor.

On Linux this fork implements `memory-backend-ram,share=on` via a shared
descriptor when available. The queue capture profile therefore selects
`memory-backend-ram,share=off` explicitly. An anonymous backend name alone
does not establish a private backing.
