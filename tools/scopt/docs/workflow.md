# End-to-end workflow: prepare, optimize, validate, run, report

This page covers the end-to-end workflow. It strings the per-milestone docs together in
the order a new workload goes through them. The commands are the ones the B5 evaluation
ran (their logs are part of the maintainer's evaluation data, not in the repository).
For a first run on your own machine, with your own QEMU build, start with
`docs/getting-started.md`; it uses the same commands. Paths are
shortened with the variables below.

```sh
F=$FASTDYN_ROOT                       # workspace for runs (not the repository)
PY=python                             # the venv with scopt installed; `scopt` = `$PY -m scopt`
                                      # run from tools/scopt
Q=<QEMU tree>/build/qemu-system-arm   # a build of the QEMU scopt branch (docs/qemu.md); the
                                      # evaluation used the gate binary, sha256 56d8bfb3...0430d90
CFG=<base FastDyn TOML>               # supercache on, supercache_flat = false, icount shift 0
W=<work dir>                          # e.g. $F/<workload>, a fresh directory per workload
```

**Runtime.** Historical B1/B2 evaluation used the WP-QINT binary and B3/B4/B5 used the
frozen gate binary. Current publication uses the pinned canonical `.sc` v7 loader for
every artifact. The B0 binary (the FastDyn QEMU without the scopt commits) is only
a reference. A cache recorded by one binary is never valid for another, because the
runtime signature hashes the executable; scopt's per-executable data (EnvLayout, helper
effect table and v7 feature capability) has to be set up for each build (`docs/qemu.md`).

Every run goes through the WP8 harness:
- a fresh run dir;
- `setarch x86_64 -R`;
- a timeout;
- a scrubbed environment;
- `supercache_flat = false`.

Build the optimized FastDyn SuperCache with `scopt optimize -O4` and the matching profile, capture and runtime identity. For instruction-counted missions add `--o4-runtime irq`. Pin the Git commit when recording a comparison. [O4 configuration and supported inputs](O4.md)

## 1. Prepare (preparation runs; never on the production vCPU path)

| step | command | output | doc |
|---|---|---|---|
| capture-on cold run (+ warm appends per input) | `scopt prepare -c $CFG --out $W/prep --qemu $Q --inputs train-1.bin --inputs train-2.bin --inputs train-3.bin` | `prep/cache/*.sc`, `prep/capture.scm`, `prep/oracle/` | `docs/b1-gate.md`, `docs/scm-capture-notes.md` |
| ExecutionBundle v1 (identity bundle) | `scopt bundle identity -c $W/prep/run.toml --manifest $W/prep/cache/<name>.sc.fastdyn.json --out $W/bundle.json` | `bundle.json` | `docs/contracts.md` |
| RuntimeIdentity | `scopt bundle runtime-identity --run-dir $W/prep/oracle --sc ... --scm $W/prep/capture.scm --out $W/runtime_identity.json` | `runtime_identity.json` | |
| ImportCache | `scopt import $W/prep --bundle $W/bundle.json --runtime-identity $W/runtime_identity.json --store $W/store` | `store/snapshots/<id>/` (immutable; an incompatible input is rejected with exit 2) | `docs/b1-gate.md` |
| B3/B4 admission (RuntimeIdentity v2, V20) | `scopt admission identity --snapshot $W/store/snapshots/<id> --config $CFG --out $W/runtime_identity.v2.json` | `runtime_identity.v2.json` | `docs/b3-run-harness.md` |
| ProfileRegions (exact, software-only) | `scopt profile run -c $CFG --snapshot $W/store/snapshots/<id> --qemu $Q --phase steady@0x2990 --inputs train-{1,2,3}.bin --out $W/prof` | `prof/merged.profile.json` (Profile v1) | `docs/qprof-producer.md` |
| graph / summaries (optional inspection) | `scopt graph export`, `scopt return-edges summaries`, `scopt b4 census` | `graph.json`, CalleeSummary v1 rows, D1/D2/D3 counts | `docs/return-edges.md`, `docs/b4.md` |

