# scopt pass catalog

This page describes every canonical pass registered by the current scopt build. It is
the review index for what a pass changes, what it needs, how to select it, and what
the repository's measurements do (and do not) establish. The registry is authoritative;
the test `tests/unit/test_pass_catalog.py` makes this page fail when a registered pass
is missing.

`host-inline-splice` and `host-inline-extreme` are compatibility pipeline names and
modes of `host-inline`. They are not additional passes. Likewise, "default enabled"
below means that a pass runs when it occurs in the selected pipeline; it does not mean
that every pipeline contains the pass.

Which of these passes scopt O4 (`scopt optimize -O4`) runs, with which parameters, and why each other pass is left out, is recorded in [O4](O4.md) and `scopt/o4.py`.

## Running one pass

The general form is:

```sh
scopt optimize "$SNAP" --pipeline PIPELINE --only PASS \
  --profile "$PROFILE" --store "$OUT" --json
```

Nine experimental passes are disabled by default and still need `--enable PASS` when
used with `--only`:

```text
local-scalar-cleanup     retire-ordinary-exits   eliminate-state-sync
specialize-returns       chain-returns           specialize-edges
chain-static             merge-state-stores      fold-tlb-index
reuse-address-values
```

A pipeline can opt one of these passes in itself with `enabled = true` on its
`[[pass]]` entry; it then runs without `--enable`, and `--disable` and `--only` still
win. The key is rejected on every other pass, and it is written into the pipeline id
only when true, so pipelines without it keep their ids. scopt builds older than the
key reject a pipeline that uses it (unknown entry key) rather than run it without the
opted-in pass.

For example:

```sh
scopt optimize "$SNAP" --pipeline dominant-return \
  --only chain-returns --enable chain-returns \
  --profile "$PROFILE" --store "$OUT" --json
```

Pass parameters are a JSON object keyed by the canonical pass name. Pipeline TOML
supplies the starting values; the JSON values override them:

```json
{
  "page-aware-local-layout": {"max_rounds": 4, "max_swaps": 64}
}
```

Pass that file as `--params params.json`. Always inspect the JSON receipt: requested,
enabled, executed, affected units, reason, statistics, and final artifact hash are the
activation evidence. A published candidate is not by itself evidence of a speedup or
an independent semantic proof.

## Artifact assurance: optimize, load, audit

The three commands deliberately answer different questions:

- `scopt optimize` is the compiler/linker path. It runs the selected passes, resolves
  relocations and continuations, checks format/version/bounds/overlap/branch-range
  invariants, and reads the emitted records and bodies back against the linker output.
  It does not automatically perform the expensive reimport, source-correspondence,
  recovery, disassembly, provenance, HostSym, or mutation-proof work. Its
  `compile-receipt.json` and sidecar therefore say
  `assurance="compiler-produced/user-vouched"` and `audited=false`.
  Imported snapshots persist a versioned `compiler-ir.v1`; optimization loads that
  frozen IR directly. Legacy snapshot stores are migrated once through the audited
  importer instead of repeating capture cross-checks on every compilation.
- `scopt load ARTIFACT` is the minimal deployment preflight. It checks canonical-v7
  header and record loadability, basic bounds, and—when supplied—compatibility with a
  `RuntimeIdentity`. It reports the sidecar assurance fields but does not upgrade them
  and does not prove that a transformation preserved behavior.
- `scopt audit ARTIFACT --snapshot SNAPSHOT` is the optional, deliberately expensive
  proof path. Static audit reruns the applicable reimport, correspondence, recovery,
  disassembly, provenance, and symbolic checks. `scopt audit --dynamic` adds held-out
  execution/oracle evidence. An audit can refuse when its proof inputs or a validator
  for that artifact shape are unavailable; that is different from a loader refusal.

This separation keeps normal compilation usable for large experiments without
mislabeling compiler checks as independent proof. Performance claims still require a
loaded-artifact identity, behavior checks, and the declared paired timing protocol.

## Pass summary

