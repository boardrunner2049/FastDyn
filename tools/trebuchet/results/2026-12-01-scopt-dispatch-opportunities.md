# Reducing ArduCopter O4 translation-block lookup overhead

Returns account for 3,013 of 6,315 attributed samples inside `helper_lookup_tb_ptr` (47.7%). Direct Thumb calls account for another 2,708 (42.9%). The strongest opportunity beyond chaining direct calls is to use information from the caller when chaining returns. A smaller change can reuse scopt's existing two-target return pass. A separate opportunity applies to the runtime lookup that survives both.

The workload was the five-waypoint ArduCopter mission with the FirmBOLT O4 guest and the immutable scopt O4-IRQ cache built with four WHOPR partitions. The baseline helper accounted for 35.9% of active callback host-PC samples. Flights D and E supplied the attributed return and indirect-branch samples. Flights F and G sampled the live translation key. All four completed the mission. Percentages below describe host-PC samples taken inside the helper. The speedup of each proposal on full O4 remains unmeasured. [Baseline measurements and artifact IDs](2026-12-01-scopt-runtime-bottlenecks.md)

## 1. Use the caller to predict returns

A profile that remembers only the returning TB's two most frequent destinations matched 2,019 of 3,013 sampled returns on flights D and E. We decoded the instruction preceding each observed continuation in the shipped guest and resolved callee identities through FirmBOLT's moved-block mapping and ELF symbols. **Of the 994 misses, 945 returned to the instruction immediately following a direct BL whose target was the exact entry of the function that returned.** Across all returns, 2,774 had this exact pairing. Another 13 BLs entered the same function at an interior address. Verified tail calls include `zero_range` branching to `memset`.

Test a small software return-address stack. At a guest call that writes the link register, record its continuation PC and a handle to the translated continuation. At an ordinary return, keep the guest instruction's effects, compare the actual target with the prediction, and check that the translation is still usable before taking its normal entry. A tail branch leaves the stack alone. Scope predictions to the guest execution context or reset them on task switches, exceptions and mismatches. The observed returns included 1,447 `BX LR`, 882 loads to PC from SP, and 684 `POP`s to PC. Handling only `BX LR` would miss over half the sample.

These pairings establish which caller information exists. The samples omit intervening calls, interrupts and returns. Ordered events are needed to replay a finite stack and measure misses, resets and pushes paid per lookup avoided. The primary experiment should compare per-task throughput with direct-call chaining alone versus direct-call chaining plus return prediction.

## 2. Use the existing return pass at predictable sites

Scopt already supports two guarded return targets and charges for comparisons and code growth. The measured O4 artifact emitted zero additional public return links. Its public chaining path requires new Cortex-M4 support. A bounded first trial can admit M4 returns using the appropriate state and invalidation checks, and use training target concentration to select sites. The same selection can be evaluated separately on computed branches, which the current return pass explicitly excludes. [Return chaining implementation in the measured compiler](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/scopt/passes/chain_returns.py) · [Public chaining admission](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/scopt/analysis/return_edges.py#L487)

We selected targets from the steady training profile, then scored each policy on D and E. The selective policy requires one or two targets to cover at least 90% of a site's training lookups. It keeps a second target only if it accounts for at least 10%, ranks sites by predicted matches, and caps the number of sites.

| Training policy | Matches / samples at selected sites | Guest-PC comparisons |
|---|---:|---:|
| 128 selective return sites | 352 / 355 | 432 |
| 256 selective return sites, 348 target slots | 505 / 509 | 609 |
| 256 return sites ranked by top-two count alone | 754 / 1,511 | 2,482 |
| 64 selective computed-branch sites | 90 / 90 | 90 |

The selective 256-site policy matched 258 returns on D and 247 on E. With the 64 computed-branch sites, the two policies cover 595 of 6,315 attributed helper samples (9.4%). All 595 had a unique destination TB in the training data that passed the compiler's offline continuation-key check. The comparison counts exclude translation-state checks, link installation and fallback. Broader selection found more matches and paid substantially more comparisons. We compared several policies on D and E, so fresh paired timing runs and emitted code size should decide the final budget.

## 3. Reuse translation-state checks across proven paths

QEMU's `arm_get_tb_cpu_state` accounted for another 5.2% of baseline active samples. It already starts from cached ARM flags and adds live state, including Thumb conditional execution and floating-point context. Of 114,910,744 exact, unflagged steady training lookup hits with both public TB descriptors available, 300 had different source and destination non-PC translation keys.

On fresh flights F and G, the observer sampled the production helper after it had built the live destination key. It verified the calling instruction in the optimized public cache and read the target PC's flat-index slot and TB descriptor while the vCPU was stopped. In 4,533 verified samples the slot was populated and the descriptor matched the live key. In 4,532 the live destination key also equaled the source TB's entry key. The exception on flight G was real. At destination PC `0x84ee096`, `cs_base` changed from `0x08800400` to `0x00800400` as Thumb IT state cleared. These samples cover active callbacks at eligible instructions inside the helper.

Use compiler dataflow to carry a known key from a dominating check across paths whose operations preserve it. Scopt's effect analysis is a starting point for identifying state writes and unknown helper effects. End the proof at changes to IT state, FP/system state, exception transitions, or any unaudited operation. Keep the live mapping and execute-permission check separate. Both this shortcut and return chaining must preserve breakpoint handling, interrupt delivery and instruction counting at the destination. [Scopt effects analysis](https://github.com/boardrunner2049/FastDyn/blob/faca869d6ed7087de66671b021fed3e4cb48f9e5/tools/scopt/scopt/analysis/effects.py)

An earlier shorter-lookup prototype measured +4.75% fixed-mix callback throughput with SuperCache disabled. That was a different experiment. Full O4 comparisons should use the same immutable artifact and guest wherever the change permits, balanced mission pairs, and per-task throughput. Measure each shortcut separately before combining them because they remove overlapping work.
