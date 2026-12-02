# Expanded allocator census — 2026-12-02

The expansion executed **138 distinct firmware binaries**. **59 binaries passed
their declared behavior checks**, covering **66 workloads in all three
repetitions**. Of those workloads, **27 exercised tracked allocation APIs**.
There are **two independent product families**, ArduPilot and PX4. This is a
broad RTOS application census with two product case studies, not evidence from
138 independently developed products.

The result supports a narrower hypothesis: page isolation can have a modest
absolute cost when an execution epoch performs relatively few successful
allocations. It does **not** establish uniformly low overhead across firmware.
Small request sizes alone do not establish that claim. Cumulative allocation
count, larger requests, reallocations, epoch length and backing reclamation
remain important.

## Scope and denominator

| RTOS | Binaries executed | Workloads verified in all 3 runs | Verified workloads with tracked allocation calls |
|---|---:|---:|---:|
| Zephyr | 85 | 50 | 14 |
| RIOT | 50 | 6 | 3 |
| NuttX, including PX4 | 2 | 9 | 9 |
| ChibiOS / ArduCopter | 1 | 1 | 1 |
| **Total** | **138** | **66** | **27** |

The eight NuttX application workloads share one firmware binary. Repetitions,
build variants and that application's eight commands do not create independent
firmware projects. The earlier FreeRTOS, ThreadX and RT-Thread pilot remains in
[`results/`](results/); combined profiler coverage now spans seven RTOS families.
This expansion itself exercised the four families in the table.

Selection included all 143 Zephyr sample directories in the selected MPS2 plan,
one configuration per directory without examining heap activity, and all 77
tracked RIOT example Makefiles for micro:bit. Zephyr produced 85 ELFs; 58 cases
did not build after hardware/configuration filtering. A Twister retry overwrote
individual filter reasons, so the inventory preserves that missing information.
RIOT produced 50 ELFs, 26 build errors, and one successful component-only build
without a runnable ELF. Additional board discovery is not included as evaluation.

There are 435 primary executions: 198 verified, 225 with insufficient workload
evidence, and 12 guest failures. The 12 failures belong to four RIOT examples:
three NimBLE examples and `unicoap_message`. No failure or silent boot becomes a
zero-allocation success. The raw export retains 492 executions including 57
superseded attempts. Later declared workloads replace earlier ones even when
they fail; the summary never chooses the best repetition.

The verified cohort contains 55 upstream samples, eight NuttX applications,
one explicit LED control and two product missions. Many samples use static
storage. The 39 workloads with no observed allocation entry are not evidence
about active guarded-heap cost, nor proof that every possible custom allocator
was covered. Full rows, missing symbols and API layers remain in the manifest.

## Allocation calls

These are **entry attempts**, including failed operations and zero-size calls.
They are not successful-object counts. Each row refers to one API. Nested
layers, `realloc` and its internal `malloc`, and wrapper aliases must not be
added together. Counts include boot. Fixed command sequences have stronger
denominators than bounded host-wall windows.

