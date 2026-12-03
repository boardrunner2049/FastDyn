# Inlining a hot ArduCopter guest call in FirmBOLT

The published pass sped up a Cortex-M4 clamp workload by **25.60%** over the original guest instructions. Redirecting the same calls to a placement-matched outlined caller gave **−0.08%**. The selected firmware also flew the five-waypoint ArduCopter mission and landed. Its independent sealed O4 build passed the mission qualification. Counter-free per-task timing is pending. [FirmBOLT implementation and tests](https://github.com/boardrunner2049/firmbolt/commit/d6ca1700b551a1da363389fe09e36e0dc84879fe)

## Which calls moved

The stock O4 guest still calls `std::isnan(float)` at `0x08430caa` from `constrain_value_line<float>`. Its linked body spills to the stack, compares two floating-point values, transfers FPSCR flags to APSR, executes two Thumb IT blocks and returns through LR. The original steady training profile observed 1,045,370 arrivals at the nested callee from the selected source and 1,045,241 matching normal returns. It independently verified 101 direct BLs into the containing function, with 1,016,595 aggregate hits.

The terminal FirmBOLT pass redirects those 101 outer BLs to one private caller copy. It replaces the nested BL with an atomic load of the original Thumb return address `0x08430caf`, emits the full original leaf through the instruction before BX LR, and falls through to the copied continuation. The public caller and callee still accept unobserved or indirect arrivals. Runtime dispatch adds zero guards. The proof covers target identity, LR, Thumb instruction boundaries, protected guest PCs, position-independent operations and ARM unwind metadata. The image has active unwind recipes elsewhere. The original caller, leaf and appended range each resolve to CANTUNWIND.

The pass used source ELF `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079` and emitted ELF `7fa85a9d3e62990766c9d032ee6062e5e06ddb33655e2245855618e8ed5ef71a`. An independent full FirmBOLT replay reproduced the second ELF byte-for-byte. Eight load segments were verified. The 166-byte payload at `0x084f2400` is identical to the component fixture and occupies 310 extra loadable flash bytes including padding. The fixed QEMU SHA-256 starts with `5829863d`.

## Component throughput

Each arm performed 2,048,000 clamp calls with an identical input order and checked results. Normal inputs account for 95.31%, above-range inputs for 3.91%, and below-range inputs for 0.78%. The primary endpoint is completed calls per vCPU second. Sixteen balanced four-arm blocks met the original pressure, runqueue, SMT and fault gates across 36 complete attempts. The interval uses the matched log ratios across blocks. As a sensitivity check, the first attempt in each of the 16 blocks gave **+25.89% [+25.29%, +26.51%]** for the published pass over the original.

| Candidate and reference | Qualified throughput change, 95% interval |
|---|---:|
| Published inline vs original | **+25.60% [+25.17%, +26.04%]** |
| Published inline vs outlined caller at the same location | **+25.70% [+25.17%, +26.23%]** |
| Outlined caller at the same location vs original | −0.08% [−0.46%, +0.31%] |
| Additional experimental Boolean simplification vs published inline | +0.79% [+0.26%, +1.33%] |

In a separate short diagnostic using the published instructions and 512 calls, the original and outlined guest each produced 2,084 execution trace records and 40 dispatcher entries. The inline guest produced 1,060 records and 38 dispatcher entries. Subtracting dispatcher entries gives **2,044 → 1,022 successful helper lookups** in this fixture.

An early Boolean-folded prototype slowed down by **10.80%** against the original guest. Disassembly placed the four-byte VMOV at `0x084f23fe`, crossing a 1 KiB guest translation-page boundary. Each of 512 diagnostic calls returned to the dispatcher for that instruction. Moving the clone two bytes removed those 512 entries, raised throughput **20.63%** against the straddling build and left the guest computations intact. This motivated making page-contained placement part of the published pass.

## Guest-state checks

- On 4,736 inputs the candidate and original matched on 34 state words, including integer registers, LR/SP, APSR/FPSCR, floating-point registers and stack contents. The cases included signed zeros, infinities, NaNs, denormals, all rounding modes, flush-to-zero, default-NaN and accrued exception flags. Both reached the original cold error path 176 times.
- An actual MPU write fault on the inlined VSTR preserved the stacked R0–R3, R12 and LR, reported `0x20014000` as the faulting address, and resumed at the faulting instruction after diagnostic access was restored. The candidate fault PC `0x084f2420` corresponds to the original PC `0x08404e96`. Each image completed the same computation after retry.
- Four SysTick reloads interrupted the published body during 131,072 checked calls. The 17,314 interrupts included 284 observations before the atomic LR write, 5,571 after the write inside the measured region and 1,692 inside an IT block. All observed LR values were valid and all calls resumed. The added literal read requires immutable data-readable flash across the board's allowed execution contexts. A read watchpoint on that word can observe it.
- Eleven maintained positive and refusal cases exercise the VFP instruction alias, IT slots, scoped unwind coverage, corrupt unwind entries, LR modification, protected PCs, exact image profiles, page containment and terminal-only publication.

## Full mission comparison

The original and rewritten guest have separate firmware identities and separate O4 caches. Both use the same QEMU, FastDyn plugin, board and simulation settings. The registered comparison retains four-partition WHOPR, helper specialization and inlining, multi-instruction and memory-helper TB-chaining, lookup-state reuse and immutable sealed execution. The primary endpoint is throughput at a fixed mix of 83 scheduler callbacks, with eight balanced matched blocks. The first rewritten-guest producer completed all five waypoints and exited with status zero. Its elapsed time is an untimed capture.

The independent sealed O4 qualification completed on December 3 at 18:51 UTC. The first attempt had stopped because the relocated runner looked in the wrong directory for `layer_sealed_firmware.py`. With the script path corrected, the candidate restored 2,030,725 cache records, reached waypoint five and landed. The timing runner accepted the candidate cache `3672427f97d254272d1137c0df3ba0e63266624e4c638a4a70eb546d9f3c868b` and the control cache `aefb3d0dea8d92f7ff832f426ac2148aebf0da18519d799a308a9863975eaf62`. This flight qualifies the builds for the paired throughput comparison.
