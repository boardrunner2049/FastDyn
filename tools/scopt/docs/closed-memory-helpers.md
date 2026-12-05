# SuperCache memory-aware TB chaining

`--chain-memory-bl` can replace the final `helper_lookup_tb_ptr` in a supported TB that performs several guest reads and writes before a direct Thumb BL. The memory operations, miss handlers, exception return PCs and guest effects keep their original machine code. Both TLB hits and returning misses reach the same QEMU direct-link slot. A warmed slot executes one unconditional host jump into the full destination entry.

## SuperCache-level specialization

`--chain-memory-bl` prepares one immutable `MemorySpecialization` for the entire
input cache. It admits a **complete cold capture** only when the producer's
sticky execution history says that the MPU, watchpoints, breakpoints, guest GDB
server, single stepping and one-instruction mode were never active. Only a
single Cortex-M3/M4 vCPU with no record/replay mode is supported. Instruction
counting may be on or off; it is not a chaining requirement. Unsupported compilation flags anywhere in the cache reject the
optimization, including flags on TBs that would not otherwise be selected.

The `.scm` `EXECUTION_MODES` chunk (type 11) contains four little-endian u32s:
version 1, covered-feature mask, observed-feature mask and CPU-entry evidence.
Bits 0 through 6 mean MPU, watchpoint, breakpoint, GDB server, single step,
one-instruction mode and unsupported CPU/execution mode respectively. The
producer records activation events; disabling a feature does not clear its
history. CPU entry also checks initial/restored architectural state. A clean
END, zero capture/write errors, a cold RUN_INFO, and exact correspondence with
every public record are required. Missing, partial, merged, warm or legacy
history means **unknown**, never absent. Recapture those inputs.

Import stores the evidence in `snapshot.json` and the trusted compiler IR.
Preparation binds it to the cache's records, SnapshotId and runtime signature.
The global CPU model, layout, execution modes, ELF helper identities and board
compatibility are checked here, once. The existing plugin/device/memory-map
admission restrictions remain; this change does not authorize arbitrary boards
or callbacks. ELF binding authenticates the producer's read-only
`qemu_sc_memory_contract_v1` capability against the captured executable. It
does not compile, replace or inline a helper.

Published caches carry semantic feature bit `0x10` plus a single
`memory-specialization.json` receipt. The feature bit participates in cache
identity and is preserved by semantic and composed-cache writers. Writers
refuse conversions that would discard it. Older loaders reject the unknown
feature; the new loader makes its absence assumptions an execution contract.
Attempting activation stops with `supercache memory specialization violated`
before execution can continue under an incompatible assumption. Merely
observing a clean training run would not justify this assumption on replay.
Ordinary caches continue to support those features.

The QEMU dependency is separately reviewable in
[`qemu-memory-specialization.patch`](../patches/qemu-memory-specialization.patch).
It changes capture, loader admission and mode-transition hooks. It does not
change TCG helper implementations, translated memory accesses, their fault
return addresses or the normal direct-link invalidation paths. Interrupts,
MMIO/deadline replay and self-modifying-code invalidation remain enabled.
Host debuggers that modify QEMU internals are outside the contract.

## Local caller obligations

The site proof treats the excluded global features as unavailable. It checks
only the actual captured caller: which load/store executes, its width,
alignment, MMU index, address/addend and read/write tag; whether its helper can
return with I/O closed; the real call arguments, return address and rejoin;
and whether reaching the final BL establishes the expected PC, LR, execution
key and I/O state. Unknown callbacks, helpers or effects still reject a site.
A memory operation that faults or requests replay retains its original exit
and never reaches the new chain. Normal helper returns preserve the non-PC
key fields. The final jump enters the full successor entry, including its
instruction-budget and interrupt check.

This preserves the instruction bytes of memory accesses and their slow paths.
The global contract does **not** justify deleting site-specific checks for a
wrong store tag, truncated address, mismatched helper argument, altered fault
return PC, enabled I/O, or incorrect BL successor state.

