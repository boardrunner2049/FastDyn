# Global edge specialization

`global-specialization` computes a capture-derived program graph and a serial
transformation plan. Unit nodes keep the full translation key and a content
hash. Native host code, capture metadata, and the bound helper-effect table
supply local summaries. The full host CFG includes load/store slow paths.
Missing metadata and unresolved transfers keep a conservative effect and
possible reentry. A profile can rank targets and provision guards. The
availability and frequency of a profile edge cannot prove a value or exclude
an unprofiled target.

The byte-transfer domain represents constants, preserved bytes, and
unknown bytes. The SCC fixed point retains equal known bits at merges.
For partial fields the ledger reports fixed-width signed and unsigned bounds
implied by the mask. These bounds are advisory and cannot authorize a
rewrite or a private entry. All partial-mode
general entries start unknown. Complete mode starts at verified coverage
roots and the residual domain, and unresolved reachable transfers retain
possible reentry. General entries keep their baseline behavior in both modes.
Only a proved direct transfer can carry exact facts into a general entry.
The planning report includes separate contexts for proposed private entries.

The transformation admits the existing guarded off-page static lookup tail.
A source-local fact can authorize a specialized continuation after V14
rechecks it on the emitted slot. A bounded three-TB specialization can also
use a modifier-defined `r0 = 0` from A when B preserves the bytes to its
lookup tail. B adds a checked `r0 == 0` guard before C's private slot.
A mismatched translation key returns to lookup. A value mismatch can use the ordinary slot for the same key.
The general C entry retains its original instructions. This guarded case
does not require that every entry of B came from A. The native validator
checks all admitted paths and the reimported artifact retains the
correspondence and recovery metadata. Each private slot can check one 32-bit GPR equality. Propagation through
preserving lookup tails is bounded by the configured hop limit (one to three).

The planner assigns all decisions for a predecessor to one serial partition.
Choose `partitions` from 1 through 64. Plan and summary digests include the
source generation, dependency hashes, coverage selection, and growth
budget. Partition count affects recorded pipeline provenance. It does not
alter the content of the global decisions or the emitted cache when the
same decisions fit.

## Reproduce the guarded fixture

Run from `tools/scopt` inside the matching Ubuntu container. This example
uses Bash and a fresh absolute work directory.

```sh
python="$PWD/../../scopt-env/bin/python"
qemu="$PWD/../../third_party/common/qemu/build/qemu-system-arm"
plugin="$PWD/../../build/libfastdyn.so"
work=/opt/whopr-transitive-run
"$python" scripts/bootstrap_global_specialization.py \
  --fixture global-transitive --work-dir "$work" --qemu "$qemu" --plugin "$plugin"
export FASTDYN_ROOT="$(realpath ../..)" SCOPT_FASTDYN_SRC="$(realpath ../..)"
export SCOPT_ENVLAYOUT_PATH="$work/envlayouts"
hash="$(sha256sum "$qemu" | cut -d' ' -f1)"
export SCOPT_V6_EXES="$hash"
mkdir "$work/effects"
export SCOPT_HELPER_EFFECTS_PATH="$work/effects"
"$python" -m scopt helper-effects rebind \
  --from-exe-sha 56d8bfb32c91c970fe0a16237b962c02791ce0a7fcc52bf6246343fbef430d90 \
  --exe "$qemu" --out "$work/effects/$hash.json"
"$python" scripts/hostsym_qemu_oracle.py --out "$work/hostsym-qemu.json"
cat > "$work/params.json" <<'JSON'
{"specialize-edges":{"partitions":1,"max_code_growth_bytes":65536,"min_pass_share":0.45}}
JSON
"$python" -m scopt optimize "$work"/store/snapshots/* \
  --pipeline global-specialization --enable specialize-edges --store "$work/optimized" \
  --profile "$work/profile/merged.profile.json" --runtime-identity "$work/runtime-identity.v2.json" \
  --prep "$work/prep" --elf "$work/guest.elf" --v6-exe "$hash" \
  --selftest "$work/hostsym-qemu.json" --params "$work/params.json"
"$python" -m scopt validate "$work"/optimized/artifacts/* --dynamic \
  -c "$work/host-inline.toml" --qemu "$qemu" --baseline "$work"/store/snapshots/* \
  --out "$work/optimized-v10" --inputs "$work/heldout-0.bin" --inputs "$work/heldout-1.bin"
```

Omit the QEMU oracle script and `--selftest` on a native x86-64 host that
passes V18. The independent oracle script requires Ubuntu's `qemu-user`
package. It records executable identity and command, and uses the existing
V18 test programs with separate generated-code addresses for each form.
The VirtualApple execution host failed the V18 AF checks, including a
preserving MOV. The separately labeled QEMU user-mode results leave that
hardware result visible.

The fixture-specific profitability threshold accounts for 4,095 qualifying
writer-edge observations out of 8,192 lookup observations. This threshold
has no role in the proof. The alternate predecessor enters the same B
translation key with a nonzero r0 and follows C's general entry. Held-out
oracles are `0x1000` for the modifier path and `0x3000` for the fallback.
Use `coverage_mode: "complete"` and `coverage_evidence` in the pass parameters
only with a matching producer record. An explicit complete request fails
if the record is absent or stale. `auto` records the reason for partial
admission. No code is deleted on the basis of graph reachability.

## Observer-aware store elimination in private variants

`region-state-dse` runs after the branch and scalar passes in the region
pipelines. It runs the existing byte-level `syncdead` solver on the effective
private CFG and the general CFG under the same executable-bound helper
effects. It removes a plain D1 store only if it can be observed in the
general body and every path from the store in the private body overwrites
the relevant bytes before an observer. A helper's possible write is not a
definite overwrite. A read, a memory or MMIO event, a possible helper fault,
or a dispatcher exit can retain the original store. The pass refuses edits
when the full and atomic CFGs differ. The general TB, lookup fallbacks and
guest recovery metadata stay in their existing forms. V12 checks behavior
under the separately verified entry facts, and V15 checks placement and the
store-to-NOP template.

