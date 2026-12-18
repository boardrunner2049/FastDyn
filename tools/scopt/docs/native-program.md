# Native whole-program optimization

FastDyn's cache image remains the executable program. Captured instruction spans, recovery rows, patch provenance, helper bindings, translation keys, link slots and per-image environment layouts accompany that image. The initial target is Cortex-M3 Thumb firmware running under an x86-64 QEMU host binary. Profiles rank candidates. Variant admission uses a checked predecessor fact or a value guard on the physical incoming path.

The native program runs the `host-inline` pass in faulting splice mode by default. Its `local-scalar-cleanup` and
`specialize-edges` stages now require an explicit `--enable` for each pass. Archived
benchmarks used the defaults of their recorded revisions. To reproduce their original
pass sets, use those revisions or explicitly enable the stages they exercised.

## Reproduce the measured fixtures

Use an x86-64 Ubuntu build environment with Python 3.12, the dependencies from the host-inline source lock and the editable scopt installation. Run at the FastDyn repository root. The driver builds the pinned runtime, recreates the RBIT capture, runs existing warm/identity/B3/B4/splice arms, and generates a separate executable specialization fixture. The small specialization fixture uses an explicit 64 KiB global code-growth limit. Every newly published arm receives static validation and a two-input held-out execution check.

```bash
source scopt-env/bin/activate
export LLVM_PROJECT_SOURCE_ARCHIVE=/path/to/llvm-project-20.1.2.src.tar.xz
export SCOPT_NATIVE_BUILD_ROOT=/path/to/scopt-native-build
tools/scopt/scripts/reproduce_program.sh /tmp/scopt-program-run
```

Set `SCOPT_RUNTIME_BUILD_EVIDENCE` to a previous bootstrap's `build-evidence.json` to reuse its QEMU and plugin after checking their hashes, dependency versions and runtime source lock. Captures, layout, profiles and validation run again in the new directory. A previously built locked bridge can be selected through `SCOPT_HOST_INLINE_BRIDGE`. On the Apple Silicon development host, Rosetta's x86 runner disagrees with the arithmetic auxiliary-flag oracle. Set `SCOPT_QEMU_USER_ORACLE=/usr/bin/qemu-x86_64` to run a separately identified x86 TCG V18 differential test. This setting changes the self-test engine. Firmware timing still uses the recorded system QEMU and FastDyn plugin. Inspect the oracle's engine, binary hash and version in its JSON record.

To use an existing qualified state-forward or ordinary-edge fixture, run these commands with its corresponding EnvLayout, v6-capable QEMU, plugin and native bridges. The composed command publishes the splice, reimports **all** derived SCM chunks, runs specialization and cleanup on that generation, and selects legal placement using effective unit sizes. It checks for a real v6 link and variant and a moved TB before launching the original-input V10 comparison.

```bash
export SCOPT_FASTDYN_SRC=$PWD FASTDYN_ROOT=$PWD
export SCOPT_LLVM_LAYOUT_BRIDGE=$SCOPT_HOST_INLINE_BRIDGE
python tools/scopt/scripts/bootstrap_global_specialization.py --fixture state-forward \
  --qemu "$PWD/third_party/common/qemu/build/qemu-system-arm" \
  --plugin "$PWD/build/libfastdyn.so" --work-dir /tmp/state-forward
python tools/scopt/scripts/compose_program.py /tmp/state-forward /tmp/state-composed
python tools/scopt/scripts/benchmark_passes.py /tmp/state-forward \
  tools/scopt/pipelines/global-region-llvm.toml /tmp/state-pass-cost \
  --post-splice /tmp/state-composed --params /tmp/state-composed/params.json --pairs 5
```

The normal optimizer entry point accepts the same snapshot and standard pass switches. The native stage is materialized, validated and reimported internally. Its artifact ID, original and derived snapshot IDs, and pass ledger appear under `native_stage` in the JSON response.

```bash
w=/tmp/state-forward
snapshot=$(python -c 'import json,sys;print(json.load(open(sys.argv[1]))["snapshot"])' "$w/baseline.json")
export SCOPT_ENVLAYOUT_PATH="$w/envlayouts"
scopt optimize "$snapshot" --pipeline native-program --store /tmp/scopt-native-store \
  --runtime-identity "$w/runtime-identity.v2.json" --elf "$w/guest.elf" --prep "$w/prep" \
  --profile "$w/profile/merged.profile.json" --params /tmp/state-composed/params.json --json
```