| Pass | Pipeline example | Default | Main effect |
|---|---|---:|---|
| `align-trace-pages` | `b2-arena-slide` | on | Slide the captured arena to reduce modeled page crossings. |
| `branch-folding` | `b3` | on | Replace a proved conditional branch with a same-size direct form. |
| `chain-returns` | `dominant-return` | opt-in | Chain profiled return exits while retaining ordinary fallback. |
| `chain-static` | `b3` | opt-in | Chain profiled static exits while retaining ordinary fallback. |
| `cluster-hot` | `b2-layout` | on | Pettis-Hansen ordering of hot translation blocks. |
| `constant-propagation` | `b3` | on | Fold proved host constants inside private regions. |
| `dead-host-ops` | `b3` | on | NOP host operations proved dead. |
| `eliminate-state-sync` | `b4` | opt-in | Remove or coalesce redundant guest-state synchronization. |
| `fold-exit-pc-update` | `exit-pc-fold` | on | Fuse a proved ARM-PC update at a translation-block exit. |
| `host-inline` | `host-inline` | on | Inline or splice certified native helper code. |
| `hotcold-partition` | `b2-layout` | on | Classify blocks by profiled execution phase. |
| `icount-entry-sfb` | `tcg-entry-sfb` | on | Rewrite the TCG icount-entry shape. |
| `identity` | `identity` | on | Byte-preserving round-trip control. |
| `irq-entry-mem-compare` | `irq-entry` | on | Fuse an eligible IRQ scratch load and sign test. |
| `llvm-cache-layout` | `b2-llvm-layout` | on | Order hot blocks with LLVM Cache-Directed Sort. |
| `local-scalar-cleanup` | `local-scalar` | opt-in | Scalar cleanup at ordinary/public block entries. |
| `reuse-address-values` | custom or O4 flag | opt-in | Reuse a native register that contains the same 32-bit address on every reaching path. |
| `fold-tlb-index` | custom or O4 flag | opt-in | Fold a copy and a shift into one BMI2 instruction before a TLB mask read. |
| `merge-state-stores` | custom | opt-in | Combine adjacent word constants into an aligned native store at public entries. |
| `move-units` | `activation-layout` | on | Place named blocks at explicit offsets. |
| `native-scalar-cleanup` | `native-program` | on | Scalar cleanup inside private native variants. |
| `order-cold` | `b2-layout` | on | Emit final warm/unknown/boot/cold section order. |
| `page-aware-local-layout` | `b2-page-local` | on | Bounded local swaps to reduce modeled page crossings. |
| `region-state-dse` | `global-region` | on | Delete a private-path state store overwritten before observation. |
| `region-state-forward` | `global-region` | on | Delete a state store already guaranteed by entry facts. |
| `retire-ordinary-exits` | `ordinary-exit` | opt-in | Return selected direct exits to ordinary QEMU dispatch. |
| `reverse-layout` | custom/test | on | Reverse relocatable units to exercise linking and fixups. |
| `specialize-edges` | `global-specialization` | opt-in | Build guarded private successors across supported edges. |
| `specialize-returns` | `b3` | opt-in | Clone and guard a continuation using return-site facts. |

## `align-trace-pages@1`

Slides the entire captured arena by a 64-byte-aligned delta. Relative distances remain
unchanged; the objective is fewer weighted host-page crossings. It requires an exact
steady profile and an original, relocatable public-record layout. It rejects pinned/non-relocatable
layouts and returns no change when the captured alignment already scores best.

- Controls: no pass parameters.
- Example: `--pipeline b2-arena-slide --only align-trace-pages`.
- Evidence: two recorded selections were 1.003x and 0.992x, a neutral result rather
  than a supported runtime win.
- Source: `scopt/passes/arena_slide.py`; related workflow: `docs/workflow.md`.

## `branch-folding@1`

In a private native region, replaces a decided conditional branch with an encoding of
the same length (a direct jump or NOP form). Same-size patching avoids moving following
instructions. Host constants and CFG evidence must prove the direction.

A variant entry fact can supply the count of an x86 shift through CL. For example,
if a TB shifts the value one left by a count loaded from guest R0, an incoming
R0 of 31 sets the sign bit in the 32-bit result. An incoming R0 of one clears it.
SCOPT can fold a following sign branch in each of those variants. HostSym checks
the emitted bytes against the original under the corresponding entry fact.

- Controls: `max_patches`, `record_encoding_sites`.
- Example: B3 arguments plus `--pipeline b3 --only branch-folding`.
- Evidence: the combined-fixture prefix was 0.985x [0.951, 0.999]; its
  leave-one-out result was inconclusive. No isolated real-application improvement is
  established.
- Source: `scopt/passes/branch_folding.py`; details: `docs/b3-passes.md`.

## `chain-returns@1`

