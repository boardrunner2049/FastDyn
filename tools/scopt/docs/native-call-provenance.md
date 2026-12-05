# Native call provenance and binding audit

The r5 FreeRTOS refusals labeled `call_target_mismatch` were an analysis bug:
scopt read a memory slow-path ordinal as a TCG helper ID. Existing translation
metadata distinguishes these namespaces. No QEMU capture-schema change is
needed for this fix, and firmware calls must not be inferred from native x86
`CALL` instructions.

## Existing capture contract

QEMU source anchors are the inspected dependency
[`51ae96fed4afb2bfb05538c27c509d3d98c1c34f`](https://github.com/boardrunner2049/qemu/tree/51ae96fed4afb2bfb05538c27c509d3d98c1c34f):

| Record | Meaning and producer |
|---|---|
| `HELPER_CALL.aux` | Interned helper ID. `scc_helper()` records the actual native target and TCG helper information immediately before emission. |
| `LDST_HELPER_CALL.aux` | Index into this TB's `Ldst` table, **not** a helper ID. `scc_ldst_begin()` establishes the slow-path ordinal; `scc_branch()` records it. |
| Site `insn_off`, `field_off` | Native instruction and relocation-field offsets relative to the TB code start. |
| Site `value` / helper `func` | Captured absolute native target; interpreted with the exact executable's recorded load mapping. |
| Pool `slot_off` | TB-local constant-pool offset. Call encoding, pool payload and captured target must agree. |
| Site `insn_idx` | Issuing guest instruction. Inside a memory slow path, `site_insn_idx()` uses that load/store's original instruction index. |
| CALL OpMark | Guest instruction index, host offset before argument preparation, and helper ID, joined by `scc_op()` and `scc_helper()`. It is not necessarily the native CALL offset. |
| TB instruction rows / guest bytes | Guest instruction-start words, native host ranges, starting guest address and copied firmware bytes. `scc_tb_commit()` seals them with the TB. |
| Static exits | Guest destination and instruction index recorded by the ARM translator. These describe guest control flow separately from native helper calls. |

See [`sc-capture.c`](https://github.com/boardrunner2049/qemu/blob/51ae96fed4afb2bfb05538c27c509d3d98c1c34f/tcg/sc-capture.c),
the [capture header](https://github.com/boardrunner2049/qemu/blob/51ae96fed4afb2bfb05538c27c509d3d98c1c34f/include/tcg/sc-capture.h),
and the [x86 backend's `tcg_out_branch()`](https://github.com/boardrunner2049/qemu/blob/51ae96fed4afb2bfb05538c27c509d3d98c1c34f/tcg/i386/tcg-target.c.inc).

In scopt, [`hostops._call()`](../scopt/analysis/hostops.py) already distinguishes
ordinary helpers from memory slow paths. The corrected
[`build_host_calls()`](../scopt/analysis/host_calls.py) preserves that distinction,
reports the native call role and precise binding detail, and checks slow-path
index/bounds rather than looking up its ordinal in the helper table. A valid
slow-path binding can still be rejected as `unsupported_recovery`: correct
identification does not supply a fault-recovery-preserving inline implementation.

Guest BL discovery instead uses
[`discover_firmware_calls()`](../scopt/analysis/firmware_calls.py), which decodes
the hash-bound firmware and joins the guest instruction to its captured exit.
A guest BL normally updates guest LR/PC and transfers to another TB. It need not
emit a host CALL. A guest load, arithmetic instruction or indirect branch can
emit host helper calls without being a firmware function call.

## Recorded failure and firmware crosscheck

All nominated r5 target-mismatch refusals were `LDST_HELPER_CALL` records:

| Workload | Total | No symbol | Falsely `lookup_tb_ptr` | Falsely `rebuild_hflags_m32_newel` |
|---|---:|---:|---:|---:|
| Compute | 446 | 420 | 25 | 1 |
| Kernbench | 138 | 128 | 10 | 0 |

Compute unit `tb:7b61fd88edfcfe6df344a76b1ff26665#0`, native offset 132,
is a concrete example. Its captured site has kind `LDST_HELPER_CALL`, `aux=0`,
instruction index 0 and target `0x555555ccebf0`. The emitted bytes are
`ff 15 0e 00 00 00`, referencing pool slot 152. The TB also has a genuine
`lookup_tb_ptr` binding with helper ID 0, target `0x555555cb6bb0` and pool slot
160. Reading the slow-path ordinal as a helper ID falsely joined those two
different calls. Their native encodings and pool values are consistent.

The issuing guest PC is `0x4934`, `prvRxTask+0x9c`, whose firmware instruction is
`ldr.w pc, [r2, r3, lsl #2]` (bytes `52 f8 23 f0`): a jump-table load, not BL.
The capture has sufficient information to distinguish its memory slow helper
from the subsequent dispatcher lookup.

This example uses Compute ELF SHA-256
`0ece0a4941a34e01ef3c441da9f87f2d2e3d5167fb124e8e97ed2b5082b8d62c`
and QEMU executable SHA-256
`d9d10dbd985bdac434fb29c208f2a6ed7cb2bc2c68f357e1a35fe457cae61afd`.
The audit reads the runtime and source identities from the capture. [Call binding audit](../scripts/audit_call_bindings.py)

## Regenerate the diagnosis

With scopt installed, provide an imported snapshot, its firmware and envlayout,
and the original optimization receipt:

```sh
python3 tools/scopt/scripts/audit_call_bindings.py \
  --snapshot "$SNAPSHOT" --elf "$FIRMWARE_ELF" --envlayout "$ENVLAYOUT_JSON" \
  --receipt "$OLD_OPTIMIZATION_RECEIPT" --out "$AUDIT_JSON"
```

[`audit_call_bindings.py`](../scripts/audit_call_bindings.py) checks receipt,
firmware and executable identities, then reuses the normal host-call analysis
and checked guest-byte decoder. It reports each old refusal alongside its
current native role, binding status, guest instruction, target and slow-path
record. The default old reason is `call_target_mismatch`; `--reason` selects
another receipt outcome. Missing guest decode is explicit, never guessed.
The JSON records input and analysis-source identities. This is a read-only
binding diagnosis, not an inlining certificate or proof of runtime correctness.

The script was run on both original r5 inputs after the binding fix: all 446
Compute and 138 Kernbench rows resolve to `memory_slow_path` with
`unsupported_recovery`, and every row has a matched guest decode. Supplying
Kernbench's ELF for Compute's snapshot fails with a firmware-hash mismatch
instead of emitting a report.