For the configured inliner alone use `--only host-inline`. For a full-pipeline ablation use, for example, `--disable region-state-forward`. The splice pass can admit two independent integer callsites in one TB with `max_sites_per_unit=2`. Translated helper frames and guest control-flow entry contracts have separate admission and validation rules.

### Choosing a host-inline mode

`host-inline` is one registered pass. A bare `--pipeline host-inline` keeps the original island behavior. Use a comma-separated list to select the code shape, fault handling, or depth:

| Selector | Behavior |
| --- | --- |
| `host-inline=splice` | Copy supported nonfaulting integer helper bodies into the caller. |
| `host-inline=faulting` or `host-inline=splice,faulting` | Also admit supported exception-capable helpers. On the audited ARM UDIV build this includes its precise exception path. |
| `host-inline=extreme` | Attempt every captured call site at depth one and require full coverage. |
| `host-inline=3-level` or `host-inline=splice,4-level` | Splice supported nested calls up to the requested depth and keep eligible edits. The outermost inlined callee counts as level one. |
| `host-inline=extreme,faulting,4-level` | Request full site coverage, exception-capable inlining and up to four levels. |
| `host-inline=maximal` | Exhaust each certified acyclic wrapper chain, attempt every eligible cold or hot site, and publish the proved subset. See `host-inline-maximal.md`. |

For example, run these on an imported snapshot and its training profile:

```sh
scopt optimize "$snapshot" --pipeline host-inline=splice,faulting --profile "$profile" --store "$store"
scopt optimize "$snapshot" --pipeline native-program --only host-inline=splice --store "$store"
```

Use any positive integer for `N` in `host-inline=N-level`. An explicit `host-inline=1-level` can splice a framed callback and keep its nested call. At higher depths, each nested callee must qualify for inlining. The coverage receipt records the depth reached in `frame_expansion_depths_applied` and the requested ceiling in `frame_expansion_depth_limit`. Add `extreme` to request full coverage of the captured call sites.

`maximal` is the aggressive certified setting, not an unlimited emitter. It selects the
existing audited ceilings, enables faulting and compact-frame handling, uses a depth
that cannot truncate a verified finite chain, and keeps eligible edits when unrelated
calls are unsupported. It cannot be combined with `N-level` or another mode.

The recursive path handles x86-64 FastDyn callbacks whose stack frames each wrap one direct call. It checks the bytes of every function in the chain against the captured plugin, including the final register-only function or recognized benchmark timer. The timer retains its external `clock_gettime` call. Per-unit and total code-growth budgets still apply to the generated splice. Integer TCG helper splices and the ARM UDIV exception path keep their existing eligibility rules.

TOML pipeline entries and `--params` files accept the same settings on the canonical pass. For example, `{"host-inline":{"mode":"extreme","allow_faulting":true,"max_inline_depth":4,"allow_partial":true}}` requests up to four levels and publishes the verified subset. Existing invocations of `host-inline-splice` and `host-inline-extreme` retain their historical settings, including exception-capable inlining. New built-in pipeline receipts use the pass name `host-inline` and record the selected parameters.

To build a five-frame test plugin from the FastDyn checkout and capture its workload with the existing QEMU build, run the command below with a fresh work directory. The capture can exercise `host-inline=3-level` and `host-inline=4-level` from the same starting cache.

```sh
scopt-env/bin/python tools/scopt/scripts/bootstrap_depth2_canary.py --levels 5 --work-dir /tmp/scopt-five-frames
```

### Native helper splice coverage

On x86-64 SysV, a pure QEMU helper can take zero through six signed or unsigned 32- or 64-bit integer register arguments and return a 32- or 64-bit integer. The pass keeps the caller's argument setup and copies the verified register-only helper body at the CALL. Local branches can target other instructions in the body or its single final near RET, which becomes fallthrough. When argument forwarding is proven, the pass can also fold the caller's load into the first result register. The bridge and an independent decoder both check the instructions. The default upper limit on source helper size is 256 bytes with a profile and 160 bytes without one. Explicit size limits still apply.