Redirects sufficiently dominant profiled return exits into GENERAL slots. Failed guards
and unselected targets keep the ordinary execution path. Admission charges guard,
lookup, link, and growth costs rather than treating a removed dispatch as free.

- Opt-in. Requires exact steady return-edge/profile evidence, host operations, and a
  bound environment layout.
- Controls include target count, minimum pass/return share, hit floor, guard cost,
  ranking policy, compact guards, unit/growth limits, and reverse-pair handling.
- Example: `--pipeline dominant-return --only chain-returns --enable chain-returns`.
- Evidence: standalone `dominant-return` improved the CRC32 workload by 1.129x
  [1.080, 1.323]. It also participates in B3 bundles, but bundle results do not isolate
  its contribution or establish generalization.
- Source: `scopt/passes/chain_returns.py`; details: `docs/b3-passes.md`.

## `chain-static@1`

Redirects eligible profiled off-page static exits through GENERAL slots while preserving
ordinary fallback. It uses the same bounded cost model and target ranking family as
return chaining, but applies to static transfers.

- Opt-in. Requires exact steady edge evidence and the native/layout analyses.
- Controls include target count, pass share, hit floor, guard/check/link costs,
  compact guards, ranking, unit limits, and total growth. Set `max_units = -1` to
  consider every eligible static source. The default is 256, and each source still
  has at most two QEMU jump slots.
- Example: B3 arguments plus `--pipeline b3 --only chain-static --enable chain-static`.
- Evidence: active in a measured B3 bundle; there is no retained final isolated number.
- Source: `scopt/passes/chain_static.py`; details: `docs/b3-passes.md`.

## `cluster-hot@1`

Orders movable hot translation blocks using exact profiled transfer weights and a
Pettis-Hansen-style clustering policy. Cold ordering is left to `order-cold`.

- Requires hotness annotations and an exact steady profile.
- Controls: profile `phase`, included edge `kinds`, and private-predecessor ordering.
- Example: `--pipeline b2-layout --only cluster-hot`.
- Evidence: active on PX4 (thousands of affected units), but those caches appended new
  translations during replay. PX4 timing is therefore invalid/unavailable, and the full
  B2 final campaign remains outstanding.
- Source: `scopt/passes/cluster.py`; details: `docs/b2-layout.md`.

## `constant-propagation@1`

Propagates and folds proved host constants within a private region using same-length
rewrites. It does not apply source-language undefined-behavior assumptions to guest
code.

- Requires host constant and decoded-operation analyses.
- Controls: `max_patches`, `record_encoding_sites`.
- Example: B3 arguments plus `--pipeline b3 --only constant-propagation`.
- Evidence: 0.943x for its combined-fixture prefix and 0.960x for the ablation study;
  on that fixture it was a measured regression, not a win.
- Source: `scopt/passes/constant_propagation.py`; details: `docs/b3-passes.md`.

## `dead-host-ops@1`

Replaces host instructions with NOPs only when CFG, constant, and liveness analyses
prove their results and effects unobservable inside a private region.

