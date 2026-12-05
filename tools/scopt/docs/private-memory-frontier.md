# Chaining memory callers at private region boundaries

Use `--chain-private-memory-bl` together with `--chain-memory-bl` to consider terminal copies inside trusted v7 firmware regions. A terminal copy has no internal outgoing edge. One guest translation can have several private copies in different call contexts. A source is eligible only when every copy is terminal, none is a region entry, and no B3 rewrite, growth or variant pins its public implementation.

The optimizer first attempts the ordinary memory-call proof and placement on a temporary link. For each admitted source, it removes the terminal copies and restores the incoming exits to their original dispatch behavior. It relinks and checks the public slot again at its final placement. If a source loses its slot after layout, it keeps its private copies. Every surviving internal edge remains within its own v7 region. The published memory caller uses the ordinary public TB entry, guest-PC recovery table and invalidation-tracked jump slot. This matters for an MMIO slow path or a pending IRQ. Internal trusted v7 edges skip the first 15 native bytes, including the IRQ poll and I/O setup, and private trusted members omit the recovery table.

The saved sidecar under `x_chain_memory_bl.private_frontier` identifies each removed copy’s source, the published public branch address relative to the native code arena, original incoming transfers and old/new region identities. Restoring a predecessor's `goto_ptr` can introduce a lookup at that boundary. The option is opt-in so a workload can measure that cost.

## FreeRTOS coverage

The matched O4-r6 builds used one Cortex-M3 vCPU, ordinary warm execution, debug disabled and the captured memory-specialization contract. Compute had 70 proved public slots in the build with firmware regions disabled and 67 with regions enabled. Each of the three guest callers accounting for the difference already has a direct native jump at its final firmware BL in every private copy. Kernbench has the same set of 36 public sites in both builds. The private routing option emitted zero additional slots for these two inputs.

| Compute caller TB | Final BL target | Trusted region index | Member indices |
| --- | --- | --- | --- |
| `0x28a8` | `0x1964` | 14 | 409 |
| `0x0cb8` | `0x174c` | 30 | 1783, 1818 |
| `0x270a` | `0x237c` | 30 | 1719 |

The audit matches the two compiler inputs, locates each private copy by the final public descriptor offset and checks the captured final lookup offset. At that offset it decodes the emitted x86 jump displacement, verifies the v7 edge and checks the destination guest PC. These measurements count static coverage. The audit emits the capture and output identities together with its site counts. [Audit implementation](../../trebuchet/experiments/o4_fixed_point/private_coverage.py)

With the capture directories from the [FreeRTOS experiment](../../trebuchet/experiments/o4_fixed_point/README.md), replay the audit from the FastDyn checkout. Set `W` to the prepared Compute or Kernbench workload directory. The public-only control must retain the same native prefix and B3 chaining configuration as the regional build.

```bash
fastdyn-env/bin/python tools/trebuchet/experiments/o4_fixed_point/private_coverage.py \
  --capture "$W"/store-admission/snapshots/* \
  --public "$W"/O4-b3-memory/artifacts/* \
  --regional "$W"/O4-private-frontier/artifacts/*
```

## Positive QEMU regression

The regenerable Cortex-M3 fixture calls a leaf and returns to a terminal memory caller. Without routing, the public pass preserves the private copy. With routing, the leaf keeps its private region, its return reaches the public memory caller, and the fixture observes that caller's warmed link. Successful firmware output checks the underlying memory operations. The fixture also exercises dirty executable SRAM under ordinary TCG. The trusted region cache contains immutable ROM translations. A second capture enables then disables the MPU and verifies admission rejection. Separate replays enable the MPU after warming or attach the debugger and verify the specialization violation.

Set `QEMU` to the matching patched QEMU executable with DWARF. Arm binutils, GDB and permission to disable ASLR are needed. Choose a fresh output directory.

```bash
fastdyn-env/bin/python tools/scopt/tests/qemu/memory_specialization.py "$QEMU" \
  --cpu cortex-m3 --ordinary --no-icount --private-frontier --out /tmp/scopt-frontier-run
fastdyn-env/bin/python -m pytest -q tools/scopt/tests/unit/test_private_memory_bl.py \
  tools/scopt/tests/unit/test_memory_bl.py tools/scopt/tests/unit/test_memory_specialization.py
```

This run activated one trusted region and installed a link from the caller at guest PC `0x08004406` to `0x08004800`. The public jump opcode was at offset `0x1c9b` in the code arena. [Fixture and link checks](../tests/qemu/memory_specialization.py)
