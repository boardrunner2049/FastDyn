# Cortex-M4 scalar memory helpers before a direct Thumb call

`--chain-memory-bl` can replace the final `helper_lookup_tb_ptr` in an icount TB that performs several guest reads and writes before a direct Thumb BL. The memory operations, miss handlers, exception return PCs and guest effects keep their original machine code. Both TLB hits and returning misses reach the same QEMU direct-link slot. A warmed slot executes one unconditional host jump into the full destination entry.

## Scope and admission

The release compiler authenticates the x86-64 QEMU ELF by SHA-256, the captured Cortex-M4 environment layout, and the original lookup helper's ELF load bias. It resolves only the eleven scalar TCG soft-MMU load and store entry points listed in `memory_bl_contract.py`. It also binds the captured ArduCopter machine configuration, memory map, device model, plugin and instrumentation. The reviewed configurations differ only in the QEMU path and monitor port. A build, board or plugin change requires a fresh review. Normal packaged `scopt deploy` recomputes the bundle and runtime identity before copying the cache. The ArduCopter task runner verifies its replay config, native plugin and bundle before selecting a broad-chain artifact.

The VM fixture launches its own single-core, plugin-free Cortex-M4. It uses the reviewed ELF helper bindings and the same native proof and emitter as production. The earlier QEMU with ELF digest beginning `b90a3615` is admitted only in this controlled test. Release compilation requires the build beginning `5829863d`, whose cold linker scans the memory dispatch actually used by the vCPU. The QEMU loader binds executable mappings and the direct-link mode in the cache signature.

## Native caller obligations

For each load/store, scopt matches the captured icount store that closes I/O, tagged x86 read or write TLB lookup, width, alignment, context and host addend, miss branch, captured call target, SysV arguments, return address and return jump. This check covers every memory operation up to the BL. An unrecognized operation, helper, callback, PC-writing virtual, unsupported call suffix or incomplete capture makes the site ineligible. A direct jump can only target a public entry with the appropriate guest state. The guest icount prelude and the PC/LR writes for the BL remain present.

## Return effects in QEMU

The following source paths are relative to the pinned QEMU submodule.

| Path | What a successful scalar helper can do |
| --- | --- |
| `accel/tcg/translator.c`, `accel/tcg/ldst_common.c.inc` | Icount translation sets `can_do_io` to zero before non-final instructions and opens it for the last instruction. The TCG scalar helper entry points use the base soft-MMU access functions. Other CPU access wrappers can invoke plugin memory callbacks and are outside the admitted ABI. |
| `target/arm/tcg/tlb_helper.c`, `target/arm/ptw.c`, `accel/tcg/cputlb.c` | Cortex-M4's PMSA checks access permissions against the MPU. An ordinary RAM/ROM read or write can fill or update the TLB, transfer data, handle page splits and clear dirty-page bookkeeping. The host data transfer and successful MPU walk preserve the non-PC ARM translation key and `can_do_io=0`. An MPU or alignment fault restores the guest instruction state and exits. Writes to a discard-write mapping have no guest write effect. |
| `system/physmem.c`, `accel/tcg/cpu-exec.c` | A system address-space translation can call an IOMMU before the usual MMIO gate. Direct BL installation requires a single Cortex-M4, a unique ROM and an IOMMU-free FlatView. The corrected linker obtains that view from the active vCPU dispatch. A published AddressSpace can already reference a different map while `tcg_commit_cpu` is queued. Installing the new CPU dispatch flushes the TLB and retires live firmware links before guest execution resumes. This check runs when establishing the mapping. |
| `accel/tcg/cputlb.c`, `accel/tcg/translate-all.c` | An access delegated to a device goes through `io_prepare`. With I/O closed, `cpu_io_recompile` rewinds to the guest instruction, records the one-shot `CF_MEMI_ONLY\|CF_NOIRQ` translation and exits before calling the device. The retranslated access can perform the MMIO effect. Its exceptional path never reaches the original caller's direct slot. |
| `accel/tcg/watchpoint.c`, `target/arm/debug_helper.c` | Missed data watchpoints and rejected ARM debug predicates leave the translation key intact. A matching watchpoint exits or requests a one-instruction replacement before the effect. The re-entered watchpoint path can raise a debug interrupt and return, but that path is in a one-shot TB and cannot be this captured multi-instruction caller. |
| `accel/tcg/cputlb.c`, `accel/tcg/tb-maint.c` | A dirty-code write invalidates affected translations and their incoming links. An invalidation requiring replay of the current instruction restores guest state and exits. A store that invalidates unrelated code can return normally. The fixture uses this case to prove that the old RAM translation is discarded before the guest next executes it. |
| `target/arm/tcg/hflags.c`, `accel/tcg/cpu-exec.c` | The ordinary scalar-return paths do not change the non-PC ARM state used by `arm_get_tb_cpu_state` or initiate a one-shot translation override. Faults, retranslation and watchpoint paths that request overrides return to the CPU loop. The full destination icount prelude observes asynchronously requested exits and deadlines. Mapping/debug changes unlink tracked direct slots. The cold dispatcher checks interrupts, then derives the destination key, consumes `cflags_next_tb` if present, and checks breakpoints. An interrupt that changes control flow clears `last_tb`. Installation then checks the current source and destination keys before patching. |

## Runtime evidence

Run `python tools/scopt/tests/qemu/memory_bl.py /path/to/qemu-system-arm` with the scopt package and ARM assembler available. The fixture verifies a guest store-watchpoint at the precise store PC, an MPU write fault with its address, the preceding load's committed value, a real SysTick register write/readback and guest RAM code modification. It compares the number and order-sensitive stacked-PC checksum of SysTick interrupts with the original cache. Host hardware breakpoints independently observe the unarmed dispatcher path and a warm iteration that actually returns from both soft-MMU helpers before taking its patched direct exit.

A separate stopped-vCPU probe substitutes the I/O address space's ROM-free dispatch while leaving the published firmware FlatView intact. The earlier binary accepts this mismatched snapshot. The corrected runtime rejects it. The probe restores the original dispatch before the guest resumes.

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
