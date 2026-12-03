# Floating-point arithmetic still executed by ArduCopter O4

**A checked Cortex-M4 FMA loop gained 9.72% over the existing direct-FMA helper. Scalar squares gained 53.60% over the option-disabled QEMU and 26.38% over a control using the same helper entry with two independent inputs.** These are component throughput measurements. Both options still need a paired ArduCopter callback-throughput comparison.

## Which calls remained

Across three qualified broad-memory O4 flights, 1,884 of 21,974 active-callback native samples unwound to VFP calls outside the six previously studied constant variants. We matched the sampled native return to the actual linked call and target, decoded the host-to-guest unwind row, verified the TB's guest bytes against the linked firmware and decoded the exact guest instruction. All 1,884 samples matched. Ordinary helpers accounted for 1,833 and other constant variants for 51.

| Ordinary helper | Active native samples | Verified calls in the independent O4 training trace |
|---|---:|---:|
| Fused multiply-add | 549 | 28,158,142 |
| Multiply | 522 | 31,423,880 |
| Add | 224 | 15,991,436 |
| Signaling compare | 193 | 14,804,060 |
| Subtract | 121 | 8,053,252 |
| Divide | 84 | 4,941,539 |
| Quiet compare | 63 | 5,296,920 |

The ordinary multiply samples included 468 VMUL and 54 VNMUL instructions. Fused arithmetic comprised 439 VFMA, 101 VFMS and nine VFNMS instructions. The covariance prediction routine alone accounted for 211 of the 549 fused samples. Of the 522 ordinary multiply samples, 44 were already inside the private software multiply routine. Only two of the 549 fused samples were inside the software fused routine. A sample during initial checks does not reveal the eventual arithmetic path.

Scalar VMUL read the same S register twice in 77 samples. A same-TB operand trace also identified 42 quiet comparisons of the same value and 36 additions with identical inputs. The most frequent remaining constant candidate was the image literal `0x34000000` (single-precision epsilon), loaded before a signaling compare in 57 samples. A literal in the firmware image needs a data-mapping proof before a pass can substitute its value for a guest data read.

## What the full O4 mission actually executed

An independent five-waypoint mission counted calls between mission start and landing in a private copy of the qualified broad-memory O4 cache. All 14 WHOPR regions activated and 12,735 direct guest-call links installed. Counters covered 27,481 verified public call sites. One other ordinary multiply site had a different native form and retained its original call. The probes preserved the original ABI, called the original native functions and recorded the actual result along with input classes, entry rounding mode and prior inexact state. Callback counts use the active scheduler task, thread and interrupt state. The Cortex-M4 guest landed and exited successfully. This instrumented flight supplies counts only.

| Operation | Calls in the mission window | Calls during active callbacks | Confirmed ordinary finite result during callbacks | Share of callback calls |
|---|---:|---:|---:|---:|
| Ordinary FMA | 14,715,617 | 14,646,065 | 13,387,544 | 91.41% |
| Proven same-register scalar square | 2,700,809 | 2,700,809 | 2,438,878 | 90.30% |
| Other ordinary multiply | 14,676,587 | 12,797,415 | 10,975,424 | 85.76% |
| Ordinary add | 8,666,562 | 7,473,730 | 6,873,879 | 91.97% |
| Ordinary subtract | 4,813,286 | 4,239,481 | 4,028,070 | 95.01% |
| Ordinary division | 2,737,762 | 2,118,950 | 1,945,354 | 91.81% |

Of the active ordinary FMAs, 1,253,590 had a zero multiplicand and used the original special-case path. Another 2,190 produced tiny or zero results in the eligible nonzero-product class. The remaining 1,626 entered with software-only rounding/prior-flag state and 1,115 had a subnormal or nonfinite operand. All 2,700,809 same-register squares occurred during active callbacks. Alongside the 2,438,878 confirmed normal results, the square cohort had 258,065 tiny/zero results, 3,865 software-only rounding/prior-flag entries and one subnormal or nonfinite input. The 447 proven square sites accounted for 4,906,140 calls in the separate training trace.

Here the confirmed finite class requires eligible nearest-even rounding and prior inexact state, normal or zero operands, and a result strictly above the smallest normal and below infinity in magnitude. For FMA the class also requires a nonzero product. Subnormal inputs that the guest might flush are kept in the separate input bucket, which makes the classification conservative. The first diagnostic setup expected a writable native flag controlling software FMA. The exact release compiler folded that startup self-test. All six RIP-relative operands in the inspected FMA body refer to read-only data, and its hard and software exits call the reviewed routines.

## 44. Check the binary32 result of a host FMA

The original nonzero-product host path checks for infinity and then compares the absolute floating-point result to `FLT_MIN`. The optional source checks whether the signless binary32 encoding falls in the inclusive interval from `0x00800001` to `0x7f7fffff`. The normal path needs one unsigned range test. Outside that interval, an infinite result still sets overflow, and zero, a subnormal or the exact minimum normal still calls the original software path. Input flushing, rounding-mode selection, NaN handling and the multiply-by-zero branch retain their original behavior.