On the audited x86-64 QEMU image, `udiv_mode="auto"` copies **all paths** of the ARM unsigned-division helper. Nonzero division falls through into the caller. A zero divisor reads the Cortex-M guest configuration and either returns zero or calls QEMU's original `raise_exception_ra`. The inlined code passes the host address of the remapped guest continuation to the exception routine and preserves its argument registers and stack alignment. QEMU maps this host address back to the faulting guest instruction through its normal TCG search table. The full form requires the audited executable and source bytes. Other matching UDIV builds can use the guarded form, which retains the original helper call on zero.

After splicing, the optimizer follows the caller's native control flow to test whether RDX, RCX, RSI and RDI are read before being redefined or reaching a verified TCG exit. If all four are dead, it removes four XORs from the nonzero arm and keeps the last XOR to reproduce the flags. This drops eight executed instruction bytes. The original QEMU binary uses `-fzero-call-used-regs=used-gpr`. A cleaned splice can leave previous values in those four physical host registers after the former helper boundary. Use `full` or `guarded` to retain the explicit clearing.

The guarded lowering also accepts the compact QEMU implementation ending directly
in `div ecx; ret`. It copies that exact nonzero arm. Zero still calls the original
helper with the remapped return PC. The reciprocal-29 and register-clear rewrites
require the register-clearing source shape.

To isolate UDIV, use a host-inline pipeline with
`params = { mode = "faulting", allow_faulting = true, udiv_only = true }`.
This native-only path needs the matching QEMU image and EnvLayout. It runs
without an LLVM fragment bridge. The O4 selected-root helper policy is separate.

On the FreeRTOS Packet capture, the isolated pass spliced seven UDIV sites
and added 112 bytes of host code. Training counted 96,852 calls to those
sites and zero to the other 16 captured UDIV sites. A separate breakpoint
replay for each site confirmed all seven copied nonzero paths ran inside
the measurement window. A matched sealed replay used the same
firmware, input and runtime for both arms. Across 12 randomized paired blocks,
median native execution was 1,084.3 ms with the pass disabled and 1,078.9 ms
with it enabled. The median paired speed ratio was 1.0064× (bootstrap 95%
interval 0.9908–1.0155×). Running the disabled artifact against itself gave
1.0057×. This comparison supports keeping the compact lowering available as
an option. It does not establish a Packet throughput improvement.

| `udiv_mode` | Exception path | Post-inline register cleanup |
| --- | --- | --- |
| `auto` (default) | Full body on the audited QEMU image, guarded splice on other supported builds | Applied when the caller proof succeeds |
| `full` | Require the audited full body | Disabled |
| `cleanup` | Original helper call for zero | Applied when the caller proof succeeds |
| `partial-cleanup` | Original helper call for zero | Individually omit each proven-dead register clear. Reimport checks the exact emitted sequence and repeats the proof on the linked continuation. |
| `guarded` | Original helper call for zero | Disabled |

Pass parameters can be supplied through `--params`. For example, use `{"host-inline": {"mode": "faulting", "udiv_mode": "full"}}` to measure the complete body with its register clears. In `auto`, the optimizer can try the smaller guarded form if the full form exceeds the remaining growth budget or cannot fit the caller’s encoding. The native pass produces its eligible candidates before any warm-cache timing selector is run. The selector compares an already published candidate against ordinary warm.

`scopt host-calls SNAPSHOT --coverage --artifact ARTIFACT` reports guarded sites in `guarded_inline_sites`. A full splice counts as a verified retirement of the outer helper and lists the nested exception call under `certified_exception_calls`. The `host-inline=extreme` mode separately checks complete coverage of its original site set. Use `allow_partial=true` to keep successful edits when other sites cannot yet be inlined. The dispatch helper `helper_lookup_tb_ptr` performs CPU-state updates and nested calls that require their own lowering and validation.

For the x86 TCG differential checker add `--selftest /path/to/current-hostsym-qemu.json` to both commands after generating the witness with `python tools/scopt/scripts/hostsym_qemu_oracle.py --out /path/to/current-hostsym-qemu.json`. Changing the proof kernel invalidates the witness. With `--fixture global-transitive`, the modified writer A, preserving B, and consumer C occupy different TBs. A guarded B-to-C private entry checks the assumed value before the optimized successor uses it. Its evaluation parameters set `min_pass_share` to 0.45 and `max_code_growth_bytes` to 65536 under `specialize-edges`.

