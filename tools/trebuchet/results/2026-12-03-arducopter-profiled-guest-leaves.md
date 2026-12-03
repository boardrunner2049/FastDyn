# Automatic selection of profiled guest leaf calls

Six additional ArduCopter caller bodies achieved **42.16% higher throughput [40.64%, 43.69%]** in a mixed Cortex-M4 fixture. This measurement excludes the clamp measured in design 47. The weights come from the training mission, and the arguments come from synthetic valid SRAM objects. Whole-mission throughput for this candidate remains unmeasured.

## Coverage and publication

The ordinary full-firmware steady profile yielded 6,726 distinct direct BL sites and 56,145,562 observed transfers after checking each linked instruction against its recorded destination. Applying the individual proof to each site found 66 candidates covering 2,247,282 inner calls, including 1,045,453 for the clamp across its recorded TB identities. Excluding the clamp and the 16 sites that also meet the structural screen for guest-tail design 48 leaves 49 sites and 851,267 calls.

The frozen research implementation ranked these sites by positive original count, with original address as the tie-breaker. Through the public PLO CLI, it emitted 64 private caller copies across 39 leaves, redirected 230 incoming direct calls, and added 4,960 loadable flash bytes including alignment. Two candidates at 8,287 observed hits each lost eligibility because a higher-ranked rewrite modified their containing public function. The resulting 64-site selection accounts for 2,230,708 observed inner calls. Excluding the clamp and the tail-candidate overlap leaves 47 sites and 834,693 calls. These are training weights. The fuller profile verifies four additional entrances to the clamp beyond design 47.

The input guest SHA-256 is `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The frozen output is `337d970091247ab9ccbc0e0d3a7776ab558d57486272958f722cb09d057463a6`. Independent ELF decoding checked all 230 incoming BL destinations, all 64 leaf instruction sequences, the original public function bytes, every raw caller LR word, and page placement. Fourteen focused tests cover explicit and automatic admission, stable ordering, a shared leaf, caps, prior rewrites and refusal paths. The local three-file FirmBOLT patch was handed to the FirmBOLT owner without publication. The preceding explicit-site implementation is the published base. [FirmBOLT base](https://github.com/boardrunner2049/firmbolt/commit/d6ca1700b551a1da363389fe09e36e0dc84879fe)

## Frozen component comparison

The six additional sites were selected by original count before timing. They total 706,606 observed steady calls in the mission. The fixture places their original caller and leaf bodies and their emitted copies at their actual firmware addresses. A fixed 256-entry stream invokes the six sites in proportions sampled from their training weights. Each timed arm performs 1,024,000 calls and compares every result with an independent integer model. A separate 256-case execution compared 34 architectural and stack words after each call. All matched. The profile weights determine site choice; absolute mission speed requires the full task-throughput comparison.

| Case | Qualified pairs / attempts | Throughput change, 95% interval | First-attempt change |
|---|---:|---:|---:|
| Traffic-weighted mix | 12 / 18 | +42.16% [+40.64%, +43.69%] | +41.69% |
| ChibiOS queue predicate | 12 / 15 | +53.43% [+52.21%, +54.67%] | +54.30% |
| Compass state array index | 12 / 21 | +56.30% [+55.45%, +57.14%] | +56.02% |
| Priority array index | 12 / 17 | +22.66% [+21.39%, +23.95%] | +23.12% |
| Compass availability | 12 / 16 | +27.50% [+26.63%, +28.38%] | +27.58% |
| Signed parameter load | 12 / 16 | +29.45% [+27.64%, +31.28%] | +29.75% |
| Notch-filter enable field | 12 / 22 | +28.72% [+27.82%, +29.62%] | +28.31% |

The endpoint is completed calls per vCPU second. Each case has twelve balanced pairs. The original gates required zero major faults, at most 5% runnable delay, at most 1% memory pressure, at most 20% sibling activity and at most a five-percentage-point sibling difference within a pair. All cases retained their original 12-block order and used complete pair replacements.