| Workload | Entry | Calls per run, median [range where variable] | Declared operation |
|---|---|---:|---|
| ArduCopter 4.6.2 | `chHeapAllocAligned` | 293 | Full flight mission through landing/disarm |
| PX4 1.17.0 | `malloc` | 543 [543–545] | Full flight mission through landing/disarm |
| PX4, lower layer | `mm_malloc` | 1,127 [1,127–1,129] | Includes callers not represented by libc `malloc`; overlaps other APIs |
| NuttX JSON | `malloc` | 2,496 | Ten parse/serialize demo invocations |
| NuttX JSON | `realloc` | 120 | Same ten invocations; separate API |
| NuttX Lua | `realloc` | 5,270 | Ten interpreter invocations, each constructing 100 tables |
| NuttX TIFF | `realloc` | 591 | Generate and verify a 198,904-byte TIFF file in `/tmp` |
| NuttX pipe | `mm_malloc` | 101 | Transfer/redirection tests report success |
| NuttX `system` | `mm_malloc` | 231 | Run recursive filesystem listing and check status zero |
| RIOT Lua | `tlsf_malloc` / `tlsf_realloc` | 116 / 227 | Upstream Lua program completes; separate nested APIs |
| RIOT MicroPython | `gc_alloc` / `gc_realloc` | 104 / 10 | Four REPL commands, including a verified arithmetic result |
| RIOT C++ | `malloc` | 3 | Vector construction/content demonstration |
| Zephyr threads | `k_malloc` | 149 [148–151] | Upstream thread behavior, 15-second host observation |
| Zephyr dynamic zbus | `k_malloc` | 16 | Channel publication/subscription assertions |
| Zephyr socketpair | `k_malloc` | 6 | Three socket pairs exchange data and report success |
| Zephyr hash map | `realloc` | 195,835 [130,844–199,348] | 15-second host window; repeated capacity failures included |

Among the 27 active workloads, the median **busiest allocator entry** has 33
calls; 16 have at most 100 and 23 at most 1,000. This is an unweighted
application-level descriptive statistic, not a total allocation count or a
population estimate. The corpus is clustered by upstream project and selected
for supported execution platforms. It does not support confidence claims about
arbitrary embedded products.

![Per-workload allocator-entry counts](expanded_results/calls.svg)

RIOT illustrates a coverage trap: its Lua example uses TLSF and its MicroPython
example uses a language GC. Looking only at libc would miss their allocations.
Several TLSF calls have size zero; they cannot all be treated as fresh payload
allocations. Slab/memarray APIs whose size is not an argument report unknown size.
Inlining and unsupported custom pools remain explicit limits.

## Memory interpretation

Most requests in the two product `malloc`-equivalent rows are small:
282/293 ArduCopter requests and 502/543 median PX4 `malloc` requests are below
4 KiB. However, ArduCopter has 11 requests above 4 KiB, and PX4 has seven,
including a 128,528-byte request. NuttX TIFF is a stronger counterexample:
577 of its 591 `realloc` requests exceed 4 KiB, reaching 199,008 bytes.

For an explicitly chosen entry layer, the profiler computes
`sum(align_up(positive_requested_size, 4096))`. This is a conditional payload
projection **if those requests succeed and each receives a fresh span**.
It excludes guards, metadata and mapping costs; it does not establish live
memory, successful lifetimes or actual sanitizer RSS. Realloc may extend in
place under the original allocator, and failed requests consume no new object.

| Entry/workload | Conditional cumulative payload projection |
|---|---:|
| ArduCopter `chHeapAllocAligned` | 1.273 MiB |
| PX4 `malloc` | 2.270 MiB |
| NuttX JSON `malloc`, ten invocations | 9.750 MiB |
| NuttX Lua `realloc`, ten invocations | 20.586 MiB |
| NuttX TIFF `realloc`, one image | 56.918 MiB |

The hash-map sample makes many unsuccessful requests against its small heap.
Multiplying its 195,835 attempts by a page and calling the result measured
memory would be wrong. Returning successful results from a replacement allocator
could also change its execution history. Entry profiling cannot resolve that
counterfactual.

Separate sampling of the **original allocators with profiling enabled** found:

| Product | QEMU peak RSS, median [range] | Whole execution-tree peak PSS, median [range] |
|---|---:|---:|
| ArduCopter | 52.746 [52.641–52.855] MiB | 309.371 [307.215–309.590] MiB |
| PX4 | 73.168 [73.164–73.234] MiB | 353.427 [352.597–355.933] MiB |

The execution tree includes the Python frontend, QEMU, MAVProxy and mission
helpers while QEMU is alive. RSS uses sampled kernel high-water marks; aggregate
PSS is sampled and can miss a final peak. These are context measurements, not
sanitizer-versus-baseline comparisons. The conditional payload estimates above
must not be advertised as measured whole-process percentage overhead.