For the dedicated fixture, use the preceding commands with
`--fixture region-dse` in a fresh work directory, pipeline
`global-region`, and the two output arms shown below. The conditional
overwrite assigns r3=7 for the admitted modified path. On the same-key
general path, the original r3=5 can reach the accumulator. Independent
held-out results are `0xe0000` and `0xa0000` after 131,072 iterations.
Keep the full optimization arguments and use only the indicated ablation
to compare the effect of this pass.

```sh
for arm in dse-on dse-off; do
    dirs="$work/$arm"
    mkdir "$dirs"
    flags=()
    if [[ $arm == dse-off ]]; then flags=(--disable region-state-dse); fi
    "$python" -m scopt optimize "$work"/store/snapshots/* \
      --pipeline global-region --store "$dirs" --profile "$work/profile/merged.profile.json" \
      --runtime-identity "$work/runtime-identity.v2.json" --prep "$work/prep" \
      --elf "$work/guest.elf" --v6-exe "$hash" --selftest "$work/hostsym-qemu.json" \
      --params "$work/params.json" "${flags[@]}" --json > "$dirs/result.json"
    "$python" -m scopt validate "$dirs"/artifacts/* --dynamic \
      -c "$work/host-inline.toml" --qemu "$qemu" --baseline "$work"/store/snapshots/* \
      --out "$dirs/v10" --inputs "$work/heldout-0.bin" --inputs "$work/heldout-1.bin"
done
"$python" scripts/measure_program.py "$work" "$work/dse-timing" \
  --arm dse-on="$work/dse-on" --arm dse-off="$work/dse-off"
```

## Conditional values on native chains

With `specialize-edges` enabled, SCOPT joins the byte values delivered by
profiled same-page `goto_tb` slots. Each predecessor starts with arbitrary
register values. Captured destination candidates and per-slot native transfer
summaries determine what the direct path can establish. A conflicting or
unknown incoming value drops the affected bits. A preserved, fully known
value can nominate a private successor at the next static lookup. SCOPT can check a 32-bit equality on any of `r0` through `r12` with a
bound four-byte field. Other public entries can carry any value. The
emitted guard checks the selected register at execution time.

To exercise this path, use `--fixture global-transitive-linked` in the
bootstrap command above and run the optimization and held-out validation
with its outputs. The fixture places the writer and preserver on one page.
The existing off-page fixture exercises the other specialization path.
The plan records the analysis identity in
`guarded_origins[].linked_entry_values`. The modeled traffic for a guarded
variant is limited by the smaller of its supporting incoming count and its
outgoing target count. These are aggregate counts.

On the linked fixture the previous compiler emitted zero private variants.
With ordinary-chain competition disabled, the new analysis produced one. Constant propagation folded one load, branch
folding resolved one conditional branch, and dead-host-op elimination removed
two instructions. Held-out QEMU replays returned 0x1000 and 0x3000. Both
matched the ordinary cache and added zero TBs.

### Cost against ordinary chaining

Both arms ran return specialization, local simplification, and return and
static chaining. The experimental arm also ran edge specialization with the
fixture parameters above. The control installed five general slots. The
initial experimental arm installed four general slots and one specialized slot.
The training profile supported 4,095 matching arrivals among 8,192 target
lookups. Separate breakpoint runs counted the private entry and fallback.

| Held-out input | Private entries | Lookup fallbacks at the specialized exit | Change in vCPU time vs chained control |
|---|---:|---:|---:|
| Matching value | 4,095 | 1 | +1.48% [−0.69%, +7.44%] |
| Conflicting value | 0 | 4,096 | +32.98% [+25.66%, +38.90%] |

Each input ran in 48 pairs across two pinned cores, with alternating arm
order and a fresh cache for every launch. Only vCPU thread time between the
firmware markers was scored. Every launch checked the output and record
count. The intervals use 20,000 within-core bootstrap resamples of the
median paired log ratio. Default O4 keeps this pass disabled. The matching
case showed no established speedup and the conflicting case lost the
general chain on every iteration. [Paired timings](global-specialization-linked-vcpu.csv)

### Isolating the cost of a value mismatch

SCOPT now reserves both source slots when a private entry needs a value
check. The stub checks the common translation key and PC once. A matching
value falls through to the specialized jump. A different value branches
to the ordinary jump for the same successor. Both jumps use the existing
QEMU slot registration and reset protocol. If the private copy ends up
identical to the public body, SCOPT emits only the ordinary slot. A source
with one free slot can still use ordinary chaining.

Before adding the selection rule below, the matching input entered the private copy 4,095 times
and used lookup once while the slot was being armed. The conflicting input
took the ordinary jump on all 4,096 iterations. Its reset path ran once,
and the remaining 4,095 iterations used the installed direct link. There
were zero lookup fallbacks at the specialized exit on this input.

| Held-out input | New vCPU time vs ordinary chaining | 95% paired interval |
|---|---:|---:|
| Matching value | −2.28% | −7.78% to +1.52% |
| Conflicting value | −2.34% | −6.40% to +1.92% |

Each row uses a fresh comparison with the same chained control, with 48
pairs on two cores and the marker-delimited vCPU timing method above.
Both expected outputs matched and neither cache appended a TB. The original
conflicting-input regression did not recur. Neither interval establishes
a speedup. [Paired timings](global-specialization-paired-slots-vcpu.csv)

### Choosing between an ordinary chain and a private copy

A compact ordinary guard makes a stricter control. On the one-fold fixture,
adding the two-slot value guard to that control raised median vCPU time by
6.22% on matching input (95% interval −1.23% to +8.40%) and 10.98% on
conflicting input (+2.90% to +14.95%). Even a successful direct jump can
cost more when every arrival must test a register and only some arrivals
benefit from that test. [Paired timings](global-specialization-paired-slots-vcpu.csv)

