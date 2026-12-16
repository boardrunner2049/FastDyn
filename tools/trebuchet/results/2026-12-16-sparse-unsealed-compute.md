# Sparse unsealed replay on 64-frame FreeRTOS Compute

The sparse unsealed raw cache used **7.62% more vCPU time** than the exhaustive sealed raw cache on the three held-out inputs. Once the unsealed cache had seen the same input, replay took **8.81% less vCPU time** than its first encounter. A direct address-and-context index removed the bucket walk. Its measured effect on vCPU time relative to hash lookup was **+0.48% [−0.80%, +1.37%]**.

## Released QEMU

| Mode | Median vCPU time between firmware markers |
|---|---:|
| Ordinary uncached treb-wip | 7.06 ms |
| Exhaustive sealed raw cache | 2.72 ms |
| Sparse unsealed raw cache, first encounter | 2.85 ms |
| Same unsealed cache after one run of that input | 2.64 ms |

The sealed cache contained 19,866 TBs. The sparse cache contained 1,030 TBs captured on three separate training inputs (seeds 101–103). Each measured run used a fresh private copy. For the repeat-visit control, a prior run of the specific held-out input populated that copy. First-encounter unsealed versus sealed was +7.62% [+5.75%, +8.57%]. First-encounter unsealed versus uncached was −59.13% [−59.80%, −58.68%]. Repeat-visit unsealed versus sealed was −2.14% [−3.03%, −0.67%]. Percentage changes use within-block pairs. The table shows absolute medians across inputs and cores.

## What ran inside the vCPU window

QEMU's jump cache and live TB table serve existing translations first. A miss there reaches SuperCache. The released unsealed lookup checks candidates from a hash bucket. The experimental direct index selects one of five execution contexts and indexes a halfword array by physical instruction address. These PC-relative TBs all store zero for the normalized virtual PC. Two physical addresses each require two contexts. An empty slot goes straight to normal JIT. An occupied slot nominates one TB for the existing key, invalidation, second-page and guest-byte checks. The fixture-specific index occupied 39,060 bytes. [QEMU dispatch](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/accel/tcg/cpu-exec.c#L201) · [SuperCache lookup](https://github.com/boardrunner2049/qemu/blob/3ecddb2a96e3fb234706c2c1476bc7e5785e8837/tcg/supercache.c#L4473)

| Held-out seed | SuperCache lookups | Candidates checked, hash | Candidates checked and restored, direct | Empty slots, direct | TBs appended, either lookup |
|---|---:|---:|---:|---:|---:|
| 201 | 494 | 535 | 482 | 12 | 10 |
| 202 | 508 | 549 | 496 | 12 | 10 |
| 203 | 544 | 555 | 501 | 43 | 33 |

Untimed, marker-delimited probes counted the same successful restores for both algorithms. Switching to direct indexing saved 53–54 candidate checks per input. Under default validation both algorithms hashed guest code once per successful restore. The existing immutable-firmware setting removed those guest-code hashes on this fixed image. With the hash lookup held constant, the resulting change in window vCPU time was −0.34% [−1.47%, +1.01%].

An empty slot still incurs JIT translation. The released unsealed mode can also record a newly translated TB while the firmware is running. A separate same-binary control kept newly translated TBs in process memory with guest-code validation enabled. With hash lookup fixed, its vCPU time changed by −2.93% [−3.68%, −1.28%] versus recording misses. With misses kept in memory, direct versus hash lookup changed vCPU time by −0.67% [−1.25%, +0.29%]. These controls distinguish the cost of handling a miss from the cost of finding an empty slot.

## Measurement

The score is the CPU time consumed by the host vCPU thread from the firmware's `benchmark_start` to `benchmark_end`, including translation and restoration inside that interval. The earlier `guest_ns` field used a monotonic wall clock. Whole-process CPU, startup, shutdown, disk flush time and clock time spent descheduled are outside this score.

All arms ran the same 64-frame, single-pass Cortex-M3 Compute workload with a 25 MHz clock, 32 IRQs and single-thread TCG. Each four-arm comparison used 96 balanced blocks across four pinned cores and seeds 201–203. Every timed launch reproduced all 16 expected output words. Warm-ups and counter probes were excluded. Each interval is a 95% paired bootstrap interval for the median log ratio, resampled 20,000 times within core and input. [1,152 scored launches](2026-12-16-sparse-unsealed-vcpu.csv)

Timing used the released plugin's existing clock reads. Before the first read, a one-shot debugger breakpoint verified the vCPU execution stack and selected Linux `CLOCK_THREAD_CPUTIME_ID` at both call sites in process memory. No breakpoint or counter probe ran between timestamps in scored launches. The release plugin SHA-256 begins `ccbf115506f0`. Its clock selectors sit at `benchmark_start+0x32` and `benchmark_end+0x29`. The QEMU executables and on-disk plugin retained their captured signatures. The CSV labels the release first-encounter cache `warm` and repeat-visit cache `covered`. In the diagnostics, `idx` selects direct indexing, `-immutable` enables the immutable-firmware setting for this fixed fixture, and `-jit` keeps misses in memory. Lookup and recording comparisons used matched diagnostic executables and separately captured raw caches. This study covers generic raw caches on this workload. SCOPT O4 was outside the comparison.
