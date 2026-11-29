# BOLT replay of an ordinary x86-64 SuperCache

For work aimed at improving production scopt, benchmark the current packaged
`scopt optimize -O4` as the reference. Keep its pipeline ID and pass receipts,
verify the artifact loads in the intended runtime, and compare the proposed
addition directly against that artifact on the same workload, QEMU, board and
inputs. Report the stock-QEMU comparison separately. The ordinary-cache
experiment below measures the public-TB importer in isolation.

Run the experiment from the repository root with the scopt Python dependencies, GNU binutils, and LLVM BOLT installed. Supply a fresh output directory and the SCM capture that belongs to the input cache.

```sh
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/weighted --bolt /path/to/llvm-bolt
```

Replay `work/weighted/candidate.sc` with the same QEMU binary, arena address, and firmware as the source cache. QEMU writes to its cache during replay, so stage a fresh copy for each run. The tool targets ordinary public TBs in captures with x86-64 host code and v1 TB chunks. The original SCM describes the source cache. The output is a runtime replay artifact.

The tool writes the input and optimized ELFs, the estimated branch counts in `heuristic.fdata`, the BOLT log, and an import report to the work directory. The report lists each imported TB, the number of TBs whose operation order changed, how often the final cache preserved BOLT's order, and the reasons for any original bodies retained.

## What the optimizer sees

Each TB has its own ELF function. The profile generator seeds all TBs equally, propagates heat over unambiguous static guest transfers, and weights guest backedges 4 to 1. It estimates one slow TLB path or interrupt exit per 1,024 opportunities. Straight-line fall-through edges into joins also carry counts. These values are static estimates. They require no input-specific execution trace.

The exporter supplies ELF relocations for the runtime exits and RIP-relative operands. It models mutable TB-chaining slots as tail jumps. An indirect exit with one statically captured guest destination can contribute an edge to the layout profile. QEMU still performs the runtime lookup and register-indirect jump. The symbols in this ELF model QEMU's runtime ABI and the ELF is an offline optimizer input.

## What returns to QEMU

The importer walks the original and optimized control-flow graphs together. It checks both outcomes of each condition and follows transparent jumps. It emits the matched BOLT operations and layout, binds helper and literal-pool references, aligns the mutable jump fields, and reconstructs the cold reset paths QEMU uses before it installs a chain. It regenerates the guest-PC search table and checks the recovery state at helper return addresses. The final machine code is decoded again to check branch destinations, fall-through, runtime exits, and relocation values.

QEMU's search table has one ordered interval per guest instruction. The importer applies that constraint to the final layout and reports when it changes BOLT's operation order. It pins a source TB if the verified correspondence fails. The output is published after a strict cache readback.

## Timing controls

```sh
# Same profiled BOLT output, with the TBs placed in source record order.
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/capture-order --function-order capture

# Full reimport with an unprofiled BOLT run, also in source record order.
PYTHONPATH=tools/scopt python3 -m experiments.bolt_weighted \
  source.sc capture.scm work/unweighted --profile none --function-order capture
```

Use identical guest inputs and timing markers for stock QEMU, the original warm cache, and these candidates. Measure the guest work window separately from cache construction and startup.

## FreeRTOS Cortex-M3 compute result

Measured on 2026-11-29 with LLVM BOLT 20.1.8, an ordinary warm cache captured by FastDyn QEMU `aacca05` (10.0.50), and Ubuntu stock QEMU 8.2.2. The firmware ran on `mps2-an385` with single-threaded TCG, a 32 MiB TB cache, a pinned CPU, and ASLR disabled. The three older held-out inputs supplied evaluation data only. Each input had one warm-up and eight randomized paired blocks. All 135 launches matched the stock 16-word output. Timings cover the guest START–DONE window.

| Candidate | Reference | Speedup | Paired 95% bootstrap interval |
|---|---|---:|---:|
| Original warm cache | Stock QEMU | 0.929× | 0.909–0.942 |
| Unprofiled BOLT, capture order | Original warm cache | 0.990× | 0.977–1.014 |
| Heuristic BOLT, capture order | Original warm cache | 1.004× | 0.991–1.018 |
| Heuristic BOLT, BOLT function order | Original warm cache | 0.999× | 0.988–1.008 |
| Heuristic BOLT, BOLT function order | Stock QEMU | 0.923× | 0.906–0.939 |

Speedup is reference time divided by candidate time. Each estimate is the geometric mean of three per-input median paired ratios. The intervals resample whole paired blocks across the inputs. The synthetic profile supplied 20,085 internal edges and resolved 1,234 static guest transfers, including 288 static lookup exits.