Before assigning clone slots and growth budget, SCOPT now asks the active
downstream chaining passes which ordinary slots they would install. A
private copy cannot currently grow an outgoing chain stub. The planner
therefore declines a clone when its destination would get such a chain,
or when the incoming pair would displace another proposed source slot.
For a pair competing with a single jump to the same PC, it counts newly
foldable host loads and branches using the enabled passes, native encoding
constraints, liveness, and patch limits. It multiplies the larger fold
count by estimated matching entries and requires that to exceed the total
target arrivals paying for the guard. The ledger records the inputs and
decision in `ordinary_chain_comparisons`. The comparison estimates executed
work. Instruction latency, branch prediction, and layout remain unmodeled.

Two additional fixtures use four conditional instructions and identical
output oracles. In one, the consumer has a hot outgoing lookup that SCOPT
can chain. In the other, its outgoing transfer is already local. The table
compares the candidate clone with compact ordinary chaining. Positive
numbers mean more marker-delimited vCPU time. Each row uses 48 paired runs
over two cores and the same bootstrap method as above.

| Consumer exit | Input | Median time change (95% interval) | Final selection |
|---|---|---:|---|
| Hot outgoing lookup | Matching | +31.63% (+26.78% to +37.53%) | Decline clone |
| Hot outgoing lookup | Conflicting | +38.41% (+34.78% to +46.46%) | Decline clone |
| Already local | Matching | +1.04% (−3.03% to +4.60%) | Keep clone |
| Already local | Conflicting | +0.68% (−4.31% to +7.81%) | Keep clone |

For the first two rows, the timed clone predates the outgoing-chain check.
The final selector produced byte-identical caches to ordinary chaining for
that fixture and for the one-fold fixture. For the last two rows the final
selector admitted the clone. It folded four loads and four branches and
allowed seven dead-host-op edits. Timing established no speedup. The
held-out outputs matched and the replay appended zero TBs on both inputs.
Reproduce the captures with `--fixture global-transitive-predicates` and
`--fixture global-transitive-predicates-local`, respectively, in the
bootstrap command above. [Paired timings](global-specialization-consumer-vcpu.csv)

### Increment over default O4

With the edge-specialization pass enabled in O4, Compute emitted a cache
byte-identical to default O4. On Libbench the pass proposed four private
variants. Subsequent passes reported three branch-folding edits and three
dead-host-op edits. Comparing the resulting cache against default O4 gave
a median vCPU time change of −0.13% (95% interval −0.46% to +0.15%).
The benchmark checked the expected output on each run. The comparison
covers 48 pairs over three held-out inputs and two pinned cores, excluding
the warm-up pair on each core. The interval resamples pairs within each
core and input. These results establish no additional speedup from enabling
the pass. [Libbench timings](global-specialization-libbench-vcpu.csv)

### General-purpose register predicates

When several full GPR values survive to a static exit, SCOPT ranks them
by observed supporting arrivals times the number of exact four-byte loads
of each register in the destination. This ranking nominates a predicate.
The host constant analysis then checks whether it actually enables a
simplification. If locally proved facts enable the same folds, SCOPT drops
the runtime predicate. If the guard enables additional folds, SCOPT can
compare both private contexts before fitting them into the slot and growth
budgets. Locally proved facts can specialize the successor with one slot.

The register index and full 32-bit constant in the selected plan determine
the native comparison. The register offset comes from the executable's
bound EnvLayout. The structural check compares both operands against the
plan. Symbolic execution independently derives the register value from the
emitted bytes at the private slot, starting with arbitrary register values.
The ordinary slot has no register precondition. Legacy zero guards retain
their original comparison encoding.

Use `--fixture global-transitive-register` in the bootstrap command to
exercise a preserved `r3 == 0x80000000`. The private consumer folded three
loads and four branches, enabling seven dead-host-op edits. In separate
breakpoint runs, 4,095 matching visits entered the private body after one
reset. All 4,096 conflicting visits took the ordinary slot, with zero lookup
fallbacks at that exit. Both held-out outputs matched and neither replay
appended a TB.

| Input | Median change vs compact ordinary chaining | 95% paired interval |
|---|---:|---:|
| Matching | +1.23% | −4.31% to +5.29% |
| Conflicting | +4.40% | −0.84% to +8.53% |

Each input ran in 48 pairs on two pinned cores using marker-delimited vCPU
time and the within-core interval method above. Both intervals include zero.
[Paired timings](global-specialization-register-vcpu.csv)

The emitted x86 also shows a remaining code-generation cost. At consumer
offsets 0x61, 0x77, and 0x8d, each six-byte load of the saved condition
became three two-byte NOPs. In the first 0xbf bytes of the TB, the general
body contains one NOP and the private body contains 21. These are static
instruction counts. The paired timing measures the complete transformation
and does not isolate the cost of its padding. Enabling the generalized
predicate produced byte-identical caches to the previous edge-specialization
implementation on the Compute and Libbench captures.

### Native padding after local simplification

SCOPT now fills each scalar rewrite's byte range with x86 NOPs up to nine
bytes per instruction. All original guest-instruction boundaries and host
patch positions retain their offsets. A long NOP can name an address
register in its encoding. The host analysis records zero register, memory,
and flag effects for that instruction.

On the register fixture the inspected region of the private TB went from
21 NOPs to 15. Constant propagation, branch folding, and dead-host-op
elimination made the same edits in both builds. A separate symbolic check
of the actual linked bytes found all four rewritten predecessors and the
private consumer equivalent under their contracts, verified all four
guards, and derived the exact 32-bit value at the private slot. The checked
cache was byte-identical to the timed cache. Held-out replay matched both
outputs with zero appended TBs. [Machine-code proof](global-specialization-padding-proof.json)

