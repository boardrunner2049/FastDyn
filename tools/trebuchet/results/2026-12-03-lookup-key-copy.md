# Passing the translation key through the warm lookup

With the firmware PC assertion on cache fill, passing the existing translation key by reference increased checked Cortex-M4 loop throughput by **8.20% [7.09%, 9.32%]** in a matched build of the optional change. The loop performs a dynamic branch and a dynamic return each iteration. The same comparison on the hashed index changed throughput by **+0.03% [−1.61%, +1.70%]**. These measurements cover the translated guest loops. Full ArduCopter task throughput is pending.

## Source and controls

The release passes the 24-byte `TCGTBCPUState` by value into its inlined warm lookup. In the generic helper, GCC loads 16 bytes into XMM0 and stores them into a second stack object. It also stores the remaining eight bytes there. Both the firmware and hashed slow paths copy from that second object into the cold function's argument. On the firmware hit path the second object is unused.

`CONFIG_TCG_LOOKUP_STATE_REF=1` passes the already populated object directly to the warm lookup. Either slow path can still take a value copy on a miss. The source retains the architecture callback, I/O permission, current compilation flags, breakpoint normalization, checks of the TB translation context, invalidation, logging and profiling. Option selection happens at compile time. Apply the patch on top of the firmware-index assertion-on-fill change and compile `accel/tcg/cpu-exec.c` with both options for the measured configuration. [Lookup-key source patch](../../scopt/patches/qemu-lookup-state-reference.patch) · [Firmware PC assertion option](2026-12-03-firmware-index-fill-assertion.md).

Two reference builds reproduced the release and assertion-on-fill executables byte-for-byte. The option-enabled candidate was also independently rebuilt byte-for-byte. Its SHA-256 is `992cebda798a2481db3ffebd6eabfdb16155a53c0976253ffa8b0150e394ec4d`. The corresponding option-disabled build is `bd206bc90e0e8ec441b64ede2f16c2594a83c0f4c0fe6da4c406d31ea63ae341`.

## Target working sets

All rows use 16 paired blocks, explicit CPU affinity and QEMU vCPU running time between guest markers. The reference has the PC assertion on fill in each column. The first comparison enables the option in the same patched source. The second compares the enabled artifact with the independently reproduced assertion-on-fill binary. The two-target loop executes eight million iterations. The other loops execute four million, verify the identity of the selected target at each transfer, and verify the iteration total. [Guest generator](../experiments/firmware_index/fixture.py) · [Benchmark driver](../experiments/firmware_index/compare.py).

| Indirect call targets | Option enabled vs disabled, paired 95% interval | Enabled vs prior assertion-on-fill build |
|---|---:|---:|
| Two alternating targets | +8.20% [+7.09%, +9.32%] | +7.86% [+7.01%, +8.73%] |
| 16 targets, 32 B apart | +9.89% [+9.06%, +10.72%] | +9.66% [+8.77%, +10.55%] |
| 128 targets, 64 B apart | +4.52% [+1.51%, +7.62%] | +3.94% [+3.40%, +4.48%] |
| 128 targets, 1,024 B apart | +2.79% [+2.37%, +3.21%] | +3.56% [+3.13%, +3.99%] |

## Why the initial source variant regressed

Keeping the PC assertion on the release hit path, the initial warm-reference source variant measured **−5.53% [−7.58%, −3.42%]** versus that release. The same source change on top of assertion-on-fill measured **+9.09% [+8.06%, +10.13%]**. It changed more than memory traffic. GCC shrank the generic helper's local stack allocation from 88 to 32 bytes and scheduled the CS-base and flags loads after fetching and testing the table entry. The emitted key comparisons, register assignments and branch positions changed as well.

A second source variant also passed the state by reference to the cold function. It measured **−4.38% [−6.79%, −1.91%]** against release and **−4.08% [−5.56%, −2.58%]** on top of assertion-on-fill. Native debugger counts on the 20-iteration witness showed **40 dynamic lookups and zero cold-function entries at the three active PCs** for both baselines, both original reference variants and the final build. The regression on the warm loop came from code generation on the path that actually ran. The measurements do not distinguish an individual register assignment or branch position as the cause.

A fixed-layout control kept the original branch addresses and register assignments, replaced the duplicate copy instructions with same-length NOPs, and made the two cold paths read the original key. One existing conditional-branch displacement selected whether the generic firmware hit also executed its original assertion. In a four-arm, 16-block comparison on one executable layout, removing the copy yielded **+4.83% [+3.01%, +6.68%]** with the hit assertion and **+19.96% [+18.90%, +21.02%]** with the assertion on fill. The paired interaction was **+14.43% [+12.12%, +16.78%]**. A separate experiment in the original release layout estimated **−1.25% [−4.29%, +1.89%]** for copy removal alone. The benefit depends on the surrounding native path.

Alternative cold APIs also ran. Passing the four fields as scalar arguments on both miss paths gave +2.95% [+1.91%, +4.01%] with assertion-on-fill. Forcing those scalar inputs into registers before the probe gave +9.57% [+8.46%, +10.70%]. Changing just the firmware miss ABI gave −2.50% [−2.98%, −2.02%]. The source option retained the existing cold ABI.

The final configurations also passed guest invalid-target and MPU fault fixtures, GDB remote breakpoint and single-step checks, and a comparison of all 122 guest execution trace rows. The warm SuperCache profiles matched all guest-keyed TB and edge rows in both index modes, including 79 firmware-index lookup hits and 80 hashed-index hits. The registered ArduCopter comparison will use independently captured and optimized O4 artifacts for the two runtimes.