On the bundled FreeRTOS example, `configs/minimal.toml` changes the LED-flash task argument to 3 and prints the value before ending at scheduler startup. `--pipeline local-scalar --enable local-scalar-cleanup` checks ordinary entries under that public entry contract. `--pipeline native-program --enable local-scalar-cleanup` also runs this cleanup on the generation consumed by whole-program planning. A pass that yields an unchanged cache image is marked explicitly by the prefix benchmark.

Ordinary `local-scalar-cleanup` refreshes host operations, the control-flow graph, and
liveness after each accepted rewrite. `max_rounds` and `max_patches` bound the work per
unit (both default to 64, with `max_rounds` following a supplied `max_patches`). Its
receipt counts analysis rounds and reports each unit’s stopping condition. A re-import of
an accepted ordinary-cleanup artifact gives a subsequent static-edge pass fresh source
identities when the two passes would otherwise compete for a changed unit.

For `specialize-edges`, `max_preserving_hops` sets how many consecutive static exits may
carry evidence for a guarded `r0 == 0` private entry. The default is one. Values two and
three require a certified writer and a full four-byte preservation summary at every
intermediate tail. The receipt links the source rows and effect-table identities. Edge
counts rank candidate paths and bound their possible activity. The final guard compares
the actual register value and branches to the existing fallback on a mismatch. Ordinary
entries retain their existing preconditions.

On a 53,006-TB ArduCopter snapshot, whole-program graph construction took 1.45
process CPU seconds with a shared destination index, down from 102.97 seconds
with a full snapshot scan per static exit. Both runs produced the same 117,292
edges in the same order. Dynamic exits can admit every covered general entry.
Applying that rule once per solve cut value analysis from 212.57 to 0.57 process
CPU seconds on the same graph, with identical results for all 53,006 entries.
The solver comparison covered every unit, used one root and supplied empty local
summaries to isolate the cost of computing general entries. Both measurements
cover offline SCOPT analysis.

## Pass ledger

| Family | Existing capability and gap | Implementation and method | Check and measurement |
| --- | --- | --- | --- |
| Capture coverage | Execution-driven capture misses unexecuted Thumb entries | Fixture QEMU patch calls the translation path at every declared halfword and context. The versioned coverage reader checks actual keys, source digests, capsule identity, roots and residual entries | Independent control capture, changing inputs/contexts, partial/complete V10 and live unarm |
| Whole-program decisions | Existing return specialization uses predecessor-local summaries | `analysis/program.py`, `global_values.py` and `passes/specialize_edges.py` use local native summaries, conservative joins, a versioned global plan and serial partitions. This adapts the LGEN/WPA/LTRANS organization | Full-key and value guards, V12–V19 including independent V14 entry proof, conflicting general entry, one versus three partitions |
| Native composition | Splices and v6 guards previously required separate outputs | `splice_layout.py`, `link.py` and derived SCM metadata retain the certified splice while linking a later guard and moving effective units | Exact byte correspondence, reimport, original versus combined V10 and layout ablation |
| Native integer cleanup | The previous region pipeline folds exact constants and removes dead operations | `native_region.py`, `native_integer.py`, and `region_cleanup.py` add bounded native known-bit/range, repeated copy/extension, redundant test and repeated environment-load patterns. The pass uses host register widths, liveness, barriers and full-CFG predecessor information | Local positive and counterexample tests, B3 HostSym and held-out execution. Compare `local-scalar` on ordinary entries or `native-scalar-cleanup` on variants |
| Frame cleanup after recursive inlining | Existing frame expansion emits the inner return-slot release even immediately before an outer LEAVE | `validate_sym/frame_cleanup.py` deletes redundant stack arithmetic and NOPs, then rebinds all retained references. A separate forward checker verifies the observable instruction stream and target identities | Mutated target and stack observer rejected. Compare framed depth two with `compact_frame` true/false |
| Environment state | B4 eliminates local dead syncs | `region-state-forward` uses the guarded variant entry and its current local state to remove an immediate store of the value already present in that exact environment field | V12 and V15, unknown helper and alternate-value tests, full pipeline with pass disabled |
| Private state DSE | Ordinary B4 checks baseline store liveness | `region-state-dse` checks exact private-path dead stores on the effective variant after branch folding. It recomputes the observer-aware store proof and binds the effect table | HostSym and private-variant proof, live/partial-write and faulting-helper controls, public entry and held-out V10 |
| Layout | Existing Pettis–Hansen ordering supplies a baseline | `native/scopt_native.cpp` directly calls LLVM 20.1.2 `computeCacheDirectedLayout`. The adapter supplies site offsets and checks the result before legal placement. B3 uses actual grown sizes | Checked relocation and reimport, FreeRTOS LLVM versus existing ordering, staged combined LLVM versus disabled ordering |