| Workload | New vCPU time vs previous padding | 95% paired interval |
|---|---:|---:|
| Register fixture, matching | −2.14% | −5.55% to +2.98% |
| Register fixture, conflicting | +1.62% | −3.72% to +7.78% |
| Libbench | −0.35% | −0.85% to +0.36% |
| Compute, original | −0.02% | −0.38% to +0.25% |
| Compute, short | +1.69% | −1.29% to +3.39% |

Each row uses 48 paired vCPU measurements. The two register rows balance
all six orders of three arms and share a compact ordinary-chain control.
Against that control the new encoding measured +3.27% (−0.33% to +11.96%)
on matching input and +0.11% (−3.81% to +7.78%) on conflicting input.
Libbench changed two private bodies. The two Compute caches were
byte-identical, so their measured differences show run-to-run variation.
The change reduces the number of padding instructions. These measurements
establish no vCPU speedup. [Paired timings](global-specialization-padding-vcpu.csv)

### Choosing private contexts and simplifying their branches

The planner compares two ways to specialize the same successor. The first
uses facts proved at the predecessor's exit and applies them on every
matching translation key. The second tests an additional value at runtime.
Only visits that pass that test benefit from the stronger private body.
SCOPT counts loads and branches that the enabled passes can actually fold
within their patch budgets. It weights the larger of these counts by
estimated private entries and charges the two-slot version one test per
key match. These scores estimate work. They do not predict host cycles.

The global-transitive-mixed fixture supplies one register constant on every
arrival and a second on some arrivals. At 45% minimum support, the one-slot
option scores 32,768 (four sites times 8,192 arrivals). The guarded option
scores 24,568 (eight sites times 4,095 arrivals, less 8,192 tests). SCOPT
selects the first and can reuse the compact jump encoding available to an
ordinary chain at that exit. Both held-out inputs reached the private body
4,095 times after one reset. Their outputs matched ordinary execution with
zero appended TBs. Symbolic verification of the linked bytes passed for
four predecessors, their four guard obligations, and the private consumer.
[Machine-code proof](global-specialization-context-proof.json)

Within each private TB, branch folding now follows local native jumps
across padding to their final target. It preserves the original
condition and displacement width, verifies branch target metadata against
the bytes, and stops at observation points, fixups, and mutable exits. On
the register fixture it bypassed two jumps along the folded path.

| Campaign and candidate | Control | Input 0, median [95% interval] | Input 1, median [95% interval] |
|---|---|---:|---:|
| Register, threaded guarded copy | Compact ordinary chain | +4.05% [+0.61%, +7.22%] | +1.09% [−2.12%, +7.01%] |
| Register, threaded guarded copy | Previous guarded copy | −0.19% [−4.29%, +5.25%] | −2.62% [−5.64%, +0.97%] |
| Mixed, one slot with long guard encoding | Two slots with threading | −1.85% [−4.78%, +0.49%] | −5.06% [−7.25%, −1.43%] |
| Mixed, final one-slot compact encoding | Compact ordinary chain | +1.20% [−2.49%, +5.20%] | +2.08% [−1.57%, +6.39%] |
| Mixed, final one-slot compact encoding | Previous optimizer | +0.27% [−2.86%, +3.53%] | +2.85% [−1.64%, +5.30%] |

Each cell uses 96 paired marker-delimited vCPU observations, 48 per pinned
core with balanced arm order. Intervals are percentile intervals over
20,000 within-core resamples of paired log time ratios. Lower times are
better. Input 0 satisfies the optional register predicate. Input 1
conflicts with it. In the raw file, each campaign's final arm is named
`chained-specialization`, and `previous` is commit 17517c72. Comparisons
use observations within the same campaign. [All 2,112 timings](global-specialization-context-vcpu.csv)

The register-only slowdown against ordinary chaining occurred with the
minimum support explicitly lowered to 45%. The default 50% gate rejected
that copy (4,095 of 8,192 arrivals) and produced a byte-identical ordinary
cache. On mixed facts the final optimizer produced identical cache bytes at
both thresholds. The final mixed comparisons establish no vCPU speedup over
ordinary chaining. Rebuilding both the Compute and Libbench captures
produced cache bytes identical to the previous optimizer on each capture.

### Pricing executed folds

The edge planner keeps the number of lowerable sites and computes the
minimum number visited on a completed path through the specialized TB.
It computes load and branch minima separately on the atomic host CFG using
a zero/one shortest-path search. A certified branch decision selects its
native successor. Unknown branches retain both edges. Cycles do not require
path enumeration. The ordinary icount-abort exit contributes no completed
path. The planner deducts the destination's exact steady-phase abort and
longjmp counts from the estimated private visits, down to zero. All those
interruptions could belong to the private context. Missing counts yield
zero credited completions. The guard still costs one test for every key
match. All quantities here are selection estimates.

Both the constant analysis and the planner follow the same native branch
edges. A conditional jump can target its own fall-through instruction.
Previously the constant analysis could discard that path when the branch
was known taken. A regression test joins two paths that write different
values and checks that a later comparison stays undecided. The previous
analysis fails that test. The original Compute and Libbench captures
contained zero such native label branches among 1,552 and 853 respectively.

Use `--fixture global-transitive-optional` with the 45% experimental gate
above to exercise six loads behind guest conditions. The old planner
credited 24,570 load folds across 4,095 estimated private visits. The new
path minimum is zero, so the emitted cache is byte-identical to ordinary
chaining. On a matching training input, separate breakpoint runs counted
4,095 visits to the private body and to each of the six rewritten sites.
On a matching held-out input, the same body ran 4,095 times and each site
ran zero times. The conflicting inputs never entered the private copy.
Both caches passed machine-code checks and replay produced both expected
held-out outputs without appending a TB. Compute, Libbench, and the earlier
register and mixed-fact configurations emitted byte-identical caches to
the preceding optimizer. [Probe counts, planner decision and machine-code checks](global-specialization-path-proof.json)