## Reproduction and validation

The dependency was built and tested on this branch's pinned QEMU revision
`51ae96fed4afb2bfb05538c27c509d3d98c1c34f` in a separate worktree. The existing
submodule checkout was left intact. To reproduce from the FastDyn repository
root, using an isolated QEMU checkout and a fresh output directory:

```sh
git clone https://github.com/boardrunner2049/qemu.git ../qemu-memory-contract
git -C ../qemu-memory-contract checkout 51ae96fed4afb2bfb05538c27c509d3d98c1c34f
git -C ../qemu-memory-contract apply "$PWD/tools/scopt/patches/qemu-memory-specialization.patch"
mkdir ../qemu-memory-contract/build
(cd ../qemu-memory-contract/build && ../configure --target-list=arm-softmmu --enable-plugins --disable-docs && ninja qemu-system-arm)
python3 -m venv scopt-env
scopt-env/bin/pip install -e tools/hostsym -e 'tools/scopt[test]'
# Also install arm-none-eabi-binutils and GDB; QEMU must retain DWARF.
scopt-env/bin/python tools/scopt/tests/qemu/memory_specialization.py ../qemu-memory-contract/build/qemu-system-arm --out /tmp/memory-contract-test
(cd tools/scopt && ../../scopt-env/bin/python -m pytest tests/unit/test_memory_specialization.py tests/unit/test_memory_bl.py tests/unit/test_memory_bl_contract.py tests/unit/test_multi_bl.py tests/unit/test_scm_v1.py -q)
```

The regenerable Cortex-M4 fixture exercises a clean capture, publication and
warm replay, returning memory helpers, MMIO, RAM-code invalidation and SysTick.
It requests MPU activation only after warming the same chain; replay must
reject it. A separate cold run enables then disables the MPU and demonstrates
that its history still rejects specialization. GDB startup is also rejected.
Unit tests cover every history bit, missing/partial/warm/merged evidence,
foreign records, unsupported modes in an unselected TB, compiler-IR round trips
and preservation of the published requirement. Existing local corruption tests
continue to reject invalid memory templates and BL state.

These are correctness measurements. No new throughput or compiler-speed claim
is made. The prior `memory_bl.py` MPU/watchpoint fixture and the FP/spill results
below describe the older general return contract; they are not evidence that
those excluded modes are supported by this specialization. FP/spill build
identities retain their separate review requirements.

Validation on FastDyn `601989898efd412e3cc5994419598083e8ae3245` plus this change:
121 focused tests and 373 repository unit tests passed; `fastdyn run -c
configs/minimal.toml` completed normally. The new VM fixture published two
memory-call sites (one relocated), observed the specific memory caller's warm
link, and passed ordinary replay, sticky MPU-history rejection, late MPU
activation rejection and GDB rejection. Its output directory contains the
receipt, replay trace, rejection logs and `result.json`; these generated files
are not source deliverables. The older MPU fixture now verifies global
rejection. The broader scopt unit suite is not green: 31 unrelated failures
also reproduce on the unchanged branch, including stale producer-pin and
coverage-overlay tests. No real-firmware speed comparison was run for this
proof refactor.

## Preserving packed caller addresses

Use `--chain-memory-bl --preserve-memory-bl-layout` to keep a caller at its
original host address when the standard reset sequence would move the public
TB. The compiler first reuses the retired lookup pointer and pool alignment.
If necessary it repacks scalar helper pointers within the same source record.
Only the RIP displacements of verified slow-path calls change. Their call and
return addresses, guest fault addresses and search rows stay at their original
positions relative to the TB.