The actual guarded-memory comparison is still the
[FreeRTOS queue sweep](README.md#guarded-allocation-scaling). At 70, 646, 6,406
and 32,006 successful allocations per epoch, whole frontend/QEMU PSS increased
by **0.69, 3.01, 25.42 and 126.98 MiB**, respectively: **0.6%, 2.7%, 22.5% and
111.7%**. Peak live objects stayed at seven. The current backend retains revoked
backing; cumulative allocations, rather than peak live objects alone, explain
that growth. Inaccessible guards consume address space without equivalent
physical backing. Preallocating bins can reduce allocator work, but reserving
or committing a pool does not by itself eliminate this cumulative cost.

## Reproduction, exclusions and limits

Use [Campaign.md](Campaign.md) for pinned source/toolchain prerequisites, build,
run, input and export commands. No new firmware, downloaded source tree, FMU,
build cache or console log is committed. The products use pre-existing tracked
ELFs. Replacing those requires the existing slicing/ABI preparation procedure.

Measurements began from FastDyn `4c30c448a986374bf94d7bff10fd3dc7de782504` plus
the profiler/runner changes in this delivery, with QEMU
`2e22c0b9d9c813eb10747fb5a22dde364e83374d`. This expansion changes no native
runtime or QEMU code. The earlier ordered QEMU patch handling remains intact.
Final raw data includes source and firmware hashes, entry manifests, counts,
workload evidence, status, repetitions and product memory samples. Older sample
runs lack runner/QEMU-binary hash fields introduced later; this is disclosed
rather than reconstructed as contemporaneous metadata.

The primary selection order is recorded in `expanded_results/metadata.json`:
Zephyr base → longer/source-derived exercises → corrected serial dialogues;
RIOT base → subfolder attempt → corrected MicroPython startup;
NuttX applications; product campaign → PX4 rerun. The UART harness connects
before guest start so an initial prompt is not lost. Unsupported shell/device
interactions remain unverified. The final PX4 rerun follows three explicit
preflight failures caused by `cargo` missing from `PATH`; it completed all three
missions after activating the existing Rust toolchain.

Additional exploratory attempts are not primary data: the initial GNU-Newlib
Zephyr build, an earlier thread-based launcher with shutdown races, Rover/Plane
configuration/mission attempts, and Ethernet connectivity diagnostics. The
network diagnostics exposed a missing slirp build dependency, then still failed
to complete HTTP requests after adding that dependency and matching the guest
network configuration. Network startup messages are not counted as completed
network workloads. Rover timed out; the unfinished Plane diagnostic was
explicitly interrupted. None is a verified product case study.

The runs were diagnostic and sometimes concurrent with preparation work.
Bounded host-wall intervals therefore have variable operation counts. Recorded
wall times include startup and shutdown but are **not** a runtime-overhead
benchmark. There is no new broad-corpus sanitizer-speed or warm-supercache claim.
Existing optimized paths were not disabled to obtain the allocation profiles.
No ordinary load/store instrumentation was added: the change adds allocator
entry descriptions and host-side campaign code only.

Validation passed: 440 unit tests, guest ABI/arithmetic checks for libc, Zephyr and RIOT, and the required
minimal FastDyn run. All 66 verified workloads passed their operation evidence
in each of three repetitions. The profiler remains opt-in. Guarded UAF/OOB
replacement and complete leak-root support remain validated for the existing
FreeRTOS target; this census does not imply those features now support every RTOS.

Files: [`runs.jsonl.gz`](expanded_results/runs.jsonl.gz) holds compact final
measurements, [`entries.csv`](expanded_results/entries.csv) gives per-entry
medians/ranges, [`inventory.json`](expanded_results/inventory.json) retains the
selection denominator, and [`summary.json`](expanded_results/summary.json)
records the deduplicated outcome counts.