BOLT accepted a profile for all 1,101 TBs, shortened 10,036 instructions in the offline ELF, and reported basic-block layout changes in 545 functions. A separate count of matched operations found a changed relative order in 448 TBs. The final cache preserved BOLT's order of those operations in all 1,101 TBs. The linker restored QEMU-specific patch fields and reset stubs. The public code and pool footprint decreased from 527,924 to 520,996 bytes.

In separate runs with TB-chaining disabled for entry counting, all 1,101 TB bodies matched the candidate bytes in QEMU's live memory at the start marker. Those bodies covered 99.964–99.969% of the measured entries. All ten busiest TBs on each input ran changed code. Rebuilding the candidate produced byte-identical output.

On input 1, the profile recorded 112.29 million matched chained exits. Weighting the shortest native path to each observed exit by its count gave 66.383 instructions for the original cache and 66.356 for the BOLT cache. The mean byte count along these paths fell from 292.21 to 285.37. These static path estimates quantify the change in the hot code. They do not measure retired instructions. Across three separate vCPU sampling runs on input 1 with normal chaining, 1,645 of 3,341 samples landed in the QEMU runtime, including 772 in `helper_lookup_tb_ptr` itself. The BOLT rewrite changed the layout around these lookups and preserved their runtime semantics.

### Packaged O4 reference on the older compute workload

On the same FreeRTOS ELF and three evaluation inputs, packaged O4-r3 ran all
eight passes with edits. The fork used its generic Cortex-M3 board with flash
at address zero, where the sealed producer requires immutable executable
memory. The older MPS2 setup maps this range as writable RAM. The three training
profiles matched the sealed snapshot exactly. Host-inline embedded one
`helper_shl_cc` site. It selected 110 `helper_lookup_tb_ptr` sites accounting
for 20,300,360 calls in the counted training replay and refused them as
`selected_root_unsupported`. This QEMU implementation of the helper creates
a stack frame and makes an indirect call. Both exceed the selected-root
inliner's supported forms. O4 also made 104 return-chaining edits and 182
static-chaining edits, and emitted 65 firmware regions. Separate counter runs
confirmed that QEMU loaded the composed cache in trusted mode and activated
62 regions on each evaluation input.

| Reference | Reference time / packaged O4 time | Paired 95% bootstrap interval |
|---|---:|---:|
| Unoptimized sealed cache, same fork and board | 1.283× | 1.247–1.310 |
| Uncached fork, same fork and board | 1.326× | 1.293–1.354 |
| Ubuntu stock QEMU 8.2.2 on MPS2 | 1.062× | 1.040–1.072 |

Each input had one warm-up and eight randomized paired blocks per comparison.
All 108 launches matched the stock 16-word result. The guest START–DONE
window excludes cache loading and process startup. These launches used guest
semihosting directly. The stock comparison includes the board difference,
and the production FastDyn plugin path needs separate timing. The ordinary
public-TB BOLT importer rejects this O4 artifact at its extension check.

### BOLT function ordering on top of O4

`experiments/bolt_layout_bridge.py` accepts the `llvm-cache-layout` graph and
runs LLVM BOLT's CDSort on an ELF model of its public TB footprints and
profiled transfers. It verifies the function sizes and reads their order back
from the ELF. The scopt linker applies that order while emitting the composed
cache, including the native helper splice, chain slots and private firmware
regions. This experiment measures public function placement. The machine
instructions in the model serve only to communicate sizes and edges to BOLT.

To reproduce the candidate, copy the current packaged `pipelines/O4.toml`,
give the copy a new pipeline name, add `ANNOTATE`, `PIN` and `LAYOUT_ORDER`
to its existing capabilities, and append these passes in order. Set `bridge`
to the absolute executable path. For a BOLT installation outside the bridge's
search path, point it at a wrapper that invokes the script with
`--bolt /absolute/path/to/llvm-bolt`. Optional `--work <fresh-directory>`
retains the graph, profile, ELFs and resulting order.

```toml
[[pass]]
name = "hotcold-partition"
version = 1
params = { phase = "steady", coverage = 0.99 }

[[pass]]
name = "llvm-cache-layout"
version = 1
params = { phase = "steady", estimate_general_reuse = true, bridge = "/absolute/path/to/bolt_layout_bridge.py" }
```

Run the copy with `--pipeline <copy>` using the packaged reference's inputs.
Verify that its O4 stages ran and that the layout receipt says
`cache_directed_layout`. A fallback receipt measures scopt's fallback sorter.

On the older compute workload, O4 with this layout measured **1.004× versus
packaged O4** (paired 95% interval **0.990–1.013×**). All 54 launches matched
the stock output in a separate randomized comparison with the same three
inputs and eight measured blocks per input. Both builds produced identical
host-inline cache bytes, made the same numbers of edits in every O4 stage,
and activated 62 trusted regions on every input in diagnostic runs.