| Optional-load input | Previous guarded copy vs new ordinary chain, vCPU time | 95% paired interval |
|---|---:|---:|
| Training, matching | −2.81% | −5.23% to +0.02% |
| Training, conflicting | +0.80% | −0.70% to +3.75% |
| Held out, matching | +2.98% | −0.51% to +5.08% |
| Held out, conflicting | +2.90% | +0.58% to +5.38% |

Each row uses 96 paired observations on two pinned cores with balanced order.
Only the marker-delimited vCPU interval is scored. Intervals use 20,000
within-core bootstrap resamples of paired log time ratios. The planner's
minimum can discount a profitable path if the capture lacks the internal
branch counts needed to establish how frequently that path runs.
[All 768 timings](global-specialization-path-vcpu.csv)

On the earlier register case the path minimum retained all three load
folds and four branch folds. Single-stepping a hot, installed chain on
matching input found 15 native instructions in the ordinary guard and 37
in its consumer. The value-guarded version executed 17 in the guard and
32 in its consumer, including six NOPs. The combined counts were 52 and
49. Conflicting input executed 58 in each. In the mixed-fact case the
one-slot clone saved eight native instructions on either input and used
the same number of guard instructions. These traces cover one hot visit
from guard entry through consumer exit. They establish which instructions
ran. Cycle attribution requires a separate measurement.
[Executed native instructions in order](global-specialization-path-trace.csv)

To isolate the private consumer's rewrites on the register fixture, a
diagnostic build used the same link plan and private slot but emitted the
private body with an empty patch list. The public native bodies, public
records, slot descriptors, link rows, and private body address and size
matched the optimized build. Forty private code bytes differed. The
identity copy passed the linked machine-code checks and both held-out
replays. With identical placement this comparison can isolate the private
rewrites. Comparing either private build to ordinary chaining also changes
the predecessor guard and cache layout.

| Register input | Optimized vs ordinary | Identity copy vs ordinary | Optimized vs identity copy |
|---|---:|---:|---:|
| Matching | +0.25% [−2.73%, +5.44%] | +1.78% [−0.08%, +4.79%] | +0.83% [−3.70%, +3.36%] |
| Conflicting | +2.02% [−0.55%, +5.71%] | +4.10% [−0.54%, +6.57%] | −1.50% [−6.40%, +4.38%] |

Each input has 96 paired, order-balanced blocks across two pinned cores.
The earlier +4.05% matching-input slowdown against ordinary chaining did
not reproduce conclusively in this campaign. The private-body comparison
also spans zero. These data leave the cause of that timing difference open.
[All 576 timings](global-specialization-identity-vcpu.csv)

### Existing native direct edges

A survey of the original captures restricted each steady-phase profile to
exact, unflagged chain0/chain1 edges that match the captured source slot
and destination candidate. For each source exit, it applied the local
transfer to an unknown input, then compared ordinary and specialized
constant analysis on the destination. This explores a future entry mode.
The counts describe potential transformations before proof and linking.

| Capture | Bound direct arrivals | With a proposed full field constant | With an incremental fold at the destination | With a fold encodable on the cheapest completed path |
|---|---:|---:|---:|---:|
| Compute | 318,777,040 | 104,892,902 | 1,175,437 | 58,068 |
| Libbench | 235,985,631 | 82,427,544 | 67,464 | 67,464 |

The most frequent Compute example accounts for 486,049 arrivals. Its
source summary supplies guest r3 = 1. The consumer loads that value into
ebx with a three-byte instruction, then stores ebx to another guest
register. The current constant pass cannot put the five-byte immediate
move in that three-byte slot. This constrains what merely adding direct
edges could deliver. The survey counts arrivals, with no assumed cycle
saving. [Per-edge counts and native instructions](global-specialization-direct-survey.json)

### Folding a known load into its consumer

An incoming constant is useful even when it cannot fit in the original
load instruction. With the experimental pass parameter
`constant-propagation.fold_immediate_consumers` enabled, SCOPT tries the
combined space of the load and its sole immediate successor. Both operations
must belong to the same guest instruction. The loaded host temporary must
die at the consumer, the pair must have a single entry, and the replacement
must preserve observation and relocation boundaries. The encoder supports
32-bit register moves, integer arithmetic and tests, and exact full-word
stores to supported guest-state fields. It preserves the guest instruction's
native extent. The six-byte Compute load/store pair above still cannot
hold its seven-byte immediate store.

The `global-transitive-immediate` fixture exercises this from capture to
replay. The predecessor establishes r1 = 1. At private entry the original
seven bytes load r1 into r12d and add r12d to ebx. SCOPT can replace both
with a single immediate add. The linked-code checks certified the incoming
value, the four guarded predecessors and the private successor. Each of
two held-out inputs reached the slot 4,096 times and entered the private
body 4,095 times. Both produced the expected result. The default pass
setting leaves the ordinary chained cache byte-identical on this fixture.
[Linked-code checks for the three private builds](global-specialization-immediate-proofs.json)

| Measured private build and control | Held-out input 0 | Held-out input 1 |
|---|---:|---:|
| Short immediate add plus NOP vs ordinary chaining | +2.25% [−0.86%, +4.93%] | −0.29% [−2.56%, +1.19%] |
| Single seven-byte add vs ordinary chaining | +4.42% [+1.42%, +7.16%] | +5.00% [+0.76%, +9.22%] |
| Single seven-byte add vs same-layout private copy with original code | +1.25% [−4.04%, +5.39%] | +2.37% [−0.59%, +6.13%] |
| Independent repeat, single seven-byte add vs ordinary chaining | +1.92% [−0.98%, +5.16%] | +5.37% [+1.10%, +7.06%] |

