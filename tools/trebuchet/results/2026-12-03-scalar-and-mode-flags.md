# Two changes to the ARM next-TB lookup

Enabling per-vCPU compilation flags and keeping the lookup key in registers on an ordinary firmware-index hit improved sealed lookup replay throughput by **6.67% [+5.62%, +7.72%]**. The comparison measured both changes directly against the same starting executable. The reference already used firmware-slot prefetch, exact-PC flag masking and LTPSIZE-first evaluation. Each build ran 524,288 recorded destinations from eight ArduCopter windows four times, using an independently produced sealed cache for its own executable. [Starting configuration](2026-12-03-lookup-cflags-composition.md) · [All four arms and attempts](2026-12-03-scalar-and-mode-flags-blocks.csv)

| Enabled changes | Compared with | Throughput gain, paired 95% interval |
|---|---|---:|
| Publish per-vCPU and shared flags | Starting configuration | +3.04% [+2.07%, +4.01%] |
| Keep the hot key in registers | Starting configuration | +2.22% [+1.39%, +3.06%] |
| Both | Flag publication alone | +3.52% [+2.60%, +4.45%] |
| Both | Hot key in registers alone | +4.35% [+3.73%, +4.97%] |
| **Both** | **Starting configuration** | **+6.67% [+5.62%, +7.72%]** |

Publishing flags removes the native call that reconstructs the debugger, logging and one-instruction settings during lookup. The second change moves construction of the 24-byte lookup key into the cold path. A warm hit can compare live PC context and flags directly with the candidate TB. The consuming slot load still follows the read barrier. A forced eviction reached the ordinary refill. [Flag publication and debugger tests](2026-12-03-lookup-mode-flags.md) · [Scalar lookup and eviction tests](2026-12-03-scalar-firmware-index-hit.md)

Tracing the same eighth warm lookup gave the following counts. The last column counts memory operands written explicitly in the machine instructions. Stack pushes and pops are implicit operands.

| Configuration | Host instructions | Explicit memory reads | Explicit memory writes |
|---|---:|---:|---:|
| Starting configuration | 124 | 36 | 8 |
| Flag publication | 110 | 34 | 9 |
| Hot key in registers | 111 | 30 | 1 |
| Both | **88** | **28** | **1** |

The 16 four-arm blocks paired vCPU execution time within each block and reversed arm order across successive blocks. All 16 first attempts favored the combined build, with a geometric mean gain of **6.43% [+5.53%, +7.34%]**. The 16 qualified blocks came from 20 attempts. Limits were zero major faults, at most 5% runnable wait, 1% memory pressure, 20% SMT sibling activity and five percentage points of sibling-use spread. The controller ran on CPU 10 and the guest on CPU 11. The recorded interval from study setup to final block fell between the Direct-B flights that can also execute on CPUs 8–11. The four-arm interaction was +1.28% [+0.26%, +2.30%] on qualified blocks and +0.76% [−0.22%, +1.74%] on first attempts. The measured combined gain is the basis for the flight trial.

The control executable has SHA-256 `9b66f77a14a44009a68b06f420abc69313f6125cfd7ef2b2b844ea14e5b66464`. The combined executable has SHA-256 `7e7bc462b6b7c6d2c9776991481f9c740ebf7db59da9cfa5f14a8810708f465f`. Each full-flight candidate requires its own warm cache, full WHOPR activation, five-waypoint landing and task observation. The original per-vCPU and combined executables lacked functions required by the O4 lookup-state-reuse pass. The replacement builds below enter the full-flight comparison.

## Repeating the lookup measurement with the O4 catalog restored

The original runtime build discarded all 32 specialized lookup functions during linking. scopt selects those functions by ELF name when preparing a full O4 cache with lookup-state reuse. The generic lookup replay still ran, but those executables could not publish the requested mission configuration. Each replacement was independently rebuilt with the catalog retained. In a fresh Cortex-M4 capture for each runtime, scopt bound six fixed-Thumb and two live-Thumb lookup sites, and the guest completed with that warm cache.

The corrected combined executable improved generic lookup replay throughput **6.22% [+5.24%, +7.20%]** over the corrected reference. This directly measures the recorded lookup sequence on executables that also support offline binding. The two historical executables ran in the same blocks to check the effect of relinking.

| Comparison | Qualified throughput change, paired 95% interval |
|---|---:|
| Per-vCPU flags vs corrected reference | +2.22% [+1.25%, +3.21%] |
| Scalar hit plus per-vCPU flags vs per-vCPU flags | +3.91% [+2.67%, +5.16%] |
| Both vs corrected reference | **+6.22% [+5.24%, +7.20%]** |
| Both vs original reference, with the catalog absent from both | +6.17% [+5.25%, +7.11%] |
| Ratio of the corrected and historical improvements in these blocks | +0.04% [−1.36%, +1.45%] |

Hardware stepping reproduced 124 host instructions, 36 explicit reads and eight explicit writes on both reference builds. Both combined builds executed 88 instructions, 28 reads and one write. Each sealed cache validated 11,934 records and issued zero guest hash checks. The unchanged guest checked its stack and checksum after four sweeps through 524,288 destinations from eight real ArduCopter windows.

All sixteen five-arm blocks met the existing host-quality limits in 42 attempts. Every first attempt is retained. Across the first attempts, the combined gain was +8.42% [+3.77%, +13.29%]. In block 2 the corrected reference saw 5.56% memory pressure and 16.57% runnable wait. In block 10 that reference's sibling was 50% busy. The combined arm's sibling was idle in both. These attempts account for the two largest first-attempt gains. All eligible arms ran on the same physical core, with reversed orders in successive blocks. [Every attempt and its host counters](2026-12-03-scalar-and-mode-flags-catalog-blocks.csv)

Corrected executable SHA-256 prefixes are `ee41b876` (reference), `0f80e31a` (per-vCPU), and `c9eea75c` (combined). The full-mission comparison requires a separate ArduCopter cache trained and qualified for each executable.