Of 474 hot public TBs, 409 were also sources for private code. The training
profile cannot distinguish executions of those copies, so the layout pass
excluded them from BOLT's graph. BOLT reordered 63 of the 65 modeled
functions. The scopt linker moved 576 public TBs overall. The graph carried
24.0 million of 375.2 million counted transfers (6.4%), including estimated
reuse of guarded static targets. The interval spans a small gain and a small
regression. These results support retaining packaged O4 as the reference.

### Copy-aware synthetic profile for O4

To exercise BOLT on the private code, keep the packaged O4 reference and the
`hotcold-partition` step above. Replace the experimental candidate's final
`llvm-cache-layout` step with the following. Use a bridge wrapper with
`--work <fresh-directory>` to retain the independent ELF evidence for replay
verification.

```toml
[[pass]]
name = "bolt-copy-layout"
version = 1
params = { bridge = "/absolute/path/to/bridge-wrapper" }
```

The pass previews O4's linked cache and constructs a node for every public TB,
specialized variant and private region member. A linked private edge names its
exact member and displacement field. Residual static exits use the sealed
translation context, and a specialization guard can target its variant.
The synthetic counts seed firmware entry candidates, split a small prior among
copies of each source, favor backward guest branches four to one, and propagate
flow with damping. Unknown exits absorb flow. Counts are estimates. O4 uses
its training profile for its own passes and for selecting movable public TBs.

QEMU expects region members to be contiguous with the entry first. The bridge
creates an ELF for each set of functions it can legally reorder together.
Counts arriving from outside each set contribute to the function entry counts.
The global graph retains cross-set edges for the distance calculation. Each
optimized ELF supplies the order for its public set or its region's movable
members. The linker remaps member indices and patches branches into the new
addresses. Region activation priority stays in the original order.

Verify a candidate against its exact packaged O4 reference and the retained
bridge work directory:

```sh
PYTHONPATH=tools/scopt python3 -m experiments.bolt_copy_verify \
  reference/cache.sc candidate/cache.sc work
```

The verifier reads the optimized ELF symbols, the bridge's order, both native
directories and their branch displacements. It checks each layout group against
its actual cache addresses, each private jump against its original logical
destination, and every linked private jump against a positive synthetic profile
edge. Supplying the original cache as the candidate detects a dropped reorder.

On the older FreeRTOS compute workload, the graph contained **22,151 native
bodies** (13,772 public TBs, 8,378 private members and one specialized variant).
It assigned positive weights to all 9,691 linked private branches. BOLT 20.1.8
read nonempty profiles for all 8,787 movable functions in 66 placement groups.
An independent reader checked the counts and native call destinations for the
10,235 within-group transfers in the model ELFs. The final cache reproduced the
optimized symbol order in every group. Relative positions changed for 473 public
TBs and 8,162 private members. On each of the three evaluation inputs, a separate
run verified all 9,691 private branch displacements in QEMU's live code arena at
START, produced the stock output and activated 62 trusted regions.

| Comparison | Speedup | Paired 95% bootstrap interval |
|---|---:|---:|
| Copy-aware BOLT vs packaged O4 | 0.985× | 0.974–0.998 |
| Copy-aware BOLT vs same placement with original relative orders | 1.002× | 0.986–1.014 |
| Same placement with original relative orders vs packaged O4 | 0.988× | 0.974–1.006 |

Each input had one warm-up and 12 measured randomized blocks. All 117 launches
matched the stock 16-word output. The comparison uses the same QEMU, board,
cache contract, semihosting markers and inputs in every arm. The control sends
the same sets through scopt's linker in their original relative address order.
The linker still packs the public hot set, which differs from O4's placement.

The modeled share of transfers within a 4 KiB page rose from 56.5% to 63.8%.
In an independent vCPU sampling run on packaged O4, the hottest decile
predicted by the synthetic counts contained 1,988 of 2,105 samples in movable
code. Across all 3,493 samples, 1,316 fell outside the modeled native bodies.
These observations show hot code was reached and layout changed. They do not
measure hardware cache misses or attribute the timing difference to a particular
CPU event.

A private-only ablation (`place_public = false` in `bolt-copy-layout`) measured
**0.999× versus packaged O4** (0.983–1.012×, 95% paired interval). The separate
comparison used the same three inputs and 12 measured blocks after warm-up,
with 78 matching launches. All 13,772 public records and bodies and the
specialized variant were byte-identical to O4. The private layout reproduced
BOLT's requested local orders and moved the same 8,162 private member positions
as the combined candidate. Taken together, the timings show no measurable
gain from private-member ordering alone. The combined slowdown is consistent
with the cost of packing the public hot set. Hardware instruction-cache miss
counters were unavailable on this host. This experiment exercises BOLT function
ordering. O4 instruction-level rewriting is outside the measured path.
