# Memory use during offline helper analysis

On a fixed sample of 384 translation blocks from the four-callee ArduCopter capture, sharing immutable register and EFLAGS sets reduced median peak compiler-process RSS **30.9%**, from 121.8 to 84.1 MiB. The old and new builders produced the same 1,153 analysis results and dependency hashes for all four Python hash seeds. This measures offline compilation. Guest task throughput is a separate endpoint.

## What the compiler retained

The O4 native inliner requests `native-callees` for each translation block. That analysis requests `host-calls`, which requests `hostops`. The pass manager keeps these analysis results until it finishes its native stage. Each decoded host instruction stores five immutable sets describing the registers it reads, writes or partially writes and the flags it reads or writes.

On two complete ArduCopter captures the monolithic compiler stalled while releasing its temporary pass manager before native package publication. For the four-callee capture, two interpreter samples taken five minutes apart placed the top three frames at the same bytecode offsets. At the final sample the kernel reported 4,736,836 KiB (4.52 GiB) of swap for that worker. About five CPU seconds accrued over twenty wall minutes. The unchanged compiler released the sampled, memory-resident HostOps in about 22 ms. These observations identify a large teardown made expensive by paging. They do not give a whole-firmware compile speedup.

A seeded uniform sample of the four-callee capture's 52,958 public records produced 31,993 host instructions. Their 159,965 register and flag sets had **74 distinct values**, with 103,501 separately allocated empties. The sets occupied 36.89 MiB of the 52.75 MiB of reachable HostOps payload. The corresponding host-call payload occupied 0.68 MiB. Sharing equal sets eliminates approximately 36.87 MiB of duplicate data in this sample. The object walk de-duplicated by object identity within each reported payload and excluded shared type and enum objects.

The builder now keeps at most 256 distinct immutable register or flag sets for reuse. The cache key contains only the set of names. It holds no translation block, snapshot, analysis result or runtime object. Eviction changes which object holds an equal value. The analysis result types, dependencies and serialization remain the same. Regression tests exercise independent cold and warmed analyses, a 512-value churn sequence and identical analysis hashes after object reuse. [HostOps implementation](../../scopt/scopt/analysis/hostops.py) · [Regression tests](../../scopt/tests/unit/test_hostops.py)

## Matched sample

Four matched fresh-process pairs alternated which builder ran first. The sample seed was 37170, and Python hash seeds were 102–105. Every process evaluated the complete per-unit dependencies through `native-callees@2` on the same sampled IR. The sample had no external native image manifest. Its HostOps and host-call analysis are independent of that manifest. The hash check covered result identities and the transitive dependencies recorded for every cache entry. All four pairs also agreed across seeds.

| Median across four runs | Original | Shared |
|---|---:|---:|
| Peak process RSS | 121.8 MiB | 84.1 MiB |
| Process CPU time including analysis and teardown | 7.45 s | 6.50 s |
| CPU time to dispose of the analysis store | 21.8 ms | 10.3 ms |

The peak RSS range was 120.5–121.8 MiB originally and 83.2–84.4 MiB with sharing. The compiler shared a physical core with an independent process during part of this diagnostic. CPU times are observational. A complete 17,174-record FreeRTOS compute O4 publication is queued for comparison with the existing byte-verified native and WHOPR artifacts.

## Full O4 output check

A separate complete FreeRTOS Compute publication covered 17,165 public TBs, 70 WHOPR regions and 8,571 private member copies. The reference used the original analysis builder and public helper-call relaxation. The run with shared sets also executed a private-call proof that admitted zero changes. All preceding pass edit digests and affected units agreed, including the 10,086 public helper calls. Both compiler runs produced the same native snapshot and the same 35,405,128 cache bytes (SHA-256 `247bad4c8c9ae65eb67bdc66f6f8644a18b8d8337e5bfbe55b0ccf54da2392c9`). This capture had no native helper splice. The queued 17,174-record control covers a capture with an actual splice.