Profiles are taken only on **train** inputs and only on the unoptimized base.
Held-out and final inputs are never used for training. Keep the three sets disjoint:
train inputs for `prepare` and `profile run`, held-out inputs for the dynamic check
(V10), final inputs only for the timed evaluation. (The maintainer's input sets and
their README are in the maintainer's workspace, not in the repository.)

## 2. Optimize (one invocation per pass set; each pass leaves its own ledger row)

| route | command | artifact | doc |
|---|---|---|---|
| identity (no-change pass) | `scopt optimize $W/store/snapshots/<id> --pipeline identity --store $W/out/identity` | public-only `.sc` v7; preserves public records/code and canonicalizes an older input | `docs/link-validate.md` |
| B2 layout | `scopt optimize ... --pipeline b2-layout --profile $W/prof/merged.profile.json --store $W/out/layout [--disable cluster-hot\|order-cold]` | public-only `.sc` v7 | `docs/b2-layout.md` |
| B3 cross-TB (explicit full recipe) | `scopt optimize ... --pipeline b3 --enable specialize-returns --enable chain-returns --enable chain-static --b3 --runtime-identity $W/runtime_identity.v2.json --prep $W/prep --profile ... --selftest hostsym_selftest.json --store $W/out/b3 [--disable PASS\|--only PASS]` | semantic-extension `.sc` v7, hostsym-certified (V12/V14/V18); `SCOPT_V6_EXES` / `--v6-exe` are compatibility names for this loader capability | `docs/b3-passes.md`, `docs/b3-link-v6.md`, `docs/hostsym.md` |
| B4 state sync | `scopt b4 package SNAP --enable eliminate-state-sync --store $W/out/b4 --runtime $W/runtime_identity.v2.json [--classes D1\|D2\|D3]` | public-only `.sc` v7, V12 under the strict call contract | `docs/b4.md` |
| baseline-TCG fix (not an optimizer result) | `scopt sfb package SNAP --store $W/out/sfb` | public-only `.sc` v7 (+16 B per unit) | `docs/b4.md` |

`optimize` exits 0 when the artifact is published and 2 when the candidate is rejected.
The reason goes to `STORE/rejections/<candidate>.json`, and the baseline stays as it was.

`semantic` (B3 + B4 in one artifact) and `combined` (+ layout) have no packager. They are
reported as `skipped_unsupported` (`docs/b5-campaign.md`).

## 3. Validate and publish

| check | command | notes |
|---|---|---|
| static re-validation (V1-V9, MANIFEST) | `scopt validate ARTIFACT --snapshot $W/store/snapshots/<id>` | **move-only artifacts (identity, B2 layout) only.** B3, B4 and `sfb` artifacts change unit bytes and were certified by their own checks (V1-V23, SFB1-SFB9) when packaged; `validate` refuses them with `static_not_applicable`, exit 2, and `scopt publish` re-checks them |
| publish (verified copy) | `scopt publish ARTIFACT --store $W/pubstore` | refuses negative controls, test-policy artifacts and anything that does not verify |
| dynamic V10 on held-out inputs | `scopt validate ARTIFACT --dynamic -c $CFG --qemu $Q --baseline $W/store/snapshots/<id> --inputs heldout-{1,2,3}.bin --out $W/v10/<arm>` | guest output, proof `PASS`, no unexpected fallback |
| B3/B4 dynamic oracles | `scopt validate ARTIFACT --dynamic --oracles O1,O2a,O2b,O3,O5,O6 ...` | fixture oracles (`$FASTDYN_ROOT/fixtures/b3/expected.py`, a maintainer fixture that is not in the repository); O4 via `--negative-control` |

## 4. Run (timing)

Timing goes only through a frozen campaign:
- under `flock $FASTDYN_ROOT/runs/.timing.lock`;
- on at most 4 CPUs;
- with nothing else of ours timed at the same time.

```sh
scopt run --campaign campaigns/X.toml --out $W/timing          # one campaign (docs/timing-and-report.md)
# B5 (the evaluated campaign, frozen; 5 sets, 5,670 runs):
H=e095bf1f0c3728cff65927effe23f713b366dbf8b1c850cdae90f78cd05d262e
$PY tests/qemu/b5_campaign.py check --campaign campaigns/b5-freertos.toml --expect-sha256 $H
$PY tests/qemu/b5_campaign.py run   --campaign campaigns/b5-freertos.toml --expect-sha256 $H --out-root <new root> --cpus 8-11
$PY tests/qemu/b5_campaign.py diag  --campaign campaigns/b5-freertos.toml --expect-sha256 $H --out-root <new root>
```

If `check` fails, stop. Re-freezing would make a new campaign, and it has to be disclosed.

The campaign files in `campaigns/` are frozen records of the maintainer's evaluation:
they name the maintainer's workspace paths and QEMU builds, and their sha256 is part of
the record, so they are not edited. To time on your own machine, write a new campaign
(`docs/timing-and-report.md`).

An untimed single run (no campaign) is `scopt deploy` + `scopt rundir launch`
(`docs/getting-started.md` §11; `--inputs FILE` for an input bank).

Arms, pairing, sample validity and freeze rules are documented in
`docs/timing-and-report.md` and `docs/b5-campaign.md`.

### Restoring immutable firmware

By default, FastDyn checks cached guest instruction bytes against live guest
memory when restoring a public translation block or admitting a firmware
region. If the deployed firmware is the exact image used for capture and its
executable bytes stay fixed, enable immutable firmware for that launch.

```sh
scopt rundir launch "$RUN_DIR" --immutable-firmware
```

This skips live guest-code hash verification on both restore paths. It applies
to all cached executable addresses, including executable RAM. Rebuild the
cache when the image changes. Use the default for firmware that patches or
overlays code at runtime. Cache record checksums, translation keys, mapping
checks, invalidation and interrupt handling still apply. Capture stores the
usual hashes, so a later launch can use the same artifact with verification.

Direct FastDyn launches can set `QEMU_SC_IMMUTABLE_FIRMWARE=1`. Leave it unset
for the default. With the scopt option, `run.restore.json` records
`immutable_firmware: true` and `guest_hash_checks: 0` for the whole process.
The launcher reports an error if QEMU cannot confirm the requested policy.

## 5. Report (one command, from the measurements)

```sh
$PY tests/qemu/b5_campaign.py report --campaign campaigns/b5-freertos.toml --out-root <out root>
# equivalent: scopt report <out root> --out <out root>/report/report.md \
#   --profile $W/prof/merged.profile.json --b5-campaign campaigns/b5-freertos.toml
```

`scopt report` always exits 0. A missing or unsupported target, arm or pass becomes a
`not_run` or `skipped_unsupported` row, never a 0. It writes:
- `report.md`;
- `report.json`;
- `timing.csv` (every raw time).

The outcome ledger keeps these stages as separate columns: `inspected`, `optimized`,
`compiled`, `accepted`, `validated_dynamic` and `measured`.

Supplementary, untimed tables (seed sensitivity, leave-one-input-out, drift, load):

```sh
$PY tests/qemu/b5_evaluate.py --out-root <out root> --out <out root>/evaluation/b5-evaluation.json
```

## Milestone drivers (each re-runs one gate end to end)

| milestone | driver | doc / report |
|---|---|---|
| B0 | `$FASTDYN_ROOT/fixtures/{freertos-mps2,freertos-mps2-compute,fault}/qualify.sh` (maintainer fixtures, not in the repository), `tests/qemu/base_warm_smoke.sh` | the maintainer's evaluation report `B0-qualification.md` (not in the repository) |
| B1 | `tests/qemu/t_b1_0.py`, `tests/qemu/b1_gate.py` | `docs/b1-gate.md`, the maintainer's evaluation report `B1-gate.md` (not in the repository) |
| B2 | `tests/qemu/b2_gate.py`, `b2_fault.py`, `b2_campaign.py` | `docs/b2-*.md`, the maintainer's evaluation report `B2-gate.md` (not in the repository) |
| B3 | `tests/qemu/wp28_gate.py`, `wp28_report.py` | `docs/b3-gate.md`, the maintainer's evaluation report `B3-gate.md` (not in the repository) |
| B4 | `tests/qemu/wp29_gate.py`, `wp29_report.py` | `docs/b4.md`, the maintainer's evaluation report `B4-gate.md` (not in the repository) |
| B5 | `tests/qemu/b5_campaign.py`, `b5_evaluate.py` | `docs/b5-campaign.md`, the maintainer's evaluation report `B5-evaluation.md` (not in the repository) |

The gate and evaluation reports, and the map from each requirement to its evidence,
are kept by the maintainer and are not part of the repository.

## Try a dominant return

The built-in `dominant-return` pipeline considers one compact GENERAL guard on an
admitted return. A continuation needs at least 90% of all captured, exact steady
return lookup hits. The denominator includes hits to external and otherwise
ineligible targets. The pass leaves the cache without a new guard when training
is incomplete, a positive lookup count cannot be attributed to one return tail,
or the normal admission and profitability checks reject the target.

Use a complete steady training profile and the matching B3 inputs.

```sh
scopt optimize "$SNAPSHOT" --pipeline dominant-return --enable chain-returns --profile "$TRAIN_PROFILE" \
    --store "$STORE" --qemu "$QEMU" --v6-exe "$QEMU_SHA256" \
    --runtime-identity "$RUNTIME_IDENTITY" --prep "$PREP" --elf "$ELF" --json
```

To change the training threshold, pass `--params` with a JSON file such as
`{"chain-returns": {"min_return_share": 0.95}}`. Valid shares are greater than
0.5 and at most 1. The pass reports the exact denominator and the required
integer target count. Normal GENERAL validation and held-out performance
selection also apply to this pipeline.

## Rank GENERAL guards under a shared footprint limit

For a B3 return-only experiment, enable `chain-returns` and disable every other
stage of the B3 pipeline. Static-only enables `chain-static`; combined chaining
enables both. These configurations install GENERAL slots. Full B3 additionally
enables `specialize-returns` and runs constant propagation, branch folding and
dead-host-ops on its variants. Pass the complete enable/disable list from
`scopt.run.pass_policy.policy_arguments` and check the requested stages' receipts.

Set `rank_by_net_work` on a chaining stage to compare all eligible exit plans
of that stage before applying its unit limit. The stage requires a complete
lookup profile with exact target counts at the exit. It reserves one first
installation per target per training replay (up to its hit count) and charges
a fresh common guard once. `c_target_check` prices the additional comparison
on traffic remaining after the first target. Its initial estimate is the cost
of a full guard, `c_guard`. The projected saving uses nanoseconds from the
configured cost model. Hardware guard hit rates and net savings require separate
measurements on the admitted application. Ranking within each stage preserves
the pipeline's SPEC, return, then static slot priority.

For example, use this JSON with `--params` when both chaining stages are active.
The byte limit is an example experiment setting.

```json
{
  "chain-returns": {"rank_by_net_work": true, "compact_guard": true, "max_total_growth_bytes": 4096},
  "chain-static":  {"rank_by_net_work": true, "compact_guard": true, "max_total_growth_bytes": 4096}
}
```

During admission the shared cap reserves existing variants and previously planned
stubs, including GENERAL-only stubs. The guard emitter supplies a conservative
size bound across alignments, continuation-key widths and possible SPEC downgrades.
When a two-target plan exceeds the limit, a profitable single-target plan can
still fit. V21 enforces the tightest cap from active stages against the linked
guard bytes plus variant body bytes. The bound covers these additions to
translated code and variant data. Capture metadata and total artifact size
are separate measurements. Omitting both options retains the original policy.

The public linker passes, such as `--chain-multi-bl` and `--chain-pure-static`,
can also compete for slots in the cache extension table. Add
`--rank-guarded-slots --profile steady.json` to rank their proved source/target
pairs together when the table fills. SCOPT reserves earlier pipeline slots,
then sorts by exact steady-phase `lookup_hit` counts. Ties follow pass and
capture order. Without a complete matching unchained profile and an exact
count for every candidate, admission follows its original order. The pass
receipts identify the profile and covered training hits when ranking ran.
Measure replay on the intended workload to determine its effect on throughput.

## Choose a cache for deployment

A successful package contains a candidate that passed the optimizer’s correctness checks. Its artifact ID identifies content and provenance. For offline optimization, `artifact_dir` identifies the generated candidate. The default deployment choice in `selected_artifact` is the ordinary warm cache recorded by `scopt prepare`. New snapshot imports record cold-capture digests and links from reimported artifacts to their parent snapshot IDs. If scopt cannot establish the original capture, `selected_artifact` is null and `selection_reason` is `warm_baseline_unverified`.

For a staged pipeline across stores, pass the ordinary warm snapshot explicitly with `--warm-baseline "$WARM"`. For an older import, supply its original `--prep "$PREP"` and `--warm-stage "$B4_ARTIFACT"` for each missing intermediate. Scopt checks the capture digest and packaged input/output snapshot IDs. Timing with `--select-with` then compares the complete candidate against ordinary warm, and a losing comparison selects that same ordinary warm cache.

```sh
scopt optimize "$SNAPSHOT" --pipeline "$PIPELINE" --store "$STORE" --profile "$PROFILE" \
    --select-with cases.json --selection-out "$RUN/selection" --qemu "$QEMU" --pairs 24 --json
scopt deploy --selection "$RUN/selection/selection.json" -c "$CONFIG" \
    --qemu "$QEMU" --run-dir "$RUN/deployment"
```

For an existing artifact, `scopt select-warm "$SNAPSHOT" "$CANDIDATE" --cases cases.json --out "$RUN/selection" --qemu "$QEMU" --pairs 24` performs the same comparison. Run inside the intended runtime and RAM configuration. Specify each workload’s inputs and an expected normalized guest transcript from a separate reference run.

The selector uses the capture mode recorded in each artifact's sidecar. A missing `x_helper_spec` field denotes generic capture. SCOPT can specialize helper calls offline and publish a candidate from that generic input. Paths in the following example are relative to the cases file.

```json
{
  "training_inputs": ["training.bin", "screening.bin"],
  "inputs": [
    {"name": "held-out", "config": "benchmark.toml", "bank_inputs": {"input": "final.bin"},
     "expected_guest": "reference/guest.norm"}
  ]
}
```

For a fixed workload without input banks, supply the configuration and reference transcript with `"bank_inputs": {}`. Caches with identical native bytes and identical optional restore hints retain the original warm source without timing. Changed candidates must pass checked deployment, append zero translation blocks, match the reference transcript, and improve every declared case in balanced randomized pairs. For each case, launches must use the same benchmark tag. SCOPT evaluates two clocks independently: the guest benchmark timer and host wall time from process launch through exit, including cache loading. Each clock must show both a lower candidate total and a significant paired win. The receipt records the individual timings, totals and one-sided randomization test for each clock. Deployment also checks whole-launch times in archived trials for older candidate receipts. Keep the complete selection directory, the measured artifacts and the input and reference files for candidate deployment. Deployment rechecks the plan, trial caches, output logs and paired result. Freeze a candidate before confirmation and reserve fresh measurements for that decision. A selection supports a claim about the measured host, workload and inputs. Execution times of individual launches vary.

### Optional restore hints

A compatible FastDyn/QEMU build can skip instruction-metadata reconstruction when every participating plugin approves skipping its own translation callback for that restored block. An optional sidecar nominates records for the live check. A cache with insufficient evidence should keep using the original warm artifact.

```sh
scopt restore-hints package "$SNAPSHOT" --config "$CONFIG" --qemu "$QEMU" --store "$STORE" --json
scopt select-warm "$SNAPSHOT" "$HINT_ARTIFACT" --qemu "$QEMU" --cases cases.json --pairs 64 --out "$RUN/restore-selection"
scopt deploy --selection "$RUN/restore-selection/selection.json" -c "$CONFIG" --qemu "$QEMU" --run-dir "$RUN/deployment"
```

The package contains the checked native cache and a content-addressed `cache.sc.restore-hints`. Deployment verifies the artifact manifest and the sidecar digest. The selector treats a changed hint as a distinct deployment even if the translated code bytes match. Use the same QEMU and plugin builds in both arms. Collect restore counters in separate diagnostic launches so timed runs incur no counter instrumentation.

For a hint-only comparison, the selector runs an untimed guest and cache-reuse check of each arm on each input. The QEMU restore counters must show different numbers of callbacks skipped inside the benchmark window. A build that ignores the hints or a plugin that vetoes them keeps the original warm cache. If both hints skip the same positive count, the receipt records `restore_effect_not_distinguished`.

## Profile-guided native passes

Both pipelines use the exact steady-phase training profile. Supply the original warm snapshot as the comparison for performance selection.

* `b2-arena-slide` moves every relocatable block by the same multiple of 64 bytes. It searches one host page of placements for the lowest predicted number of page crossings between entries, measured exit sites and their targets. All inter-block distances stay the same. The linker resolves the references and verifies the resulting artifact.
* `irq-entry` fuses the native load and sign test at eligible non-icount translation-block entries. It preserves the interrupt branch and the offsets of all later instructions. The checker requires a dead scratch register on both successors, an identified QEMU return relocation, no incoming reference to the removed instruction, and a whole-block equivalence proof.
* `exit-pc-fold` replaces a relative ARM program-counter load, add and store with one x86-64 memory add at recorded TCG exits. The immediate, guest-state width, code size, jump slots and recovery offsets stay fixed. HostSym checks the original and rewritten translation block on every enumerated path. Run `scopt optimize "$SNAPSHOT" --pipeline tools/scopt/pipelines/exit-pc-fold.toml --profile "$PROFILE" --runtime-identity "$RUNTIME" --store "$STORE" --qemu "$QEMU"` from the FastDyn root. Use a fresh paired warm-cache comparison to qualify the resulting firmware artifact.

```sh
scopt optimize "$SNAPSHOT" --pipeline b2-arena-slide --profile "$TRAIN_PROFILE" \
  --store "$STORE" --qemu "$QEMU" --select-with cases.json \
  --selection-out "$RUN/arena-selection" --pairs 32
scopt optimize "$SNAPSHOT" --pipeline irq-entry --profile "$TRAIN_PROFILE" \
  --runtime-identity "$RUNTIME" --selftest "$SELFTEST" --store "$STORE" \
  --qemu "$QEMU" --select-with cases.json --selection-out "$RUN/irq-selection" --pairs 32
```

The page-crossing model and the number of eliminated instructions describe the transformation. The `selection.json` receipt records whether the changed artifact was measurably faster.

### Choose among pass configurations

`tune-warm` compares each candidate against ordinary warm on training cases. A candidate enters the ranking only if it takes less total time than warm on both clocks for every training case. Eligible candidates rank by their lowest median paired speedup across all cases and both clocks. Ordinary warm enters the ranking at 1×. The command freezes the winner and runs one independent confirmation. A failed confirmation selects ordinary warm.

```sh
scopt tune-warm "$WARM" "$CANDIDATE_A" "$CANDIDATE_B" \
  --training-cases training-cases.json --cases confirmation-cases.json \
  --training-pairs 16 --pairs 64 --qemu "$QEMU" --out "$RUN/tuning"
scopt deploy --selection "$RUN/tuning/confirmation/selection.json" \
  -c "$CONFIG" --qemu "$QEMU" --run-dir "$RUN/selected"
```

Both case files use the `select-warm` format. For cases with input banks, give each phase its own bank data and list the original profile inputs under `training_inputs`. For a fixed workload without banks, the two phases use separate launches. The tuning directory records the candidate order, training scores and frozen artifact identity.

#### Sealed caches

SCOPT imports the verified sealed producer mode alongside the original warm-cache receipt.
SCOPT copies the mode into each compiled artifact's manifest-verified sidecar. Direct
deployment and profiling work with the entire artifact directory, including after moving it.
The audit and warm selector use the bound mode from either arm. For older imports and
artifacts without a mode declaration, pass
`--sealed-replay` to `select-warm`, `tune-warm`, or `optimize --select-with`.
SCOPT reads the instruction-count mode from each cache
and requires the two arms to agree before running the timing cases. Deploying the
selection binds subsequent SCOPT launches to the measured sealed mode.

```sh
scopt select-warm "$SNAPSHOT" "$CANDIDATE" --sealed-replay --cases cases.json \
  --out "$RUN/selection" --qemu "$QEMU"
scopt deploy --selection "$RUN/selection/selection.json" -c "$CONFIG" \
  --qemu "$QEMU" --run-dir "$RUN/selected"
scopt rundir launch "$RUN/selected" --inputs "$HELDOUT"
```

For direct deployment use `scopt deploy "$ARTIFACT"` with the same configuration
and run-directory options. Add `--sealed` for a legacy sealed image.

#### Ordinary caches that can translate missing TBs

Pass `--ordinary-replay replay.json` to `tune-warm` or `select-warm` when new inputs can legitimately generate TBs. Supply a directory with the original ordinary cache, its deployment bundle and its runtime identity. Each compiled candidate also needs its published sidecar. Name the exact captured binary with `--qemu`.

```json
{
  "schema": "scopt.ordinary_replay/1",
  "artifacts": {
    "sha256:<ordinary cache digest>": {
      "source": "ordinary/capture.json",
      "immutable_firmware": false,
      "trusted": false
    },
    "sha256:<candidate cache digest>": {
      "source": "compiled/launch.json",
      "immutable_firmware": true,
      "trusted": true
    }
  }
}
```

Use the SHA-256 of each complete logical cache file for its key. Add a row for every candidate. Source paths are relative to this declaration. The ordinary capture receipt supplies the unprefixed hex digests `cache_sha256`, `qemu_sha256`, `plugin_sha256` and `elf_sha256`, and the booleans `direct_bl`, `helper_specialization`, `immutable` and `sealed`. For a compiled candidate, the FastDyn compiled-launch record supplies the captured direct-BL and helper settings, QEMU path, kernel, plugin and source cache. The selector checks these against the bundle, runtime identity and sidecar. Retain these sources with the selection evidence. Enable immutable or trusted replay only for the firmware and artifacts covered by that contract. A runtime with stable plugin placement can record `stable_plugin_layout: true` in the ordinary capture and `QEMU_SC_STABLE_PLUGIN_LAYOUT=1` in the compiled launch. Both arms must agree.

Each timing run starts with a fresh copy and checks its complete original contents after QEMU exits. New TBs can occupy previously unused arena space and append valid record descriptors. The selector requires positive QEMU restores inside the benchmark interval, the expected guest output and the same benchmark marker on both arms. Each sample records the initial, final and appended TB counts. After a TB flush, the same record can be restored again. Trusted and immutable replay report zero guest-byte hash checks. Deploying a winning receipt rechecks the counts, original cache bytes, restore counters and capture modes against these runs. Later launches inherit the selected replay modes. Sealed caches and restore hints use the existing zero-append protocol.

### Bounded compaction and offline import reuse

`scopt compact-nops SNAPSHOT --profile PROFILE --out OUT --max-units N` considers
direct exits in decreasing order of exact observed phase entries. It applies
the existing byte, reference and recovery checks separately to each selected
unit, writes a fresh cache and reimports the derived captures. The default
selects one unit and preserves the original receipt format. A larger bound
writes a list of per-unit records. Padding in the enclosing allocation can
remain after the translated instruction sequence shrinks.

For offline import, `SCOPT_IMPORT_DECODE_MEMO=1` enables a per-import table
of up to 8,192 instruction templates. Capstone decodes the boundaries and
formats operands at each actual address. Relative branches receive fresh
operand detail. Each import starts with an empty table and performs its usual
relocation, provenance and recovery checks.