Positive values mean more vCPU time between the guest markers. Each
comparison has 96 paired observations per input across two pinned cores
with balanced execution order. Brackets give 95% bootstrap intervals for
the median paired log ratio, resampled within core. Only the private body
bytes varied between the same-layout builds. Their public code, records,
guards, links and private body address and size matched. The repeat confirms
the loss on input 1. The comparison that isolates the rewrite leaves its
individual cost unresolved. A count of folded loads alone cannot justify
allocating this private copy. This option therefore requires explicit
selection through `--params` in a pipeline with edge specialization and
constant propagation. On the Compute and Libbench captures, rebuilding
the previous specialization pipeline with this option off and on produced
byte-identical caches to the preceding compiler in all four comparisons. [All 1,728 vCPU timings](global-specialization-immediate-vcpu.csv)

### Redundant state stores on native direct edges

The native-edge survey also compared guest-state writes against incoming
values. A full-word store of the value already in that field can be
redundant even if the successor has no constant branch or load to fold.
For each candidate edge we independently explored the original source
from unconstrained input, selected all feasible paths reaching its exact
native goto slot, and checked the proposed value on every such path.
We then checked the original destination against a copy with the candidate
stores removed, under just the established values and the capture's
observation contract.

| Capture | Candidate edges | Profiled arrivals on those edges | Edges passing both checks | Profiled arrivals on those edges |
|---|---:|---:|---:|---:|
| Compute | 38 | 2,363,592 | 6 | 65,269 |
| Libbench | 24 | 19,876,381 | 6 | 18,436,370 |

On the largest accepted edge the predecessor exits with CF = 1 and VF = 0.
The destination writes those same two values at native offsets 33 and 43.
All three destination paths checked equivalent when both stores were
removed. With unconstrained entry, or with either field set to the opposite
value, the checker reported a mismatch. Other predecessors therefore
still need the general entry. The 16,750,067 profiled arrivals measure
opportunity. Realizing it requires binding a specialized body to the
certified source slot, preserving the general entry, and measuring vCPU
time against the existing native chain. The surveyed caches execute the
original stores. [Per-edge proof outcomes and negative controls](global-specialization-native-store-proofs.json)

### Merging state writes at the public entry

The Libbench successor above writes adjacent 32-bit fields. When the upper
word is the sign extension of the lower word, x86-64 can write both with a
single aligned immediate store. This works for arbitrary incoming values
and keeps the existing chain and public entry. The opt-in
`merge-state-stores` pass checks alignment, instruction boundaries, control
flow, relocations, and references into the proposed rewrite. The compiler
tracks both written fields through constant propagation and exit summaries.

The first experiment revealed a linker interaction. Applying a same-size
edit anywhere in a public TB excluded that whole TB from helper
specialization. Compute lost five of 28 specialized calls and Libbench lost
three of 25. The linker now reconstructs the declared edits and placement,
rechecks eligibility on the final caller, and requires the original and final
proofs to select the same target. Both measured arms retained all 28 and 25
specializations, respectively.

| Capture | Public store pairs merged | Public TBs changed | Additional private TBs changed | Changed bodies proved equivalent to ordinary O4 |
|---|---:|---:|---:|---:|
| Compute | 363 | 362 | 1 | 363 of 363 |
| Libbench | 186 | 184 | 0 | 184 of 184 |

Public record bytes, chain slots, and chain links matched O4 on both captures.
The symbolic comparison used the emitted code and unconstrained entry state.
Whole-program incoming facts matched at all 193 Compute and 116 Libbench
contexts examined. Each capture also passed three held-out replay pairs
without appending TBs.

| Held-out workload | Paired runs | Median change in vCPU time | 95% bootstrap interval |
|---|---:|---:|---:|
| Libbench | 144 | −0.213% | −0.551% to +0.037% |
| Compute, full | 72 | −0.026% | −0.481% to +0.418% |
| Compute, short | 72 | +0.118% | −1.790% to +1.243% |

The comparison times only the guest execution window. Negative values
indicate less vCPU time. Each pair compares ordinary O4 with O4 plus store
merging on the same input and core. The interval uses 20,000 stratified
resamples of paired log time ratios within each core and input, excluding
warmups. All three intervals include zero. The pass remains opt-in.
[All 576 measured vCPU windows](global-specialization-store-merge-vcpu.csv)

The initial raw-capture-to-final-cache audit flagged specialized helper pool
entries in its byte audit. V2 now verifies the exact source and placed words
and their captured pool-indirect callers. This check passes on ordinary O4
for both captures. V12 now includes callers whose only edit was helper
rebinding. It reports unresolved helper equivalence in 25 Libbench callers
and 28 Compute callers on ordinary O4. The separate guarded-entry check also leaves three Compute field
facts unresolved on ordinary O4 and on the candidate. The differential
proof above compares two caches with the same helper targets and does not
establish those helper contracts.

### Profiling the TLB index in ordinary O4

We sampled the running vCPU during the guest benchmark window on three held-out
inputs per capture. Linux denied both hardware-cycle and software task-clock
perf events on this host. A separate observer polled the marked thread's
scheduler CPU time, requested a debugger stop on that thread at randomized
intervals, and recorded its native instruction pointer. We ran two trials
per input at each of two nominal intervals (0.45 and 0.90 ms). We mapped
each address to the actual O4 public and private record ranges. Within a
public record we identified a TLB lookup only when the captured memory
window still matched the linked bytes at its original location and the
decoded sequence matched the table index, tag check, and addend load.
That count excludes the guest load or store itself.

| Ordinary O4 | vCPU samples | In public TB code | In a matched TLB lookup | In the TB lookup helper |
|---|---:|---:|---:|---:|
| Libbench | 6,339 | 5,819 (91.8%) | 1,300 (20.5%) | 195 (3.1%) |
| Compute, full | 10,678 | 7,851 (73.5%) | 2,199 (20.6%) | 536 (5.0%) |