Native scalar and global dataflow algorithms here are scopt code. Upstream LLVM IR, LLVM MIR, and GCC GIMPLE/RTL passes require their respective program representations. The LLVM layout utility is direct upstream reuse. Compact frame removal reduces the emitted body when alignment permits. Same-length rewrites preserve offsets and can leave NOPs in place.

Measured per-pass and leave-one-out results, intervals, raw samples and run qualification are in the [benchmark report](native-program-evaluation/README.md).

## Reading the benchmark data

`benchmark_passes.py` builds a pipeline prefix after every pass and a leave-one-out pipeline for every pass. It checks warm cache admission, firmware output, runtime and input hashes. Separate output stores allow parallel offline preparation with `--jobs` (default two). The timing harness randomizes arms within each input/repetition block. `pass-effects.json` records speedup against the previous prefix and the full pipeline's speedup against its corresponding ablation. `timing/ratios.json` retains the raw paired guest BENCH intervals. The top-level ratios in each comparison are observed timing diagnostics. Comparisons with byte-identical cache images set `attribution.status` to `not_attributable` and omit a credited ratio and interval by recording null values. Different cache bytes make a comparison eligible for attribution. Interpret the observed ratio together with its paired interval and the changed pipeline stages. The first distinct variant can also introduce a guard or a clone, so the cumulative prefix sometimes changes more than one machine instruction. Independent ablations expose that interaction.

The source interval, artifact/pass outcomes, allocated and logical cache sizes, and offline resource use are distinct from the timed vCPU interval. A v6 sparse arena has a large apparent file length even on small fixtures. Results obtained through Rosetta use its host scheduling and code translation. Physical x86 performance requires a separate campaign on that host.

## Scope of the proof

The runtime retains entry checks, guest PC and interrupt accounting, memory access, callbacks and fallback dispatch. Reaching all TBs in a timing run is a warm-cache check. The complete producer establishes only the declared immutable-byte and translation-context domain. Reachability still includes public entries, interrupt roots and conservative unknown transfers. The state pass does not sink an observable store across a fault. General memory PRE, arbitrary native helper frames, physical register allocation, vectorization, and deletion of independently enterable TBs need stronger contracts. A symbolic timeout, refused binding, failed oracle, or unsupported native instruction interface is recorded separately from an applied transformation.

The composed cache benchmarks use partial-mode entry policy. Complete-mode evidence is tied to its producer capture. The coverage fixture separately qualifies and times a guarded specialization in both modes using its coverage-aware runtime. Details and the replay command are in `fixtures/translation-coverage/README.md`.

## Caller store deletion after native materialization

B4 can delete a dead caller store from a reimported TB that contains certified integer helper splices. The replacement uses the existing same-width NOP encoding. The linker reserves the complete emitted splice, including its padding, any widened branch and its padding, and the eight-byte retired helper pool slot. Each output capture must have a matching bound source SCM. Store liveness and HostSym equivalence still apply to the modified TB.

The regression in `tests/unit/test_native_caller_rewrite.py` constructs an ELF-bound synthetic caller, materializes its splice, then deletes two stores in successive generations. It relocates and reimports both outputs, checks the original helper certificate, and exercises refusal for protected bytes, missing metadata, a changed ELF offset, and a live store. Cloning, edits within the fragment, and cross-boundary rewrites need separate correspondence proofs. This regression supplies functional evidence only.

### Predicate specialization and CPU-state forwarding