For tightly packed callers the normal reset and the expired icount branch can
share a 16-byte local dispatcher return. The original signed icount condition
selects the expired return. A cold unarmed link selects the ordinary return.
An armed transfer takes the same aligned unconditional jump as the standard
pass. When the original source has insufficient space, the compiler uses the
standard relocation. The optimization receipt records the number of unchanged
literal pools, repacked pools and shared icount exits under
`chain_memory_bl.stats.preserved_layouts`.

## Scalar floating-point helpers

`--chain-fp-bl` binds eight ordinary x86-64 SysV functions in the reviewed QEMU
executable with SHA-256 `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`.
The Cortex-M4 layout and board restrictions for scalar memory operations
apply. The table counts static store instructions after LLVM inlined the
reachable definitions.

| Native function | Status argument (zero-based) | Stores to its first two bytes | Helper-local stack stores |
|---|---:|---:|---:|
| `helper_vfp_adds` | 2 | 8 | 80 |
| `helper_vfp_subs` | 2 | 8 | 80 |
| `helper_vfp_muls` | 2 | 9 | 70 |
| `helper_vfp_divs` | 2 | 10 | 67 |
| `helper_vfp_sitos` | 1 | 1 | 0 |
| `helper_vfp_uitos` | 1 | 1 | 0 |
| `helper_vfp_tosizs` | 1 | 3 | 0 |
| `helper_vfp_touizs` | 1 | 3 | 0 |