An x86 shift with a masked count of zero preserves the preceding comparison flags.
SCOPT keeps a compare when a later condition can read those flags through a shift.
A rotate through carry can also consume CF in its register result. The native
proof checks both dependencies. A regression test runs the deletion pass on
`cmp; shl eax, cl; sete` and checks that the verifier rejects removing the
compare. A separate case with an immediate count of one permits the deletion.
BMI2 shifts preserve the arithmetic flags at every count. [Intel instruction reference](https://www.intel.com/content/www/us/en/developer/articles/technical/intel-sdm.html)

Both the optimizer and HostSym matched native x86-64 results on 1,920 legacy
shift cases and 480 BMI2 cases, comparing the destination and defined flags.
The default O4 and combined B3 placement builds each reproduced the preceding
Compute and Libbench cache records, public and private bodies, and semantic
extensions. These captures provide compatibility evidence. The branch-folding
and erroneous-deletion cases are exercised in the [pass regression tests](../tests/unit/test_wp21_b3_passes.py).

- Requires `hostops`, `hcfg`, `hconst`, and `hlive` analyses.
- Control: `max_patches`.
- Example: B3 arguments plus `--pipeline b3 --only dead-host-ops`.
- Evidence: prefix 1.022x and ablation 0.982x with broad intervals; inconclusive.
- Source: `scopt/passes/dead_host_ops.py`; details: `docs/b3-passes.md`.

## `eliminate-state-sync@1`

Deletes or coalesces translated guest-state stores that the B4 observer analysis proves
redundant at every permitted observation boundary. Helper, fault, interrupt, and
fallback visibility are part of admission.

- Opt-in. Requires `syncdead` analysis.
- Controls: eligible `classes`, `max_units`, `coalesce_nops`, `absorb_nops`.
- Example: `--pipeline b4 --only eliminate-state-sync --enable eliminate-state-sync`.
- Evidence: measured +0.14% with interval [-0.05%, +0.56%] on the compute workload: a
  neutral result, not an established benefit.
- Source: `scopt/passes/eliminate_state_sync.py`; details: `docs/b4.md`.

## `fold-exit-pc-update@1`

At proved exits, replaces the recognized ARM-PC load/add/store sequence with one x86
memory add. It only operates on original public-record code with a bound ARM-PC layout and exact
steady evidence.

- Controls: no pass parameters.
- Example: `--pipeline exit-pc-fold --only fold-exit-pc-update`.
- Evidence: two recorded selections were 0.999x and 0.996x: neutral/slightly slower.
- Source: `scopt/passes/pc_update.py`; related workflow: `docs/workflow.md`.

## `host-inline@1`

The `hot-loop-inline` pipeline counts native QEMU helper invocations during an
ordinary fixed-input training replay and selects the sites inside observed guest
cycles. Supply the compiled training launch once. Scopt generates the call-site
counts, the TB-edge profile and the optimized artifact.

```sh
scopt optimize "$SNAP" --pipeline hot-loop-inline --pgo-launch "$BASE/launch.json" --store "$OUT"
```

Selected-root fixed-point inlining accepts `trusted_caller_arguments = true`.
At each eligible helper CALL, scopt uses constants proven by the local SysV
argument setup to fold conditional branches in that private invocation.
`--pipeline study-arguments` enables this policy. The site receipt includes
`caller_arguments`. [Configuration and example](O4.md#caller-argument-specialization)

The experimental policy requires 1,000 actual calls per training run
(`host-inline.min_site_calls` in the params JSON). This threshold is tunable.
The compiler folds eligible roots and immediate leaf callees. Set
`include_hot_shared_wrappers=true` to additionally test wrappers that keep a
call to shared QEMU code. Each emitted site's `call_lowering` receipt
identifies the transfers retained, eliminated or introduced.

`hot_loop_only` needs `trusted_all_helpers`, `trusted_rank_by="frequency"` and exact
site counts (no TB-entry proxy). It no longer needs `trusted_selected_root`, so a
hot-loop policy can lower complete helper graphs; bound them with
`trusted_max_source_graph_bytes` (32768 keeps `helper_lookup_tb_ptr`, 50,345 B, out
of line). `hot_loop_kinds` chooses which observed transfers close a cycle:
`transfer` (the default, as in `sealed-pgo-7`) follows chained and looked-up
transfers; `firmware` also follows unflagged `exit_null` transfers between
thread-mode TBs, filtered exactly as the firmware `hot-loop` policy filters them.
FreeRTOS critical sections (`MSR BASEPRI`) end their TBs with `exit_tb(0)`, so under
`transfer` their `helper_v7m_msr` and `helper_rebuild_hflags_m32_newel` sites are
`outside_observed_loop` even inside a task loop. A non-default value is recorded in
the receipt as `hot_loop_kinds`. Setting `hot_loop_kinds` without `hot_loop_only` is
`invalid_params`.

The combined trusted configuration is described in [sealed PGO](sealed-whopr-7.md).

Both pipelines accept an existing phase-specific `--profile` for the observed
edges. With automatic edge collection, QEMU's unmarked phase zero covers the
whole run. The helper counters always cover the full training replay. A cycle in
this profile can span an interprocedural path. A bounded training scenario for
a long-running task must stop after a defined amount of work. On Linux x86-64,
the collector uses a fixed-address sealed cache, a private copy of each declared RAM
bank and GDB to read the counts at process exit. The compiled launch can declare
`helper_pgo_oracle.output_pattern` and `completion_pattern` to match guest
output and the harness completion marker. The default matches the register
transcript and firmware BENCH marker.

Inlines certified native helper bodies or splices them into translated blocks. Modes
cover bounded recursive depth, partial-site publication, exception-capable helpers,
compact frames, and native unsigned-division lowering. The pass preserves the host ABI,
stack alignment, guest-state effects, fault paths, and recovery metadata.

- Requires a bound environment layout and certified native callees.
- Controls include `mode`, `bridge`, phase, callee/CFG/site/growth/time limits,
  `max_inline_depth`, `allow_partial`, `compact_frame`, `allow_faulting`, UDIV mode,
  and the explicit `trusted_all_helpers` policy used only by configuration 7. Trusted
  graph experiments may set `trusted_max_source_graph_bytes` to a positive byte bound;
  zero is explicitly unbounded. The bound charges every captured function body in the
  finite direct-call graph before any per-site copy is emitted. `sealed-whopr-7-bounded`
  sets it to 32768, which keeps `helper_lookup_tb_ptr` (50,345 B) out of line
  ([bounded helper graphs](sealed-whopr-7.md#bounded-helper-graphs-sealed-whopr-7-bounded)).
  With an exact profile, `trusted_rank_by="frequency-density"` ranks sites by TB-entry
  weight divided by complete source-graph bytes; `trusted_min_tb_entries` rejects
  unexecuted/low-weight sites and `trusted_max_total_growth` admits the ranked prefix
  under an actual emitted byte budget. Their zero/default values preserve configuration 7's exhaustive policy.
  `trusted_root_wrapper_only=true` is a separate runtime-profitability experiment:
  it admits tiny captured QEMU ABI wrappers, removes the outer indirect TCG helper
  call, and leaves the shared slow-path body shared. Exact tail wrappers become one
  call to the shared body followed by the translated continuation. Wrappers
  with stack frames require the frame-preserving path. Their alignment
  arithmetic can affect flags and the location of stack arguments.
  Profile ranking requires an exact call count. A TB-entry count qualifies only when
  the call is conservatively on every path through the TB; out-of-line load/store
  slow paths never qualify. `trusted_allow_tb_entry_proxy=true` explicitly restores
  the weaker historical proxy for reproduction, and receipts label it as such.
- Configuration 7's `trusted_all_helpers=true` is different from the ordinary
  certified maximal mode. It needs no LLVM bridge, follows exact QEMU direct-call
  edges to a fixed point, copies recursive SCCs once, and has no depth, size, site,
  growth, or pass-wall-time profitability bound. Indirect and out-of-image edges
  remain residual and are reported. This is explicitly a user-vouched policy, not a
  claim that every transplanted helper received the normal per-helper certification.
  Its trusted ABI excludes CET shadow stacks, asynchronous unwind, and live in-copy
  fault recovery. “Unbounded” means no optimizer policy cap; finite address space,
  memory, and representation limits can still refuse or leave explicitly reported
  pending work.
- Examples: `--pipeline host-inline --only host-inline`; or
  `--pipeline host-inline=extreme,faulting,4-level --only host-inline`. The explicit
  aggressive experiment is `--pipeline host-inline=maximal --only host-inline`.
- Evidence: 0.998x on the combined fixture; a separate active RBIT workload measured
  1.138x with interval [1.089, 1.204]. Treat that as workload-specific.
  On the sealed FreeRTOS compute workload, the exhaustive trusted graph policy was
  0.720x baseline after 1.18 GiB growth. Runtime-weighted sweeps found no retained
  winner: four true-fallthrough leaves measured 1.003x [0.971, 1.030], and the
  wrapper selected by the highest TB-entry count measured 0.996x [0.961, 1.022].
  A hardware breakpoint at this wrapper call counted zero executions in two
  sealed baseline replays. See
  `experiments/helper-inline-sweetspot/README.md`.
- Source: `scopt/passes/host_inline.py`; details: `docs/host-inline.md`,
  `docs/host-inline-splice.md`, `docs/host-inline-extreme.md`,
  `docs/host-inline-maximal.md`, `docs/native-program.md`.

## `hotcold-partition@1`

Annotates translation blocks as hot, warm, unknown, boot, or cold from exact phase
evidence. It changes classification, not bytes; layout passes consume the annotations.

- Requires exact profile counts and reference analysis.
- Controls: profile `phase`, hot `coverage` target.
- Example: `--pipeline b2-layout --only hotcold-partition`.
- Evidence: a 1.015x prefix was byte-identical, so it cannot be attributed to this
  annotation pass.
- Source: `scopt/passes/hotcold.py`; details: `docs/b2-layout.md`.

## `icount-entry-sfb@1`

Rewrites the TCG instruction-count entry sequence into the supported store-forwarding
barrier shape. This is documented as a baseline code-shape repair, not as an ordinary
optimizer result.

- Control: `max_units`.
- Example: `--pipeline tcg-entry-sfb --only icount-entry-sfb`; the supported packaging
  workflow is `scopt sfb package`.
- For `scopt optimize -O4 --o4-runtime irq`, a verified capture layout enables the rewrite by default. Use `--no-icount-entry-sfb` to disable it. The final public linker uses the same encoder on entries that fit in place and have independent ownership. [Admission and runtime alternatives](O4.md#rewrite-public-icount-entries)
- Evidence: the final SFB-only result was 1.073x [1.066, 1.079].
- Source: `scopt/passes/icount_entry_sfb.py`; details: `docs/b4.md`.

## `identity@1`

Makes no edits. Its output must be byte-identical to the input, making it the control
for import, linking, validation, publication, and loading.

- Controls: none.
- Example: `--pipeline identity --only identity`.
- Evidence: this is a round-trip correctness control, not an optimization.
- Source: `scopt/passes/identity.py`; details: `docs/getting-started.md`,
  `docs/workflow.md`, and `docs/link-validate.md`.

## `irq-entry-mem-compare@1`

Fuses the native scratch load and sign test at an eligible non-icount IRQ poll. It
requires a bound native layout, dead scratch value, original public-record code, whole-block
equivalence, and exact steady execution evidence.

- Controls: none.
- Example: `--pipeline irq-entry --only irq-entry-mem-compare`.
- Evidence: the development candidate failed selection on NSICHNEU; the final run used
  ordinary warm bytes. No speedup is established.
- Source: `scopt/passes/irq_entry.py`; related workflow: `docs/workflow.md`.

## `llvm-cache-layout@1`

Orders hot translation blocks with LLVM Cache-Directed Sort. It can model reuse of
GENERAL blocks and optionally order private blocks by predecessor.

- Requires hotness annotations, exact steady profile counts, and the native bridge.
- Controls: `phase`, edge `kinds`, private-predecessor ordering, `bridge`, and estimated
  GENERAL reuse.
- Example: `--pipeline b2-llvm-layout --only llvm-cache-layout`.
- Evidence: prefix 1.023x [1.001, 1.042]; its ablation was inconclusive, and a FreeRTOS
  comparison was 0.976x with a wide interval.
- Source: `scopt/passes/llvm_layout.py`; details: `docs/llvm-layout.md`.

## `local-scalar-cleanup@1`

Runs bounded scalar and known-bit cleanup at ordinary/public translation-block entries,
refreshing affected analysis between edit rounds. Unlike private-region cleanup, it must
respect the public entry contract.

- Opt-in. Requires native-region, decoded host operations, CFG, liveness, and environment
  layout analyses.
- Controls: `max_patches`, `max_rounds`.
- Example: `--pipeline local-scalar --only local-scalar-cleanup --enable local-scalar-cleanup`.
- Evidence: byte-identical in one combined arm; an active FreeRTOS run measured 0.992x
  [0.967, 1.009], a neutral result.
- Source: `scopt/passes/region_cleanup.py`; details: `docs/native-program.md`.

## `merge-state-stores@1`

Within one guest instruction, two immediate writes to adjacent full CPU-state
fields can be encoded as one aligned 64-bit store if its sign-extended
immediate reproduces both words. SCOPT checks the native bytes, layout, CFG,
relocations and all interior entry and recovery offsets. It fills the remaining
bytes with NOPs and preserves the public entry and chain slots. Select the
pass with `enabled = true` on its entry in a custom pipeline.
[Measurements and cross-block analysis](global-specialization.md#merging-state-writes-at-the-public-entry)

## `move-units@1`

Places named translation blocks at explicit arena offsets or relative deltas. It is a
fixture and activation tool for linker/relocation validation, and is also used by the
explicit `activation-layout` workflow; it is not a profitability policy.

- Controls: `moves` maps unit IDs to offsets; `deltas` maps IDs to signed deltas. A unit
  may not occur in both maps.
- Example: `--pipeline activation-layout --only move-units --params placements.json`.
- Evidence: the `activation-layout` experiment measured 1.074x [1.065, 1.083] on Nettle
  AES and 1.096x [1.052, 1.130] on SLRE. These benchmark results do not establish a
  general placement policy or real-application win.
- Source: `scopt/passes/move_units.py`; details: `docs/activation-layout.md` and
  `docs/b2-fixtures.md`.

## `native-scalar-cleanup@1`

Runs bounded scalar and known-bit cleanup inside a private native variant. Private entry
facts permit rewrites that are not legal at an ordinary public block entry.

- Requires native-region analysis.
- Controls: `max_patches`, `max_rounds`.
- Example: native-program/B3 arguments plus
  `--pipeline native-program --only native-scalar-cleanup`.
- Evidence: a 1.015x prefix was byte-identical on the combined fixture, so it provides
  no attributable performance result.
- Source: `scopt/passes/region_cleanup.py`; details: `docs/native-program.md`.

## `order-cold@1`

Emits the final warm, unknown, boot, and cold section order after hot placement. The
optional fallback also includes hot blocks when an earlier hot-ordering pass did not
place them.

- Requires hotness annotations.
- Control: `hot_fallback`.
- Example: `--pipeline b2-layout --only order-cold`.
- Evidence: neutral/inconclusive on the native fixture. It is active on PX4, but the
  appended-translation cache defect makes PX4 timing invalid.
- Source: `scopt/passes/order_cold.py`; details: `docs/b2-layout.md`.

## `page-aware-local-layout@1`

Starts from the dense capture order and performs bounded adjacent swaps that reduce
weighted host-page crossings. It protects exact directed adjacency and reports when a
potential page gain is blocked by original adjacency or native-distance constraints.

- Requires a dense, unplaced public arena with relocatable records and an exact steady
  profile. Run before adding exit guards or firmware regions.
- Controls: positive `max_rounds` and `max_swaps` (defaults 3 and 32 in the pass).
- Example: `--pipeline b2-page-local --only page-aware-local-layout`.
- Evidence: no retained runtime measurement was found. This was the one canonical pass
  with no Markdown documentation before this catalog.
- Source: `scopt/passes/page_layout.py`.

## `region-state-dse@1`

Removes a store on a private path only when every path overwrites that state before any
observer. It checks helper-effect freshness and the observer contract; unknown or stale
evidence causes rejection rather than an optimistic rewrite.

- Requires native-region, observer-contract, decoded-operation, and CFG analyses.
- Control: `max_patches`.
- Example: global-region/B3 arguments plus `--pipeline global-region --only region-state-dse`.
- Evidence: dedicated enabled/disabled fixture measured 0.977x [0.940, 1.001], neutral
  to regressive.
- Source: `scopt/passes/region_state_dse.py`; details: `docs/global-specialization.md`.

## `region-state-forward@1`

Removes an immediate state store when guarded entry facts prove the exact state field
already contains the stored value. Unresolved state paths are rejected.

- Requires native-region and host-constant analyses.
- Control: `max_patches`.
- Example: global-region/B3 arguments plus
  `--pipeline global-region --only region-state-forward`.
- Evidence: prefix 0.987x and ablation 0.976x; no supported speedup.
- Source: `scopt/passes/region_cleanup.py`; details: `docs/native-program.md`.

## `retire-ordinary-exits@1`

Returns selected low-reuse direct exits to ordinary QEMU dispatch. Admission depends on
a matching training manifest and a complete, exact, chain-disabled steady profile so
the pass does not infer safety or profitability from partial edge observations.

- Opt-in.
- Controls: `training_manifest`, `max_transfers`.
- Example: `--pipeline ordinary-exit --only retire-ordinary-exits --enable retire-ordinary-exits`.
- Evidence: the documentation requires independent timing; no retained accepted result
  was found.
- Source: `scopt/passes/ordinary_exit.py`; details: `docs/ordinary-exit.md`.

## `reverse-layout@1`

Reverses relocatable translation blocks to stress relocation, linker, recovery, and
fault validation. It is a test pass and is intentionally absent from production
pipelines.

- Control: `exclude`, a list of unit IDs not to reverse.
- Example: use a custom test pipeline containing `reverse-layout`, then select it with
  `--only reverse-layout`.
- Evidence: functional validation only; it is not performance evidence.
- Source: `scopt/passes/reverse_layout.py`; details: `docs/b2-fixtures.md` and
  `docs/link-validate.md`.

## `specialize-edges@1`

Builds guarded private successors across supported static edges. It can follow a bounded
number of state-preserving hops, but retains the ordinary path for guard failures and
unseen values. Coverage mode and evidence are explicit because private control flow must
not silently change feedback semantics.

- Opt-in. Requires the global host/fact/effect/profile analyses and a bound environment.
- Controls include per-context and total variant caps, growth limits, target count,
  pass share, guard/lookup/failure costs, partitions, preserving-hop limit, and coverage
  mode/evidence.
- Example: global-specialization/B3 arguments plus
  `--pipeline global-specialization --only specialize-edges --enable specialize-edges`.
- Evidence: some small fixture prefixes improved, but the full-pipeline ablation was
  0.927x [0.902, 0.992], showing a regression on that combined fixture. There is no
  isolated real-application result.
- Source: `scopt/passes/specialize_edges.py`; details: `docs/global-specialization.md`
  and `docs/native-program.md`.

## `specialize-returns@1`

Clones and guards a callee continuation using certified return-site facts. Unmatched
returns retain ordinary execution. Variant and growth caps bound duplication.

- Opt-in. Requires exact steady return/fact/host/layout analyses.
- Controls include per-context and total variant caps, growth limits, target count,
  minimum pass share, and lookup/guard/failure costs.
- Example: B3 arguments plus
  `--pipeline b3 --only specialize-returns --enable specialize-returns`.
- Evidence: it created no variant on the reviewed FirmBOLT workload. That makes the
  experiment inactive/untested there, not a measured negative result.
- Source: `scopt/passes/specialize_returns.py`; details: `docs/b3-passes.md`.

## Reading measured status

The evidence notes above summarize repository-retained results; they are not universal
rankings. A pass can be a conditional win on one helper or firmware and a regression on
another. Byte-identical or inactive artifacts are controls, not performance results.
When a catalog entry says that no retained number was found, reproduce and record the
experiment before making a performance claim. See `docs/timing-and-report.md` and
`docs/workflow.md` for paired timing, artifact identity, and publication rules.

The principal checked-in evidence summarized here is:

- `docs/native-program-evaluation/README.md` and its `per-pass.csv` for prefix,
  ablation, identity, and active-fixture comparisons;
- `docs/review-2026-11-21/README.md` for the FirmBOLT compute B3 and SFB runs;
- `docs/design/B3-B4-design.md` for the retained B4/SFB report;
- `docs/selected-warm-benchmark/README.md` for the six-firmware selection campaign;
- `docs/compiled-launch-benchmark/README.md` for direct-QEMU frontend and cache isolation; and
- `../trebuchet/experiments/px4_memset_layout/host-experiment-manifest.json` for PX4
  activation and the appended-translation timing blocker.

The selected-root host inliner can also resolve a bounded native jump table
using a caller-proven selector. Enable `trusted_helper_switches` together with
`trusted_caller_arguments` or select `--pipeline study-switches`. The receipt
counts resolved transfers and shared exits. [Scope and controls](O4.md#helper-switch-resolution)


## `fold-tlb-index@1`

Enable with `scopt optimize -O4 --fold-tlb-index`, or opt in through a custom
pipeline. SCOPT matches the public x86-64 code at a captured guest load or
store. An immediate right shift of at most 32 places and a 32-bit mask read
let one BMI2 RORX replace a register copy and a shift. The mask still reads
the capture-matched CPU field and sets the flags. The resulting code occupies
the same seven bytes. Slow paths, recovery addresses and guest accesses keep
their original positions. SCOPT records the host feature in the artifact sidecar
and checks it during load, deployment and launch. Loading the bare cache directly
in QEMU requires a BMI2-capable host.

[Sampling method and held-out vCPU timings](global-specialization.md#profiling-the-tlb-index-in-ordinary-o4)

## `reuse-address-values@1`

Enable with `scopt optimize -O4 --reuse-address-values` or select the pass in a
custom pipeline. SCOPT tracks the low 32 bits of native registers through
copies, displacement arithmetic and joins. The full control-flow graph
includes both the fast path and the returning QEMU memory helper. Partial
writes kill the entire tracked value, ordinary calls clear all facts, and
a returning memory helper kills its SysV caller-saved registers. Cycles or
independent entries can prevent the proof.

The pass can replace a 32-bit ADD, SUB or LEA with one equal-length 32-bit
register MOV. If the destination already holds the full zero-extended result,
SCOPT removes the calculation with same-length NOP padding. Both forms require
the original flag result to be dead. The memory
operations and TLB permission checks keep their original encodings and recovery addresses. SCOPT checks the complete proposed TB with
HostSym and rechecks the register proof during linked-cache validation.
[Release measurements and hit counts](global-specialization.md#register-reuse-across-native-memory-paths)