In a private TB with certified predecessor facts, branch folding can replace a register SETcc with a byte constant, or CMOVcc with the selected register copy. A false 32-bit CMOV still clears the upper half of its destination. A known operand of AND, OR or TEST can determine the condition even when the other operand remains unknown. The pass retains memory-source conditional moves because they can fault on either outcome.

The local scalar pass can forward a four-byte CPU-state store into a later load from the same field using the original source register. It requires one native predecessor along the intervening path and stops at overlapping writes, register clobbers, callbacks and protected offsets. It can also remove a self-TEST when the preceding arithmetic instruction already produced all the observed flags. Its optional `max_units` parameter limits analysis to the hottest TBs by steady-phase entries when a profile is present.

On SQLite 3.45.1 running on NuttX 12.11.0, the comparison applied local scalar cleanup to the same 256 hottest public TBs in a 15,937-TB Cortex-M7 capture. The previous implementation removed 23 tests. The new implementation removed 28. The two caches differed in five TB bodies, and HostSym proved all five equivalent to their respective controls over every modeled path. Store forwarding contributed zero edits in this selection. The Cortex-M7 continuation guard did not admit private TBs, so this experiment measures only local scalar cleanup.

Each run created and indexed a tmpfs database of 249 countries, 312 time zones and 423 associations. The measurement covers the vCPU thread from submitting the creation command to its completion prompt. Boot, shutdown and subsequent verification are outside the window. Every run reopened the database, passed SQLite's integrity check and returned the same 423 joined rows as host SQLite. In 48 alternating matched pairs the means were 121.17 ms before and 119.12 ms after. The paired geometric speedup was 1.017× with a 95% paired bootstrap interval of 0.998–1.037×. This interval includes parity. [Per-pair vCPU measurements](native-program-evaluation/nuttx-sqlite-scalar.csv)

The snapshot ID was `f77dbdb18b1475314d313030f7ba49ebff405f14766f6284a202f0cc73849a13`. The cache SHA-256 values were `840ca902534991ad64816a672e9aadf2f3fddb1dd9d17d45e273871174637b85` before and `70974f848b7221e8d9715be53b9fa000347dca8a1cb15cd31c90176f10751433` after.

### Packed entry checks on NuttX

SQLite 3.45.1 on NuttX 12.11.0 imported 249 countries and 312 time zones from the IANA tables, committed the transaction and created a country index. The steady-phase profile recorded 8,413,849 TB entries. Blocks with no space after the record accounted for 2,824,448 entries with a recognized budget check. One two-instruction block in the guest C library's `memset` ran 792,094 times. Previous IRQ O4 had already applied four helper inlines in three blocks and specialized 176 helper calls. Its guarded return and static chaining passes reported an unsupported guest, and its constant propagation and branch folding passes had no variants to optimize on this capture.

The previous O4 rewrote 12,001 public budget checks in place. The profile-guided placement pass rewrote another 2,966 blocks covering 2,821,764 profiled entries. The original x86 entry reads a 32-bit word after the preceding block wrote its low 16 bits. The new entry reads the same 16 bits that were written and separately checks the pending-interrupt half. On x86 the matching widths allow store-to-load forwarding. Moving a block also changes code placement, so a separate control kept the original instructions at precisely the new addresses.

| Timed operation | Median ordinary warm / previous O4 / new O4 (ms) | New vs previous O4, 95% CI | New vs ordinary warm, 95% CI |
|---|---|---|---|
| SQLite import and index | 130.88 / 125.74 / 125.45 | 0.993× [0.951, 1.040] | 1.013× [0.976, 1.048] |
| SQLite `VACUUM` | 33.38 / 33.05 / 31.96 | 1.047× [1.019, 1.082] | 1.021× [0.987, 1.050] |
| NuttX `dd` database backup | 2.80 / 2.88 / 2.19 | 1.291× [1.181, 1.413] | 1.279× [1.176, 1.391] |

The backup used NuttX's `dd` to copy the 77,824-byte database between tmpfs files in 1 KiB blocks. One untimed copy warmed the command before measurement. Each run reopened the resulting database, checked its integrity and matched all 423 joined rows against host SQLite. The guest, QEMU binary, SQL inputs and QEMU options were identical across cache arms. Only the vCPU thread's scheduled time between sending the guest command and receiving its prompt was timed. Boot, cache loading, output verification and shutdown were outside that interval.

