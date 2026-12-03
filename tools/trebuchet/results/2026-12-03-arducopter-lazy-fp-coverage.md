# Cortex-M4F lazy stacking and ArduCopter stack-return coverage

The strict verifier first refused a floating-point instruction in 451 ArduCopter functions accounting for 7,013,505 residual training returns. Only 665,108 of those returns came from functions whose first refusal was a register-only operation. The other 6,348,397 came from functions whose first refusal already accessed guest memory.

| First refusal | Functions | Return visits |
|---|---:|---:|
| VSTR with SP-relative addressing | 83 | 3,305,233 |
| VPUSH | 199 | 1,545,597 |
| VLDR with a general register base | 113 | 1,455,453 |
| VLDR from a PC-relative address | 13 | 42,114 |
| VMOV or VMOV.F32 | 43 | 665,108 |

The weights count residual stack-return lookups in the containing functions during the steady phase. They do not measure execution of an earlier floating-point instruction or predict its speedup. The O4 artifact was `9e3b02d45bbd0a6d170acb63e0fc99635a0cdefb28ec662640459300e4918c3d`, with profile `b31ff32ecadd263330c4e14ab0809a379c8febe6613a224f21f8dea976812fa6` and guest ELF `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`.

### What the mission actually observed

All 24,433 public and 3,054 profile-only TB rows with positive steady-phase execution counts matched the linked guest bytes, guest hash and decoder instruction count. The LSPACT value comes from bit 2 of the executing M-profile TB's `cs_base`. The profile counts TB entries, aborted entries and longjmps. A normally completing TB containing an unpredicated FP instruction gives a stronger witness than an entry alone.

At the first register-only refusal, 41 functions (616,562 returns, 33 distinct FP PCs) had an unpredicated, normal-completion witness in a TB with LSPACT clear. Each was the first FP instruction in that TB. The remaining two PCs (48,546 returns) were unobserved. For the explicit-memory group those figures were 6,299,285 and 49,112 returns. No first-refusal PC had an observed LSPACT-set TB. Across the whole mission, `__port_irq_epilogue` at `0x08249a2c` was the one FP PC seen with the bit set. Its `vmrs r3,fpscr` completed 64,453 times under that key. Its clear-bit TB recorded 28 starts that all exited by longjmp.

A separate walk followed direct calls, tail calls, both branch arms and IT fallthrough on the linked guest, including byte-verified retained function bounds. It visited 3,568 functions and enumerated 19,060 register-only FP PCs, including 9,431 in observed LSPACT-clear TBs and 9,629 with no steady-phase witness. Of the observed PCs, 9,421 had an unpredicated normal-completion witness. Across all FP operations the corresponding entry split was 19,311 observed and 18,691 unobserved.

| Result for the 451 roots | Functions | Return visits |
|---|---:|---:|
| Ordinary direct control flow closed and every enumerated FP PC had a clear-bit, unpredicated completion witness | 90 | 2,145,747 |
| Ordinary direct control flow closed and at least one FP PC was unobserved | 197 | 4,226,194 |
| Unresolved transfer, with a completion witness for each enumerated FP PC | 15 | 53,474 |
| Unresolved transfer and some enumerated FP PCs unobserved | 149 | 588,090 |

The walk assumes ordinary calls and returns. Indirect transfers, absent extents and exceptional execution limit coverage. Some witnessed PCs are in shared callees. The profile supplies neither a function-entry state invariant nor a correspondence between a later return and an earlier FP access in the same activation. The 90-function row is a prioritization result. A guard-free transform still needs a proof for every entry it can receive.

### Cortex-M4F correctness check

The two SysTick deliveries in [the guest](../experiments/stack_return/lazy_fp.S) call the same eight-instruction function. The first enters with no pending FP save. For the second the thread executes real FP instructions, sets FPSCR and requests an ordinary SysTick. The guest leaves FPCAR and FPCCR untouched. The function first executes a register-only VMOV, reads FPCCR immediately, then saves LR and FP registers, computes 9.0, restores the registers and returns. The handler records the original core frame and SRAM FP slots around the call.

| Guest witness | Basic frame | Lazy extended frame |
|---|---:|---:|
| FPCCR before first VMOV | `0xc0000000` | `0xc0000019` |
| FPCCR immediately after VMOV | `0xc0000000` | `0xc0000018` |
| EXC_RETURN | `0xfffffff9` | `0xffffffe9` |
| Handler SP before and after the ordinary call | `0x20001fe0` | `0x20001f98` |
| Stacked thread PC before and after | `0x08004102` | `0x08004102` |
| Thread SP after return | `0x20002000` | `0x20002000` |

With LSPACT set on exception entry, FPCAR pointed to `0x20001fb8`. SRAM slots for S0 and FPSCR still contained their sentinel before the first VMOV. Afterward the frame held the original S0 (1.25), S1 (−2.5) and FPSCR (`0x00400010`). Exception return restored those exact values. Both handlers computed 9.0 with FPSCR zero. Both preserved their expected stacked LR and returned through the ordinary call continuation. The default verifier refused the first VMOV, and both optional M4F proof modes proved the same linked function. This validates successful execution on normal SRAM. It does not establish a no-alias property for every possible FPCAR or qualify a runtime speedup.

Run the [functional check](../experiments/stack_return/lazy_fp.py) from the FastDyn root in the scopt Python environment with ARM binutils and a Cortex-M4-capable FastDyn QEMU.

```sh
python tools/trebuchet/experiments/stack_return/lazy_fp.py /path/to/qemu-system-arm --receipt /tmp/cortex-m4-lazy-fp.json
```

For the release QEMU with SHA-256 `5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f`, the linked guest had SHA-256 `a447915c84936fc00accd5ecc1a17da884efb76a62cadac2c119f39651e4b8c0` and the 256-byte guest result had SHA-256 `fea46325aae0b33c0054c6f920fe62beb88d3c3eb1b5eefc3761212bc78db41f`.