The native GCC 13.3 rebuild reproduced the configured VFP object
(`d39349babd586db19087b3046af609c0f32c0195d2afb533be74585990d589ed`)
and softfloat object
(`35abbe141a8ddbc84e4e78197033b6c0d0bf7d1d6cf43e41294255049af2e464`).
Relinking these objects yielded the same executable hash. The write-footprint
check used Clang 20.1.2 bitcode from the same configured compilation rows
with the matching host ABI. This is source-level evidence and relies on the
native compiler preserving the C and inline-assembly semantics. Follow the
[LLVM footprint procedure](../../hostsym/README.md#llvm-function-write-footprints)
with the configured `target/arm/tcg/vfp_helper.c` and `fpu/softfloat.c` modules.

At each captured call, scopt checks the ELF function, load bias, recorded
helper binding, pooled address and guest instruction that owns the native
call. The last definition of the status register (RDX for arithmetic and
RSI for conversions) must compute the CPU base plus the exact
offset of `vfp.fp_status[0].float_exception_flags` (12,216 in this build).
A clobber, branch or alternate rejoin after this definition rejects the site.
On return, caller-saved general registers lose their known-value facts.
The helpers return their numeric results and accrue status normally.
The emitted warm jump adds no guard. Cortex-M4 fixtures exercise the four
arithmetic helpers and the four signed/unsigned integer conversions with two
returning memory helpers in each caller. They check a rounded floating-point
result, both signed and unsigned integer results, the inexact flag and the
original and chained interrupt traces.

The same binary contains 35 LLVM-generated arithmetic specializations. Rebuilding
them with the scopt Python helper specializer at `-O3` and LLVM 20.1.2 reproduced
every catalog object byte for byte (3 add, 7 subtract, 16 multiply, 9 divide).
The input bitcode SHA-256 was
`f9960c5353847cd7f3eedeeaa34575f6720558635f03be285e0b64c9e829fcfd`.
The [helper specialization guide](helper-specialization.md#inspect-individual-stages)
describes the object and manifest generation.
In each object, the single `R_X86_64_PLT32` tail relocation resolves inside
the linked QEMU to the same SoftFloat function as the ordinary helper.

Scopt verifies both linked wrappers during preparation. The generated code
must load the constant encoded by its symbol into EDI or ESI and jump to that
same audited entry. It must preserve the status pointer in RDX and the
original return address. The native caller then undergoes the ordinary status
pointer and ownership checks. To exercise this path, run
`python tools/scopt/tests/qemu/memory_bl.py --fp-specialized /path/to/qemu-system-arm`.
The fixture forces the constant 1.0 into the first division operand and checks
its captured helper symbol and native address, the guest results in both cache
replays, and an actual call into that executable entry from the armed caller.

The fused multiply-add helper in this QEMU calls dynamically linked `fmaf`.
The executable hash and configured LLVM modules do not identify the process's
resolved library entry. This helper retains its existing lookup.

### TCG temporary spill slots

`--chain-spill-bl` binds the reviewed Cortex-M4 executable, CPU layout and
the complete x86-64 dispatcher prologue in the capture. It verifies the six
saved registers, the 1,160-byte stack-frame reservation and its corresponding
exit. The reviewed TCG allocator reserves bytes 0–127 above RSP for outgoing
helper arguments and bytes 128–1,151 for TB temporaries. The remaining eight
bytes are alignment padding.

The compiler recognizes naturally aligned 32- and 64-bit general-register
stores and reloads inside the temporary area. Each reload needs an earlier
same-width write on every path reaching it. The proof accounts for each
returning soft-MMU path and accepts only the existing checked helper register
ABI. It rejects overlapping slots of different widths, unpaired slots, address
escapes, changes to RSP, unknown calls and implicit stack operations.

The spill and reload execute at their original instruction offsets. The only
new hot transfer is the same direct jump used by the selected public-call
pass. An interrupt, debugger stop, or fault can still leave before that jump.
QEMU recovers the guest state from the original instruction map and abandons
the TCG frame on a nonlocal exit. The next TB has a fresh temporary-allocation
lifetime. Public links retain the ordinary debugger, mapping and invalidation
rules. The pass is off by default.

The `--fp-spills` mode of `tests/qemu/memory_bl.py` captures a genuine
spill across a returning guest store. It checks the FP and memory values,
warmed public jump, dispatcher reset, MMIO, precise MPU fault, IRQ state,
guest write watchpoint and invalidation under the reviewed executable.

## Ordinary FreeRTOS captures without instruction counting

The reviewed scalar backend also admits the flat, single-vCPU Cortex-M3
Compute and Kernbench corpus profiles. Their complete configuration, plugin,
memory-map and empty-device-model identity tuples are bound in
`memory_bl_contract.py`. This does not admit an arbitrary FreeRTOS board.
The target's no-MPU behavior is the configured ground-truth assumption; clean
SuperCache history corroborates it and runtime activation remains guarded.
No guest debugger is configured. These are separate absence conditions.

Ordinary multi-instruction captures already close `can_do_io` before the first
guest instruction and reopen it before the last. Those bytes are preserved.
A tested exact-PC capture variant that opens I/O at entry can specialize that
entry store and restore it in the retired lookup tail when space permits.
Neither changes ordinary RAM access instructions. MMIO must retain QEMU's
normal I/O-recompile path; loading the memory contract in legacy sealed replay
is rejected. A closed-I/O non-returning access is not assumed to return.

PC-relative captures compute PC/LR from the known entry PC rather than always
storing literals. After the local memory/control-effect proof, a conservative
integer constant analysis verifies the actual final PC and LR. Unknown loads,
partial writes and calls invalidate the relevant constants. The analysis does
not assume that arbitrary guest RAM contains constants. Conditional paths
that need this fallback remain unsupported.

Regenerate the additional integration fixture with:

```sh
fastdyn-env/bin/python tools/scopt/tests/qemu/memory_specialization.py "$QEMU" \
  --out /tmp/scopt-memory-ordinary --cpu cortex-m3 --no-icount --ordinary
```

It verifies the emitted source TB's warm link, data results, sticky MPU history,
late MPU activation, and guest-debugger rejection. Firmware performance uses
the separately built FreeRTOS corpus, not this fixture.

Trusted v7 regions can route a terminal memory caller to its recoverable public implementation with `--chain-private-memory-bl`. The placement proof, FreeRTOS coverage audit and Cortex-M3 replay are documented in [Private memory-call chaining](private-memory-frontier.md).
