# Offline proofs for ArduCopter stack returns

The original screen used only the final ELF. A subsequent screen including verified retained functions and ordinary TB-chaining matched up to **2,448,791** training lookups. [Updated comparison](#recovering-retained-code-and-existing-tb-chaining)

The original verifier established that **136 functions restore the return address supplied by their caller** on all paths in its normal-memory model. Their 189 matching public return TBs accounted for **2,217,014** residual training lookups on the broad memory-call O4 configuration. Matching those returns to callers published by the two direct-call TB-chaining passes narrowed the opportunity to **at most 1,466,815 lookups**, or **1.96%** of the 74,966,541 residual training hits. The screen runs offline. It has no runtime transfers or throughput result of its own. [Native samples of active task time](2026-12-03-arducopter-post-memory-profile.md)

| Measured or derived quantity | Result |
|---|---:|
| Public records whose terminal decodes as a stack return in the screen | 2,367 |
| Training lookups at those records | 23,248,962 |
| Training lookups at blocks containing both the named function entry and its LR save | 91,283 across three records |
| Named functions screened | 1,501 |
| Return records with a proved function entry and reachable return instruction | 189 across 136 functions |
| Training lookups at those records | 2,217,014 |
| Of these, lookups in functions whose proofs crossed a direct call | 2,142,274 |
| Matching public caller records and distinct function/continuation pairs | 233 records, 221 pairs, 106 functions |
| Sum of the smaller inbound and outbound training count for each matching pair | 1,466,815 |

A local control-flow walk explains the limit of checking a single TB. For **13,790,291** of the stack-return lookups, every enumerated path from the function entry to the return included an intervening call. Another 1,882,802 had paths both with and without a call. Only 359,525 had exclusively call-free paths in the completed local walk. The ELF supplied no containing function symbol for 6,584,802. Incomplete local control flow accounted for 631,539 and three training hits had a return unreachable from the named entry in that walk. Direct callee effects and writes through pointers both matter when following the saved return word.

The earlier return census included condition-suffixed Thumb instructions. Its 55,267,446 hits divide into 31,630,948 at `BX LR`, the 23,248,962 stack-return hits above, and 387,536 at condition-suffixed return mnemonics. Six records in the stack-return group, accounting for 11 hits, also had active IT state at their terminal instruction when initialized from the captured TB key. The entry proof separately follows Thumb IT execution from an ordinary call entry. The dynamic counts come from exact, unflagged steady-phase edges between mapped public records. [Residual lookup census](2026-12-03-arducopter-memory-bl.md)

## One return that requires two callees

`SRV_Channel::valid_function() const` saves its return address, calls the channel’s enum accessor and a validity check, and reloads the PC from its stack. The verifier followed 36 distinct ARM instructions and proved the original return word and SP at all three normal return paths through the two callees. The return TB starts at `0x0845b98c`; the actual return instruction is at `0x0845b992`. Its three matched continuations accounted for 265,184, 640 and 640 training lookups. The current private-return candidate handles leaves ending in `BX LR` and does not cover this return. A Cortex-M4 fixture executed the byte-identical wrapper and both callees at their original relative offsets. It checked the returned value and SP for inputs below, inside and above the valid range.

In a second fixture, `uint64_div1000` overwrites LR while doing the multiplication. Z3 proved that its final `POP` reads the LR saved earlier. The genuine 25-instruction body returned correctly at two call sites, with different entry stack pointers and 64-bit inputs. Two similar inertial-sensor functions wrote through argument-owned output pointers. Their callers would have to establish that these stores cannot overwrite the saved return slot.

## What the proof and count cover

The standalone checker reads a little-endian Thumb ELF using Capstone and models stack bytes with Z3. It tracks SP changes, the saved LR, direct nested calls and all supported conditional paths. Register results unrelated to the saved stack word can take arbitrary values. A proof requires the solver to exclude an unequal return word, restore the entry SP, and establish each nested continuation. Unsupported instructions, loops, unresolved calls, unknown stores and budget exhaustion produce an incomplete result. A regression test covers Cortex-M’s word alignment on SP writes. The checker refuses VFP instructions because lazy floating-point context saving can write to guest memory. [Verifier](../experiments/stack_return/prove.py) · [Regression tests](../experiments/stack_return/test_prove.py)

The entry contract requires an ordinary Thumb call with clear IT state, immutable instruction bytes, a word-aligned stack and normal little-endian memory with no alias mappings or external changes. A deployed private chain must also establish those conditions for its callers, preserve slow memory exits and interrupt delivery, and give only the certified caller access to its private continuation. A firmware image can have immutable code while its stack remains writable. The 1,466,815 bound does not establish those runtime conditions or the size of the code needed for cloning.

The screen verifies the published artifact manifest, the profile used in the build, the guest ELF identity, and the guest byte hash and instruction count for each analyzed record. It matches exact pre-chaining incoming direct-call hits to the function’s known continuation and to outgoing return hits. An aggregate count cannot establish that the same individual invocation supplied both observations. Earlier direct paths outside `--chain-multi-bl` and `--chain-memory-bl` are outside the caller screen. The O4 artifact is `9e3b02d4…`, the profile is `b31ff32e…`, and the firmware is `650b343f…`. An independent count reproduced the source, context and traffic totals. [Capture screen](../experiments/stack_return/screen.py)

From the FastDyn checkout, run the following in the scopt environment with Capstone, pyelftools and Z3. The optimization receipt must identify the published hot artifact directory.

```sh
python tools/trebuchet/experiments/stack_return/prove.py firmware.elf 0x0845b974
PYTHONPATH=tools/scopt python tools/trebuchet/experiments/stack_return/screen.py \
    --elf firmware.elf --profile steady.json --optimization optimization.json
```

## Recovering retained code and existing TB-chaining

Two omissions limited the original screen. FirmBOLT retained original code at its old addresses while publishing function symbols on emitted copies. The caller screen also considered only the two additional scopt call-chaining passes. Some direct calls already use QEMU's ordinary TB-chaining.

| Function bounds available to Z3 | Direct callers counted | Proved return sites | Training hits at proved returns | Matched caller/continuation pairs | Matched upper bound |
|---|---|---:|---:|---:|---:|
| Final ELF | scopt-promoted | 189 | 2,217,014 | 221 | 1,466,815 |
| Final ELF | scopt-promoted and original QEMU slots | 189 | 2,217,014 | 259 | 1,845,309 |
| Final ELF and byte-verified retained functions | scopt-promoted | 271 | 3,242,376 | 345 | 1,779,558 |
| Final ELF and byte-verified retained functions | scopt-promoted and original QEMU slots | 271 | 3,242,376 | 461 | **2,448,791** |

The final row covers 171 called functions. Its bound is 3.27% of the 74,966,541 residual training hits. The stronger screen brings 981,976 additional training hits into the matched upper bound. Actual lookup removal requires a private caller path that preserves the verified entry, guest-memory behavior, interrupts and ordinary public reentry. This study changed only the offline tools.

`--retained-symbols` accepts a second ELF. It recovers disjoint Thumb function ranges whose entire executable body matches at the same address in the final image, and checks the reference ELF's available ARM mapping symbols when decoding. All instructions, branches and nested calls are interpreted from final firmware bytes. The firmware's native-stage receipt identified input SHA-256 `635b7108…` and output `650b343f…`. Of 6,584,802 previously unattributed stack-return hits, the new screen assigned 6,375,406 to a verified original function. Successful proofs for these functions covered 974,584 hits. Other proofs also gained access to previously unnamed nested callees.

`--include-original-chains` recognizes observed, exact steady-phase `chain0` and `chain1` edges into a proved guest function. It checks the decoded immediate Thumb call, its target, the translation's execution state, and the published native slot's jump and reset addresses. On this artifact 132 additional inbound records passed. The count for each function and continuation is capped by the smaller of its combined inbound traffic and observed return traffic. The largest added original slot, in `chMtxUnlock`, matched 197,742 entries into `chMtxQueueNotEmptyS` with the same number of observed returns to `0x084ee24a`.

A Cortex-M4 fixture exercised a recovered Compass array accessor at its original address `0x08061c7c` and its nested index getter at `0x0805c6d8`. The final instruction bytes, including the nested call, matched the deployed firmware. Indices 0, 1, 3 and 255 returned the expected addresses across two initial stack positions. Z3 followed 20 instructions and proved the caller's stack-loaded return at `0x08061c96`. Regression tests cover a modified callee behind an unchanged caller, an ELF relocated by four bytes, a branch to a data mapping, and damaged or inactive native slots.

```sh
PYTHONPATH=tools/scopt python tools/trebuchet/experiments/stack_return/screen.py \
    --elf firmware.elf --retained-symbols firmware.elf.rtos.elf --include-original-chains \
    --profile steady.json --optimization optimization.json
```

## Cortex-M4F stack effects

The first floating-point instruction in a Cortex-M4F call can preserve an interrupted FP context in guest memory. QEMU can write 17 words starting at the address in FPCAR. The current value of FPCAR can alias the stack word containing the caller's LR. QEMU already records the pending-save flag, FPCCR.LSPACT, in bit 2 of the callee TB's `cs_base`. [QEMU translation](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/target/arm/tcg/translate-vfp.c) · [QEMU lazy-save helper](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/target/arm/tcg/m_helper.c)

| Assumption at ordinary function entry | Functions with proved stack-return hits | Public return sites | Training hits at proved sites | Matched caller/continuation pairs | Matched upper bound |
|---|---:|---:|---:|---:|---:|
| Original integer-only proof | 189 | 271 | 3,242,376 | 461 | 2,448,791 |
| Cortex-M4F, lazy save may be pending | 189 | 271 | 3,242,376 | 461 | 2,448,791 |
| Cortex-M4F, entry TB requires LSPACT clear | 270 | 390 | 4,990,100 | 644 | **3,681,599** |

Each row uses byte-verified retained functions and both original and scopt direct-call slots. The last row additionally requires the recorded direct edge to enter a TB whose existing key has LSPACT clear. The bound is 4.91% of residual training hits. The 1,232,808 additional matched hits are conditional on maintaining that entry context through a private path. An interrupt, debug exit, or guest resumption needs ordinary public dispatch or an independently verified continuation.

The optional `--m4-fp unknown-entry` model gives guest memory arbitrary contents at the first executed FP access when preservation could be pending. After successful preservation, later scalar FP operations on that path use the cleared state. A skipped instruction in an IT block leaves the previous state in effect. `--m4-fp clear-entry` starts with pending preservation ruled out. Both modes track explicit VFP stack pushes, pops and SP-relative stores. An arbitrary-address FP store can invalidate the saved return word in either mode. The proof applies to normal, uninterrupted execution on the declared memory model. It adds no check or jump to the guest.

The original integer screen first stopped on VFP instructions in functions accounting for 7,013,505 return hits. Of these, 3,305,233 first stopped on SP-relative VSTR, 1,545,597 on VPUSH, 1,497,567 on VLDR and 665,108 on register moves. Supporting scalar arithmetic alone would miss most of these functions. Letting a pending save overwrite prior memory leaves the unconditional caller-matched bound unchanged in this dataset. [Trace coverage and first rejected instructions](2026-12-03-arducopter-lazy-fp-coverage.md)

One newly matched context, the two-argument `sq` function at `0x08027d9c`, accounts for up to 160,511 training returns to `0x08027d80`. It pushes LR and D8, makes two calls, pops D8, and returns through a stack-loaded PC. A Cortex-M4 executed its deployed bytes and callee at their original addresses with LSPACT clear at each entry and return. Inputs (3, 4), (−4, 3), (0, 2) and (−0.5, 1.5) gave 25, 25, 4 and 2.5 across two starting stack positions. The solver proved the stack-loaded return after both calls. Tests also cover an active saved LR potentially overwritten by lazy stacking, an unmodeled pointer store, skipped FP operations and an explicit write to LR. [Proof tests](../experiments/stack_return/test_prove.py)

A separate Cortex-M4F fixture delivered a real SysTick interrupt in both a basic frame and a lazy FP frame. In the second handler, the first FP instruction cleared LSPACT and wrote the interrupted thread’s S0, S1 and FPSCR to normal SRAM. Both handlers returned to the original PC with the original thread SP. [Guest and reproduction](../experiments/stack_return/lazy_fp.py)

Three independent broad-O4 flights had 159, 177 and 146 active-host samples in lookup calls at return-source PCs covered by the clear-entry screen and having at least one matching caller. The screen using final-ELF symbols and original slots covered 76, 80 and 61 of those flights' samples. A sampled PC identifies the return instruction. Establishing which caller reached it requires a separate runtime measurement. [Flight sampling and attribution](2026-12-03-arducopter-post-memory-profile.md)