Each operation used 48 matched triplets, 24 on each of two pinned physical cores. All six arm orders appeared four times per core. Speedup is the geometric mean of paired vCPU time ratios. The intervals resample whole triplets within each core, with 10,000 bootstrap draws and no outlier removal. In an earlier independent measurement, compaction improved 1.025× over previous O4 [1.015, 1.036], while import remained inconclusive at 1.015× [0.997, 1.034]. With the block addresses held constant, the new instructions improved compaction 1.048× [1.030, 1.067] and backup 1.173× [1.095, 1.249]. The measurements cover two NuttX programs and one host. [Per-run measurements and arm order](native-program-evaluation/nuttx-packed-icount.csv)

The ordinary warm, previous O4 and new cache SHA-256 values are respectively `e4f6b051b278116a7faa0c3b853833fe3f69d7166f1aad3396da8afe5ac3f214`, `c43ae500ba779332d5cd419f7c5612ccfbd26dd9d8b4e851e3af9c45bec4323a` and `4d1de9b97cbee6f16ae585e9fb8166278048d349d5a0f5bf5b70d5be803fd916`. QEMU SHA-256 was `f43dd4458e6e7dd667ff9b55b34b96980614d063a44a8630404a5b2e3995b5e1`. The image used `mps2-an500`, Cortex-M7, single-threaded TCG and `-icount shift=4,sleep=off`. All three caches had the same logical file size. The new sparse cache occupied about 2.05 MiB more disk space than the previous O4 cache on this filesystem.

### Stock QEMU on the same NuttX image

Clean upstream QEMU 10.0.50 ran the same Cortex-M7 image with the same machine, TCG cache capacity, instruction counting and guest commands. The stock engine started each VM with an empty in-process translation cache. Import was the first SQLite command after boot. For compaction all arms created the database before timing. For backup all arms also completed an untimed copy before timing the next copy. The measured command includes translation work that the vCPU performs on first use. [Upstream source revision](https://github.com/qemu/qemu/commit/3e82ddaa8db260a232dbbbf488d8ac7851d124c5)

| Operation | Stock (ms) | Fork uncached (ms) | Ordinary warm (ms) | SCOPT O4 (ms) | SCOPT speedup over stock, 95% CI |
|---|---:|---:|---:|---:|---:|
| SQLite import and index | 201.94 | 201.56 | 123.14 | 114.56 | 1.799× [1.771, 1.828] |
| SQLite VACUUM | 30.97 | 30.90 | 31.98 | 30.44 | 1.026× [1.015, 1.038] |
| NuttX dd backup | 2.62 | 2.64 | 2.66 | 2.11 | 1.245× [1.178, 1.315] |

Times are per-arm median vCPU milliseconds. Speedups are paired geometric means. Each operation used 48 four-arm blocks. Each of the 24 arm orders appeared once on each of two pinned cores. The 95% intervals resample complete blocks within each core with 10,000 bootstrap draws. All successful trials passed the integrity check and returned the same 423 rows. Boot, cache loading, verification and shutdown were outside the timed interval.

A second comparison used the distribution package QEMU 8.2.2 (Ubuntu `1:8.2.2+ds-0ubuntu1.18`). The SCOPT speedup over that binary was 1.702× [1.656, 1.760] for import, 0.968× [0.959, 0.978] for compaction, 1.234× [1.173, 1.306] for backup.

Incomplete guest-console attempts retried in the same arm and block numbered 0 in the upstream comparison and 4 in the distribution comparison. All completed measurements are included. The upstream executable SHA-256 was `016af817d3a6e6221971f567ea73e242547e5004d03e7e20e8fffcd836f654a1` and the distribution executable SHA-256 was `e5dc5f9ef15a3f39d65666ae0ff8facc3ae08c97cf642dfa1164531aa91bfdfb`. [Per-run measurements and execution order](native-program-evaluation/nuttx-stock-qemu.csv)

The [24-application RTOS evaluation](../experiments/rtos-apps/README.md) covers six firmware images. The FreeRTOS cases include lwIP HTTP, Mongoose, BearSSL and wolfSSL. The suite includes the Zephyr and NuttX workloads, per-trial vCPU times and replay instructions.
