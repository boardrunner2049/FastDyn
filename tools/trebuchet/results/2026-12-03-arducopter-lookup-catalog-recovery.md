# Restoring the full scopt configuration in six ArduCopter comparisons

Six registered experiments required `--lookup-state-reuse` on both sides. Eight distinct QEMU executables supplied those arms. None retained any of the 32 callable ARM lookup-state wrappers after the two-source-file LTO link. All 99 LLVM helper-specialization objects were present. They implement a separate optimization and could not satisfy the lookup-state binding.

The first affected comparison was the ARM lookup getter (ID 28). ARM firmware-slot prefetch (30), predicate ordering (31), the combined getter/slot/mask configuration, per-CPU mode flags (32), and joint mode flags/scalar firmware hit (32+33) inherited the same link problem. The optimizer checks the capture-matched ELF before its public linker can run. With the registered flag enabled it rejects the missing functions. The six original setups produced **zero qualified whole-mission comparisons**. Their independent native component measurements and the older, published non-LTO mission artifacts have separate identities. The original broad-memory O4 artifact rebound 2,142 lookup sites, the cold-fill assertion experiment rebound 2,153, and the by-reference lookup experiment rebound 2,121.

### Fresh comparisons

Every original ELF was first rebuilt byte-for-byte using its recorded link command and native inputs. The replacement build retains the offline-callable lookup functions via one externally rooted lookup catalog. Each independent comparison keeps its registered firmware, options, scheduler-workload mix, eight paired block seeds and ordering, and timing quality criteria. Each of the eight replacement ELF identities gets its own pure capture and O4 qualification. A downstream trial can share a previously qualified control with the exact same executable and cache.

| Mission comparison | Original control → candidate (SHA-256 prefixes) | Replacement control → candidate |
|---|---|---|
| 28, ARM getter | `6496c2af67c2` → `d0871869ca36` | `d61165e9ab06` → `cc18089cd54c` |
| 30, firmware-slot prefetch | `3fd0e325da93` → `5eab3e20d038` | `5d23b71222f4` → `de5940fdeb98` |
| 31, ARM predicate order | `5eab3e20d038` → `da006c68f9f8` | `de5940fdeb98` → `4721b00897a3` |
| 19+30+31 versus 30 | `5eab3e20d038` → `9b66f77a14a4` | `de5940fdeb98` → `ee41b876db5c` |
| 32 versus 19+30+31 | `9b66f77a14a4` → `3b4cbbe32ff1` | `ee41b876db5c` → `0f80e31a27b9` |
| 32+33 versus 19+30+31 | `9b66f77a14a4` → `7e7bc462b6b7` | `ee41b876db5c` → `c9eea75c6a02` |

### What was checked before launch

Each final ELF exported the versioned lookup catalog. The native verification checked the 32 distinct executable function addresses, name strings, 64 relocation records, null terminator and loader read-only protection on the catalog. On a true Cortex-M4 guest capture, scopt authenticated all 32 functions against the executable, runtime mapping and CPU layout. The public linker rebound eight warm lookup sites. Six used fixed Thumb state and two preserved the live Thumb bit. All eight executables replayed the guest successfully. Separately, each retained the code and resolved references for all 99 LLVM helper specializations, and the eleven data-memory helper instruction streams agreed with their original registered binaries after normalizing relocations.

The fresh coordinator started at 12:31 UTC on December 3. The whole-mission endpoint remains paired throughput across 83 active ArduCopter callbacks. Before timing, each arm must publish the full O4 cache with successful lookup-state rebinding, helper specialization, TB-chaining and four WHOPR partitions, then complete the five-waypoint sealed mission with all 14 regions active. Full hashes, per-ELF fixture receipts, invalid setup records and immutable new design identifiers are recorded under the local study directory `/workspace/lookup-catalog-recovery`.