These are sampled instruction pointers. They locate hot sequences but cannot
attribute a stall to an individual instruction. The separate timing runs
below used the usual window markers with the sampler disabled.
[Per-run sample counts](tlb-index-profile.csv)

The hot sequence copies the guest address to a temporary, shifts it right to
form the table index, and masks the low 32 bits. A three-operand BMI2 rotate
can read the source and produce the shifted low bits directly. For shifts
of 1 through 32, every bit wrapped around by a 64-bit rotate lands in the
upper half. The unchanged 32-bit AND discards that half and sets the output
flags. The CPU-state mask read, the table and permission checks, the guest
memory access, and the slow-path branch are still executed. This works
independently of the guest address, firmware, or profile frequency.

Use `scopt optimize -O4 --fold-tlb-index` with the usual O4 inputs.
The compiler requires a matching BMI2 capture and CPU layout, preserves
the seven-byte span, and recomputes the proof on the final public code and
inheriting variants. The checker decodes both sequences independently and
proves their masked results equal for all inputs before comparing the rest
of each load/store block. SCOPT records the host requirement in the artifact
sidecar. A bare cache loaded directly by QEMU requires an x86-64 host with
BMI2.

| Integrated SCOPT option vs ordinary O4 | Pairs | Median change in vCPU time | 95% bootstrap interval |
|---|---:|---:|---:|
| Libbench | 120 | −1.649% | −2.358% to −1.026% |
| Compute, full | 60 | −1.792% | −2.680% to −0.917% |
| Compute, short | 60 | −0.962% | −4.719% to +2.103% |

These are median paired log time ratios transformed to percentages. The
intervals resample pairs within core and input (20,000 bootstrap replicates).
Each workload used two pinned cores and three inputs, with both execution
orders. All guest outputs matched their oracle. The short Compute interval
includes a slowdown. [All 480 vCPU windows](tlb-index-vcpu.csv)

The integrated option changed 1,382 index sequences in 342 Libbench public
TBs and 3,406 in 818 Compute public TBs. Comparing final cache bodies against
ordinary O4 accounted for every changed byte as one of those rewrites.
Public records, chain slots and links, private bodies, and the 25/28
specialized helper calls matched ordinary O4. Each capture also passed
three V10 differential replay pairs against the raw snapshot with zero
appended TBs. The separate whole-cache helper-contract and guarded-entry
audit limitations above still apply.

### Native register forwarding across ordinary chained blocks

SCOPT ranked the exact ordinary `chain0` and `chain1` transfers in each
steady-state profile and checked the 24 busiest source slots. Each check
started from arbitrary state at the ordinary predecessor entry. It tracked
registers, flags, guest and frame memory, path conditions and helper events
through the native jump. Candidates were derived at the consuming
instruction and rechecked against all successor paths. A second comparison
tested each cumulative candidate from arbitrary state at the ordinary
successor entry. This separates changes that rely on the predecessor from
those that can work in the original block.

| Profile | Transfers examined / exact ordinary transfers | Edges checked | Edges with edits | Accepted edits | Edited successors also proved from arbitrary entry |
|---|---:|---:|---:|---:|---:|
| Libbench | 152,936,535 / 235,985,631 | 24 | 4 | 7 | 1 |
| Compute | 238,274,811 / 318,777,040 | 24 | 0 | 0 | 0 |

The absence of edits on these Compute edges applies to the specific
CPU-state load/store rewrites tested. The five most frequent edges led to
blocks that reload guest register 7 at host offset 15. On these edges the
checker found no available host register it could use at that instruction.
[Per-edge counts, code identities, rewrites and proofs](native-edge-profile-proofs.json)

On one Libbench edge the predecessor held guest register 2 in R12D and
had already set CF and VF to the constants the successor would store.
A separate instrumented replay counted 8,374,652, 8,375,605 and 8,374,868
visits within the guest timing window for three held-out inputs.
The ordinary entry remained available. We compared adding a private copy,
preserving its offset within a 4 KiB page, and moving the ordinary copy so
the specialized one kept the original address. The timing runs used
uninstrumented code.

A different Libbench block stored EBX back to guest register 3 when the
field already held that value. Its full-entry proof made an in-place timing
experiment possible. The public candidate differed from ordinary O4 by
three bytes at offset 251. Both caches had identical record bytes, chain
tables and private bodies. The primary and replication trials used the
same three held-out inputs and separate pairs of physical cores.

| Libbench change vs ordinary O4 | Paired comparisons | Median change in vCPU time | 95% bootstrap interval |
|---|---:|---:|---:|
| Append an unchanged private copy | 72 | +1.034% | +0.548% to +1.352% |
| Private copy with matching page offset, remove two stores | 72 | +0.021% | −0.383% to +0.232% |
| Private copy at original address, forward register and remove two stores | 108 | −0.052% | −0.304% to +0.161% |
| Remove the public three-byte store, first trial | 120 | −0.466% | −0.683% to −0.111% |
| Same public change, replication | 144 | +0.020% | −0.268% to +0.358% |

Each pair or triple ran on the same core and input in balanced, shuffled
order. The measured quantity was the vCPU thread's scheduler time between
the guest START and DONE markers. Cache loading, process exit and warmup
runs were excluded. All retained runs matched their guest output oracle.
The intervals use 20,000 bootstrap replicates of paired log time ratios
stratified by core and input. The independent trial did not reproduce the
initial in-place gain. Neither rewrite is enabled in ordinary O4.
[Individual measured windows](native-edge-vcpu.csv)

### Register reuse across native memory paths

The opt-in O4 pass `--reuse-address-values` tracks register expressions across
the fast and returning slow paths of a memory access. In two frequently
executed Compute blocks, R12D retained the value of EBX + 12 across both
paths. SCOPT could replace the later ADD with a register copy. In other
blocks the result was already in the destination, with the required high
bits clear, so SCOPT could remove the calculation. HostSym checks the full
TB, including the next guest access, after normalizing low-word displacement
arithmetic. The original and candidate Compute blocks each had three paths.