The final packaged change on the byte-reproduced direct-FMA QEMU (#25) measured **+9.72% [9.19%, 10.26%]** with normal finite inputs, **−0.05% [−0.60%, 0.51%]** with forced software arithmetic and **+0.11% [−0.56%, 0.78%]** on an unrelated multiply. These are paired 95% intervals from 16 counterbalanced blocks. Each window executed 9.6 million operations. An independent source build measured **+8.93% [8.20%, 9.65%]** on the normal FMA case.

The broader arithmetic prototype exposed two pitfalls. On ordinary multiply, the unsigned-range change measured **+0.14% [−0.46%, 0.74%]** and **−0.63% [−1.59%, 0.34%]** at two controlled function entry placements. Overflowing multiply had to take the new exceptional branch and distinguish overflow from tiny, costing **8.94%** and **8.00%**, respectively. Using two independent bit comparisons removed the overflow penalty, but its apparent deployed **+10.22%** divide gain fell to **−0.08%** and **+0.13%** at matched entry placements. Tiny multiply varied from **−0.26%** to **−6.45%** across those two layouts. The packaged option therefore changes only nonzero-product FMA. That path gained **4.47%** and **4.95%** in the matched-placement test on the earlier QEMU.

Z3 4.16 proved equivalent return/overflow/tiny classifications for every possible binary32 result encoding, including both zeros and every NaN payload. Each candidate replicated 12,282,624 arithmetic-result/FPSCR records across independently primed and unprimed FP state, adversarial operand triples and 48 FPSCR configurations. The maintained FMA regression separately matched 4,343,040 records against the packaged executable. Release QEMU starts with SHA-256 `5829863d744b`, direct-FMA QEMU with `86956527350e` and the packaged FMA candidate with `94473b37f586`.

## 45. Specialize scalar squaring when the decoder proves both operands equal

The scalar VMUL translator selects a native square body only when the guest names the same source S register twice and the short-vector length is zero. Both ordinary VFP input loads, FP access checks and software fallback remain. The compiler sees the equality and reduces two independent operand classifications to one. The multiply uses the same host register for both operands. Selection runs during translation.

| Checked operation | Packaged option on vs off | Packaged vs same-entry two-input control |
|---|---:|---:|
| Normal finite square | +53.60% [50.85%, 56.39%] | +26.38% [24.58%, 28.21%] |
| Signed-zero square | +61.85% [58.38%, 65.39%] | +33.74% [31.87%, 35.63%] |
| Overflowing square | +53.07% [51.37%, 54.79%] | +26.56% [25.00%, 28.15%] |
| Tiny square | +10.32% [9.35%, 11.31%] | +5.80% [4.57%, 7.05%] |
| Directed-rounding square | +1.02% [0.16%, 1.88%] | −0.11% [−1.35%, 1.15%] |
| Signaling NaN square | +3.91% [3.22%, 4.60%] | −3.33% [−4.24%, −2.40%] |
| Different source registers | −0.77% [−1.85%, 0.32%] | +0.07% [−1.22%, 1.37%] |

Sixteen counterbalanced paired blocks qualified for every packaged comparison except signed zero and signaling NaN (15 each). A production-off fixture observed all 32 calls entering the ordinary helper. The production-on fixture observed all 19 same-register calls entering the selected helper and all 13 different-register calls entering the ordinary helper. The two operands at each selected native entry were identical. The numerical differential matched 4,094,208 result/FPSCR pairs per arm. The maintained packaged regression matched another 716,832 pairs.

The initial independently built equal-input and two-input helpers occupied the same native entry address, with equal ordinary text and read-only data. Normal finite squares gained **25.95% [24.58%, 27.34%]** from equality at that address. A causal test of the NaN regression removed only the two-byte argument copy before the software tail while keeping the same control flow. It changed NaN throughput **+0.03% [−0.62%, 0.68%]**. A second test kept the size, entry, numerical behavior and branch destinations of the same 175-byte function, reordered its normal/non-normal blocks and reversed the corresponding conditional. NaNs regained **3.98% [2.86%, 5.12%]**, while ordinary squares lost **19.41% [17.56%, 21.23%]**. This identifies the normal-path fallthrough as the benefit on ordinary inputs and a cost on the NaN fallback. The packaged implementation uses the normal fallthrough.

The packaged square-enabled QEMU starts with SHA-256 `209fa56d15b7`, and square-disabled QEMU with `476c2870c6de`. The local evidence under `/workspace/softfloat-generic-study` includes numerical outputs, byte comparisons, each observed guest instruction, all first attempts, every qualified window and isolated diagnostic binaries. [Build options and reproducible guest](../../scopt/docs/helper-specialization.md#select-native-arm-floating-point-arithmetic)

## Registered full O4 mission comparison

On December 3 at 15:14 UTC, two independent ArduCopter producers entered the shared flight queue. The control reuses the qualified #25 cache `e86a0230…` read-only. Each new executable must train from its own firmware coverage capture and pass a five-waypoint sealed mission with all 14 WHOPR regions activated, broad-memory TB chaining, successful lookup-state rebinding and helper specialization.

| Arm | Native executable SHA-256 | Increment measured |
|---|---|---|
| Cold-bound FMA helper (#25) | `86956527350e894bb3fa2237d55b6b96acca444cd44c99dde79214b08b3a95af` | Reference |
| #25 plus FMA result test (#44) | `94473b37f58601dd5238e9ca5bff45960006e30217547f1f216e81e29cac136a` | FMA result test over #25 |
| #25 plus #44 and scalar squares (#45) | `bef58d6cf7d67f3846361fce424d3ca0583847774bd411b9c835437f31f28631` | Square specialization over #25 plus #44, and both changes over #25 |

All three executables passed the native helper audit for 99 LLVM variants, bound 32 typed lookup wrappers, published eight lookup-site rebindings in the Cortex-M4 fixture and retained the eleven audited scalar memory helpers. The combined executable matched #25 on 4,343,040 FMA and 716,832 square result/FPSCR records. Each flight must verify all thirteen native resolver slots select the reviewed FMA implementation at upload.

The registration specifies twelve three-arm blocks, each of the six orders once at each observer cadence. The primary endpoint uses active nanoseconds per callback and a fixed reference invocation mix. The report will include both incremental comparisons, the combined gain, paired 95% intervals, matched task coverage and all first-complete and quality-qualified blocks. A failed quality check repeats the full triple up to the registered limit. Whole-mission throughput is pending.