| Release capture | Changed public TBs | Replaced by register copy | Removed with NOP padding |
| --- | ---: | ---: | ---: |
| Compute | 105 | 81 | 42 |
| Libbench | 39 | 32 | 17 |

The O4 control and candidate used the same release executable, ordinary warm
snapshot, helper profile and held-out inputs. Each pair ran on the same
pinned core, with balanced order. Every guest output was checked. The table
reports the geometric mean of paired candidate/control vCPU time ratios
as a percentage change, with two-sided 95% paired log-ratio intervals.
Startup, shutdown, profiling and the first warm-up block are excluded.

| Workload | Measured pairs | Change in vCPU time |
| --- | ---: | ---: |
| Libbench | 96 | +0.48% [−1.06%, +2.05%] |
| Full Compute | 36 | +0.19% [−0.28%, +0.66%] |
| Short Compute | 36 | −0.74% [−3.06%, +1.62%] |

The first 48 Libbench pairs included a candidate/control ratio of 1.98. The
repeat on two different cores gave +0.05% [−0.22%, +0.33%] over 48 pairs.
The pooled result retains all observations. Default O4 reproduced the
previous release's public records and bodies, private bodies and semantic
extension on both captures. [Per-run vCPU measurements](native-program-evaluation/address-reuse-vcpu.csv)

In separate debugger replays, all nine memory operations in the two sampled
Compute blocks executed on each of three short and three full inputs. Every
slow-path entry counter was zero inside those windows. Five adjacent pairs
used the same guest address and MMU index, and all five switched between a
read and a write. Those accesses have distinct permission tags. Register
reuse preserves every software TLB lookup and guest memory access. The
observed hit counts establish an opportunity to study reuse of the TLB slot
address. They cannot establish that a future access is permitted. In a separate
full-CFG liveness scan, three of the five pairs had a free callee-saved
register between the two access windows. Saving a TLB slot there would also
require proving that its table is still valid or recomputing it after a
returning miss.

### Reusing a software TLB slot across adjacent accesses

SCOPT's full native CFG can establish when two index calculations consume
the same zero-extended guest address. Both must shift it by the same amount
and use the same MMU descriptor. The analysis checks the ordinary path, the
returning memory helper and independent entry points. Run the inventory
from `tools/scopt` with the capturing executable's bound CPU layout.

```sh
python -m experiments.tlb_slot_pairs "$SNAPSHOT" --include-code
```

| Capture | TBs with pairs | Adjacent pairs | Pairs with scratch registers for the guarded lookup |
| --- | ---: | ---: | ---: |
| Compute | 135 | 207 | 120 |
| Libbench | 50 | 83 | 42 |

The two highest-ranked eligible Compute TBs had 29,101,107 and 28,975,557
steady-state training entries. Three disjoint pairs in them had spare
registers. The guarded candidate saved the slot pointer, mask and table
base at the first access. The second access reused the pointer only after
checking the saved geometry. A returning first miss cleared the saved
pointer. Both accesses kept their own permission comparison, addend load,
guest access and slow helper. The guarded bodies grew by 56 and 112 bytes.
A relocation control placed the original blocks at the same two addresses
as the guarded blocks. A second candidate kept just the shifted guest
address across the pair and read both descriptor fields afresh. This fit
in the original combined prefix lengths and kept both TBs at their
original addresses. The rest of each cache, including the private bodies
and the semantic extension, matched ordinary O4.

The figures are geometric mean changes in vCPU thread time between the
guest START and DONE markers. Each cell uses 36 matched comparisons across
three held-out inputs and two physical cores. The replication used different
cores and all execution orders. Both trials exclude warm-up, cache loading
and shutdown and check the guest output in every arm. Brackets give 95%
percentile bootstrap intervals from 20,000 resamplings of log ratios
within core and input.

| Compute workload and comparison | First trial | Replication |
| --- | ---: | ---: |
| Full, guarded vs O4 | +1.23% [+0.76%, +1.71%] | +1.68% [+0.90%, +2.33%] |
| Full, guarded vs relocation control | +0.25% [−2.61%, +1.95%] | +1.62% [+0.66%, +2.40%] |
| Full, shifted address vs O4 | +0.27% [−0.20%, +0.75%] | +0.46% [+0.03%, +0.90%] |
| Short, guarded vs O4 | −1.30% [−3.21%, +0.67%] | −0.74% [−2.95%, +1.38%] |
| Short, guarded vs relocation control | +0.54% [−1.35%, +2.40%] | +0.10% [−2.03%, +2.27%] |
| Short, shifted address vs O4 | −1.78% [−4.05%, +0.42%] | +0.79% [−0.92%, +2.55%] |

The guarded fast path still reads the descriptor four times per pair. It
trades a second shift, mask and add for permission-independent geometry
checks and extra branches. The shifted-address variant also retains all
four descriptor reads and pays to preserve the shifted value. The timing
results support leaving both variants experimental. These comparisons
measure incremental cost over O4.

In separate debugger replays we forced the first access down its real slow
path once at each of the three sites, then let the next visit branch
normally. Across the three caches, three inputs and both workload lengths,
all 54 forced paths entered the original slow code. All 108 second-slot
observations matched an independent calculation from the live guest
register and descriptor. All 18 guest outputs matched their oracles.
Native tests also execute the emitted prefixes with changing masks, table
bases, permissions and addends, including a returning helper whose volatile
registers happen to match the *new* geometry.

[Per-run vCPU windows](native-program-evaluation/tlb-index-vcpu.csv) ·
[Capture identities and exact experimental records and bodies](native-program-evaluation/tlb-index-artifacts.json)
