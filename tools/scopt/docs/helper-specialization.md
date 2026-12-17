# TCG helper specialization

`scopt helper-sites` lists helper calls in an original scopt import. `scopt helper-catalog` builds native O3 variants for the calls you choose. You can build all proven argument combinations, specialize a single helper, or restrict specialization to exact call sites. O4 enables native helper selection automatically on a QEMU executable with a linked catalog.

When native inlining has changed a public TB, SCOPT can still specialize a surviving helper call. It matches the splice certificates to the captured TB, reproduces its placed bytes, then maps the original argument proof to the surviving call. The linker checks every captured and decoded reader of the destination pool word before rebinding it. A call removed by inlining has no slot to rebind.

When the linker moves a whole TB, SCOPT reproduces the relocation and verifies the linked bytes. It rechecks the helper arguments at the new address and specializes a call only if both placements prove the same target and the destination pool word passes the reader checks.

## Choosing a native helper that removes work

A specialized function can compile to a move of an already-bound argument
followed by a jump to the same function as the original helper. Automatic
selection now inspects the two ELF bodies. Other matching clones, including
those that fold a branch, take priority. If only redundant moves
remain, it can bind the caller's pool word directly to the shared
implementation. This requires an authenticated, bounded destination with
an indirect-call landing instruction. The ordinary wrapper remains available
when the destination cannot be verified. Explicit catalog site selections
retain the requested implementation. The artifact's `destinations` histogram
counts actual call sites by final symbol.

With `--prove-helper-calls`, SCOPT checks the complete forwarding wrapper and
its jump destination against the capture executable. Both calls enter the
same function with the same registers, flags, memory and return address.
The verifier retains the original helper's effects, including faults and
nonreturning calls. An `identical_tail_entry` receipt records this proof.

The [Cortex-M4 fixture](../tests/qemu/helper-tail-arguments.S) checks the
floating-point result and status register. The previous selector rebound
64 multiply sites and one divide site to wrappers that added an immediate
move. Automatic selection sent those sites directly to the shared
implementations. Independent linked-cache validation proved all 65 calls
across two TBs. A separate debugger replay reached the multiply wrapper in
the previous cache and went directly to the implementation in the new cache.

To replay the fixture on a build with a passive VFP helper catalog, run
`python tools/scopt/tests/qemu/offline_helpers.py "$QEMU" --case forwarding`
with SCOPT installed. Add `--prove-helper-calls "$SOLVER_PYTHON"` to exercise
the native proof with the capture's CPU-state layout.

| Fixture experiment | Change in vCPU time vs preceding selector | Change vs ordinary warm cache |
| --- | ---: | ---: |
| Keep original wrapper at the redundant sites | +0.44% [−0.88%, +1.76%] | −0.26% [−1.27%, +0.79%] |
| Enable the existing tail-folding pass in both arms | −10.37% [−11.45%, −9.28%] | −10.31% [−11.31%, −9.36%] |
| Automatic helper selection, standalone tail-folding pass off | −9.89% [−10.81%, −9.00%] | −9.91% [−10.83%, −8.95%] |

Each row used 36 matched triplets over two pinned cores, with all six execution
orders balanced per core. Brackets give 95% paired bootstrap intervals,
stratified by core. Each window covers 9.6 million guest multiplies. The
timing reads the vCPU thread's scheduled time between the guest's ready and
done markers. These are public-TB linker measurements on the focused fixture.
Rebuilding ordinary O4 on the Libbench and Compute release snapshots produced
identical TB bodies, records, private bodies and semantic extensions to the
preceding release. [Per-window timings](native-program-evaluation/helper-arguments-vcpu.csv)

### Testing an unused caller argument

The standalone native checker accepts `--omit-candidate-argument INDEX`
alongside an original `--argument INDEX WIDTH VALUE` binding. It gives the
candidate an independent, unrestricted 64-bit input for that register and
compares every feasible return and ordered state store. The reported volatile
register differences still require a caller continuation check.

The release shift helper passed this stronger check for its constant input
of one. On full and short Compute, an experimental cache replaced all five
corresponding `mov esi,1` instructions with equal-length NOPs. All held-out
guest outputs matched. In the independent repeat, 60 paired windows per
length gave +0.05% [−0.20%, +0.31%] on full Compute and +0.05%
[−1.92%, +2.11%] on short Compute. SCOPT retains those caller instructions.

## Checking the caller and the native variant

SCOPT discards scalar argument facts at guest instruction boundaries, recorded
recovery and load/store continuations, jump reset targets, the alternate trusted
entry and address-taken local entry points. A target inside an instruction
invalidates the local proof. Before rebinding a pool slot, the linker also
decodes the caller operands and checks every required argument at its ABI width.
A profile count influences selection only after the caller establishes the value.

On Libbench all 25 selected sites passed this second check. All 28 passed on
full Compute. Both final caches matched the preceding compiler byte for byte.
The concrete case this fixes is a literal definition before an alternate
entry. A caller arriving through that entry can supply a different value.

The [native leaf checker](../tests/qemu/helper_leaf_equivalence.py) compares
two final ELF functions using angr's VEX semantics and a solver. It runs in a
separate Python environment with `angr==10.0.9`. Supply the captured SysV
integer signature and the specific bindings to check. For example:

```sh
python tools/scopt/tests/qemu/helper_leaf_equivalence.py "$QEMU" \
  helper_shl_cc scopt_spec_helper_shl_cc_a1_i32_1 --argument 1 32 1 --return-bits 32
```

The checker explores both functions from shared symbolic inputs. At each
feasible pair of returns it compares the ABI return value, callee-saved
registers, stack pointer, and every ordered store address, width and value.
The admitted instruction subset permits local branches and scalar register
operations. Data reads, child calls, unresolved control flow and path bounds
prevent a successful verdict.

To require a proof at link time, add `--prove-helper-calls SOLVER_PYTHON`
to an ordinary `scopt optimize -O4` invocation. Point it at the Python
executable in the isolated solver environment. This option verifies the native
bytes from the capture executable and the actual placed caller. It checks
all 64 return bits, every ordered CPU-state store and the complete input
domain permitted by the caller. A caller can use a different scratch value
or arithmetic flags only after overwriting them. SCOPT checks that overwrite
in the emitted code before accepting the substitution.

If a native helper or its continuation lacks a proof, SCOPT keeps that
pool slot generic for every call that reads it. It rebuilds the remaining
proposal from the original placed bytes and checks the entire caller again.
Failure of a caller-wide check discards all proposed edits in that TB.
The artifact records accepted caller hashes and
refusal reasons under `x_specialize_helper_calls`. A later pass that changes
one of those callers or introduces an interior entry invalidates the proof.
The whole-cache checker can repeat the check via `certify_link` with
`helper_proof_python`, `qemu` and the original `helper_capture` for a
derived snapshot. Its per-caller verdict includes the offsets, arguments,
store ranges and feasible return-path count.

### Verification and replay on the release captures

The Cortex-M4 `mixed` replay adds a PSP read to the floating-point loop.
The verifier cannot model the native helper's memory reads. Previously,
that refusal discarded 64 multiply redirects and one divide redirect
across two TBs. Both PSP slots now retain their original target. Independent
linked-cache validation accepted all 65 redirects and rejected two controls
that each reinstated one unverified PSP target.

Across 36 matched triplets, the new proof-mode cache used **10.78% less
vCPU time** than the preceding proof-mode cache (95% paired interval
10.22–11.38%) and **10.64% less** than ordinary warm (10.09–11.19%).
The guest checks the floating-point result and status flags. Measurements
cover only the ready-to-done window, with all six execution orders balanced
on each of two pinned cores. Reproduce the checked cache with
`offline_helpers.py "$QEMU" --case mixed --prove-helper-calls "$SOLVER_PYTHON"`.
[Per-window samples](native-program-evaluation/mixed-helper-vcpu.csv)

Proof-mode O4 rebuilds of the Libbench and Compute release captures produced
identical public bodies, records, private bodies and semantic extensions
before and after this change. Their independent whole-cache checks accepted
83 and 230 caller equivalences, respectively.

Historical ArduCopter training facts matched constant-only forwarding
variants from the release catalog at 375 distinct call sites, with 2,510,529
recorded calls. In three archived flights, 21/7,306, 23/7,193 and 16/7,475
active-task samples had a verified native caller targeting one of those
wrapper symbols. The original flight executable also contained the
forwarding instruction sequences. These counts measure exposure on the
older build. A paired mission measurement on the current build is still open.

With the native proof enabled, the linker retained one of 25 proposed helper
sites on Libbench and four of 28 on Compute. All five target a specialized
shift. Rechecking the final links established 83 equivalences and 82 guarded
exits on Libbench, and 230 equivalences, 225 guarded exits and three
inter-TB facts on Compute. The Compute edge carried zero in guest R0, NF and
ZF. Its guards read independently unknown CPU-state bytes after guest memory
accesses. A single-trace fact query tracks each such byte across repeated
reads within that execution.

The table gives the percentage change in vCPU time for proof-mode O4. Each
cell gives the geometric mean of paired time ratios, its two-sided 95%
paired log-ratio t interval and the number of pairs. Runs used three held-out
inputs, pinned vCPUs and balanced execution order. Each replay checked guest
output and cache loading. The timed window excludes process startup and exit.

| Workload | Against ordinary warm cache | Against ordinary O4 |
| --- | --- | --- |
| Libbench | −32.15% [−32.39%, −31.90%], 48 | −0.26% [−0.77%, +0.26%], 48 |
| Full Compute | −13.17% [−13.63%, −12.71%], 36 | +0.32% [+0.09%, +0.55%], 72 |
| Short Compute | −9.68% [−12.44%, −6.82%], 36 | −0.46% [−2.63%, +1.77%], 72 |

All differing public TB body bytes between ordinary O4 and proof-mode O4
were in the 24 restored helper pool slots per capture. Their private TB
bodies matched. In the Compute training profile the 15 restored
`helper_v7m_msr` sites accounted for 1,053,702 calls. In Libbench one
restored `helper_udiv` site accounted for 240,000 calls. These counts
come from training and measure frequency, not per-call cycle cost.

To isolate the MSR family, a third Compute build restored the generic target
at just those 15 sites. The three-way run used all six execution orders.
Dropping MSR specialization changed vCPU time by +1.35% [−1.60%, +4.39%]
in 72 matched triplets. A separate two-way repeat gave +0.08%
[−1.91%, +2.10%] in 72 pairs. Both intervals include zero. The three-way
comparison of proof-mode and ordinary O4 also included zero, at +0.53%
[−2.06%, +3.19%]. Attribution of the small full-Compute difference to an
individual helper family remains open.

The ordinary warm inputs had no semantic extension. Their public records and
bodies matched the imported snapshots. Rebuilding ordinary O4 after the
verifier changes reproduced the timed public and private bodies, public
records and extension on both workloads. Per-run vCPU times, input IDs, core
IDs and within-block order are in the [paired measurement data](native-program-evaluation/helper-proof-vcpu.csv).

### Helper proofs after whole-program placement

The native proof checker accepts a caller moved by the whole-program layout
pass. It restores the original helper pool words in a temporary copy, replays
the declared same-width patches and relocations, and compares the resulting
record, code and search bytes with the placed caller. It checks that the
captured and placed call sites establish the same arguments. The final check
also examines emitted references from other public TBs, private variants and
firmware region members. SCOPT performs this work offline.

The release-capture experiment used the following options on the same
`scopt optimize` command for each input:

```sh
--pipeline b3-ph --helper-spec --prove-helper-calls "$SOLVER_PYTHON" \
    --enable specialize-returns --enable chain-returns --enable chain-static
```

Placement moved all 1,099 public Compute TBs and all 570 public Libbench TBs.
The preceding checker declined every moved caller. The revised checker proved
five calls on Compute and one on Libbench in this combined pipeline. Only
those helper target words changed between the two compiler versions. On
Compute the pipeline also propagated a constant across a TB edge, folded a
branch and removed a dead host operation. Rechecking the final cache
established 231 caller equivalences, 225 guarded exits and three inter-TB
facts on Compute, and 83 equivalences and 82 guarded exits on Libbench.

The table gives percentage change in marker-to-marker vCPU time. Negative
values mean faster execution. The first two columns use the same 36 matched
triplets per workload with balanced ordering across all six permutations.
The independent repeat used 96 matched pairs for Libbench and 36 each for
full and short Compute. Brackets give 95% paired bootstrap intervals for
the geometric mean time ratio, stratified by core and held-out input.

| Workload | Combined pipeline vs ordinary warm cache | Helper-proof change alone | Helper-proof change alone, repeat |
| --- | ---: | ---: | ---: |
| Libbench | −33.27% [−33.45, −33.09] | +0.57% [+0.16, +0.99] | +0.041% [−0.259, +0.355] |
| Full Compute | −13.22% [−13.68, −12.80] | −1.06% [−3.38, +0.32] | −0.218% [−0.592, +0.161] |
| Short Compute | −5.82% [−8.47, −2.81] | −1.69% [−4.17, +0.64] | −1.367% [−2.977, +0.250] |

Separate instrumented runs counted one newly specialized call per Libbench
window, 33,932–34,878 per full Compute window and 62–74 per short Compute
window. Each specialized shift still makes the indirect call and uses a
dynamic shift count. The caller proves that the value being shifted is one.
The incremental vCPU effect remains unresolved on all three workloads.
The verifier still declines 15 proposed Compute MSR substitutions at a host
stack push and the Libbench unsigned-division substitution at a host divide.
These refusal reasons identify missing verifier coverage. Their timing
impact requires separate measurement.
The artifacts include the individual [timed windows](native-program-evaluation/placed-helper-vcpu.csv)
and the [per-caller proofs, pass counts and dynamic counts](native-program-evaluation/placed-helper-proofs.json).

## Find a call site

Use the original imported snapshot and the exact unstripped x86-64 System V QEMU executable that produced it. Listing sites reads the capture and executable and needs no LLVM build. A matching helper-site profile adds measured call counts.

```sh
scopt helper-sites --snapshot "$SNAPSHOT" --qemu "$QEMU" --summary
scopt helper-sites --snapshot "$SNAPSHOT" --qemu "$QEMU"
scopt helper-sites --snapshot "$SNAPSHOT" --qemu "$QEMU" \
    --profile "$HELPER_SITE_PROFILE" --helper helper_shl_cc --format jsonl
```

The table includes each annotated TCG helper call and each annotated backend load/store slow-path call. Each row shows its full site ID, helper name, execution count, and proven bindings or a reason. For example, `a1=0x1` means the zero-based helper argument 1 is the integer constant 1. A `?` in the calls column means no count was supplied. A measured zero is displayed as `0`.

JSONL records provide the full `id` in the form `SNAPSHOT_ID/UNIT@0xOFFSET`. The offset identifies the native call instruction in the captured TB. Use the full ID with `--site`. The `constants` object contains the proven argument index/value pairs. `reason` explains an unavailable proof, and `selector_reason` explains an unavailable exact translation-site selector.

| Inventory result | Meaning |
| --- | --- |
| `no_proven_scalar_constant` | The helper accepts a scalar integer, but the supported instructions in this basic block establish no constant value for it. |
| `no_scalar_integer_arguments`, `unsupported_helper_signature` | The signature offers no supported integer binding. |
| `missing_helper_binding`, `helper_target_mismatch`, `unverified_helper_signature`, `unverified_elf_symbol` | The capture and ELF could not establish the helper target or its signature. An unresolved helper name appears as `?` in the table. |
| `call_encoding_unverified`, `unverified_unit_control_flow` | The native call or its enclosing control flow could not be verified for constant propagation. |
| `unit_metadata_unavailable`, `unit_not_relocatable`, `unit_has_transformed_code` | The unit lacks the original code or relocation evidence required for a proof. |
| `backend_ldst_slow_path` | QEMU emitted this host call for a memory slow path. It has a separate calling convention and cannot enter the TCG helper catalog. |
| `already_specialized`, `non_qemu_helper_symbol` | The call already targets a specialized variant, or its native symbol is outside the QEMU helper registry. |

A site can have proven bindings and still lack an exact selector. Examples include PC-relative TBs (`pc_relative_tb`), repeated TB coordinates (`ambiguous_tb_context`), and a mismatch between native calls and recorded TCG call operations (`call_opmark_count_mismatch` or `call_opmark_mismatch`). Its tuple can still be considered in a bulk or helper-only build.

## Choose the catalog contents

Set `QEMU_BUILD` to the configured, up-to-date Meson build that produced the training executable and `LLVM_BIN` to the bin directory of an LLVM 20 installation with Clang, development headers and shared libraries. Use a new `--output` directory for each build. A full build attempts every distinct proven tuple. A tuple consists of a helper symbol and its constant argument bindings.

```sh
scopt helper-catalog --snapshot "$SNAPSHOT" \
    --qemu "$QEMU_BUILD/qemu-system-arm" --qemu-build "$QEMU_BUILD" \
    --llvm-bin "$LLVM_BIN" --output "$NEW_CATALOG_DIR"
```

Replace `--snapshot "$SNAPSHOT"` with `--training "$SNAPSHOT" "$HELPER_SITE_PROFILE"` to rank tuples by measured calls. Repeat `--snapshot` or `--training` for multiple captures made by the same executable. Use `--limit N` to try up to N tuples after filtering and ranking. Without a profile, ties follow helper name and bindings in deterministic order.

Add one of the following selectors to the catalog command. Each `--helper` or `--site` may be repeated.

| Selection | Calls SCOPT may specialize |
| --- | --- |
| Default, or `--helper helper_shl_cc` | Any proven captured call to an admitted helper whose argument values match a generated variant. A helper filter limits which helpers enter the catalog. |
| `--site "$SITE_ID"` | Only the selected translation site, with the expected helper and constant arguments. Copy `SITE_ID` from the listing. |
| `--interactive` | Only the exact sites chosen in the interactive browser. An optional `--helper` filter narrows the initial inventory. |

At the interactive prompt, `list` resets the display and `list shl` filters names containing `shl`. `next` shows the next page. Use `show N` to inspect a numbered row, `add N` and `remove N` to edit the selection, and `all` to add all eligible sites in the current filter across its pages. `build` generates the selection. `quit` exits before compilation.

Exact selection applies to the firmware and translation configuration used to build the catalog. SCOPT checks the TB’s PC, CS base, flags, compile flags, TCG call ordinal, helper identity and reaching constants. Shared pool slots require agreement at every reader.

## Reuse builds and inspect the results

The command compiles helper definitions to LLVM bitcode with the QEMU build's generated headers, configuration and host ABI flags. To reuse a previously linked module across selections, supply `--bitcode "$QEMU_BITCODE" --bitcode-provenance "$BUILD_RECEIPT" --qemu-source "$QEMU_SOURCE"` in place of `--qemu-build`. The receipt must bind the training executable and bitcode to their SHA-256 digests.

Variant generation happens on demand during catalog preparation. A new tuple triggers LLVM specialization and native O3 code generation. The tool builds its LLVM bridge using `llvm-config` and `CXX` (default `c++`) on the first miss that needs the built-in specializer. A cached tuple reuses a digest-verified native object or its recorded rejection. `--cache-dir "$HELPER_CACHE"` shares that cache across builds. The default is `$XDG_CACHE_HOME/scopt/helper-spec`, falling back to `~/.cache/scopt/helper-spec`. The bitcode, LLVM toolchain, specialization implementation and optimization level determine which objects can be reused. For the same training inputs, scopt discovers the same helper translation units whether you select one call or the whole catalog.

| Output | What to inspect |
| --- | --- |
| `all-sites.jsonl` | Every captured helper-call annotation, including unknowns and their reasons. |
| `site-facts.jsonl` | Proven bindings with definition offsets and the captured code hash. |
| `selected-site-facts.jsonl` | Proofs admitted by the helper, site or interactive filters, before the tuple limit and LLVM checks. |
| `variants/variants.json` | Objects and SHA-256 digests, per-tuple rejection reasons, and proposed call targets. Exact-site builds include `selected_sites` for the offline compiler. |
| `preparation.json` | Input identities, build settings, final catalog digest, and `specializer_cache` key, hit count and miss count for this build. |
| `helper-catalog.o` | Passive catalog and native bodies for the runtime executable. |

SCOPT checks that the intermediate linker preserved the catalog's ELF retention flag. If the linker dropped it, SCOPT rebuilds the bundle with GNU BFD so the final emulator link can discard unused code and keep the selected helpers.

Existing checkout-based build scripts can invoke `tools/scopt/scripts/prepare_helper_catalog.py` with the same arguments.

## Link, capture and replay

```sh
python3 -m scopt.helper_spec.link_catalog --manifest "$NEW_CATALOG_DIR/variants/variants.json" \
    --output "$NEW_CATALOG_DIR/helper-catalog.o" --link-build "$QEMU_BUILD"
```

Use `$QEMU_BUILD/scopt/qemu-system-arm` for capture, profiling and replay. SCOPT links its passive objects after the emulator object files and before the libraries they use. It carries the helper bodies and a passive ELF catalog. A raw cache contains ordinary helper calls. Run `scopt optimize -O4 --helper-spec` and `--no-helper-spec` on the same snapshot and profile. SCOPT rewrites eligible pool slots when packaging the cache. The compilation receipt counts selected native sites under `specialize_helper_calls`. A new executable requires its own capture because the cache binds the executable digest.

When a catalog selects M-profile status-register helpers, SCOPT can also bind a proved APSR read or NZCVQ-only write to a native entry. Reads include GE on CPUs with Thumb DSP support. Writes preserve GE. A catalog restricted to exact sites continues to use only its listed variants.

## Specialize ARM SoftFloat callees

`scopt helper-softfloat` deepens frequently executed constant-argument VFP forms in an existing O4 catalog. It supports single-precision signaling and quiet compares, addition, subtraction, multiplication and division. The command sums the candidate profile by helper and argument tuple, builds the highest-weight forms on demand and copies every other catalog object with its original SHA-256. Existing exact-site and model selections carry into the new manifest. At compile time, `--helper-spec` uses the resulting catalog.

Historical arithmetic studies applied `patches/qemu-softfloat-forwarders.patch` in the corresponding QEMU tree and configured QEMU with `--extra-cflags=-DCONFIG_SCOPT_SOFTFLOAT_FORWARDERS`. These three C entry points call the original private SoftFloat routines using their native calling conventions. Scopt checks each forwarding body, argument order and call target in the matching LLVM sidecar. The comparison path can use the original QEMU tree. It copies a private comparison only after validating its native-call boundary, address uses and constant references.

```sh
scopt helper-softfloat --manifest "$BASE/variants/variants.json" \
  --candidates "$PROFILE/candidates.jsonl" --limit 6 \
  --qemu "$QEMU_BUILD/qemu-system-arm" --qemu-build "$QEMU_BUILD" \
  --qemu-source "$QEMU_SOURCE" --llvm-bin "$LLVM_BIN" --output "$NEW_CATALOG"
```

`--helper` may be repeated to restrict selection. The input profile can also be collector site-fact JSONL containing `helper`, `constants` and `site_calls`. The build path discovers the matched ARM and SoftFloat translation units through the existing compiler database and direct LLVM call graph. An already reproduced module may be supplied with `--bitcode` and `--bitcode-provenance` using the same QEMU and LLVM-module digests as `helper-catalog`.

Link `$NEW_CATALOG/helper-catalog.o` using the offline link command above, then capture a new cache for that executable. The preparation receipt `softfloat.json` records each attempted tuple's measured calls and whether it selected a new object or retained the original with a reason. To reproduce the differential guest, run `python tools/scopt/tests/qemu/softfloat_callees.py --control OLD_QEMU --candidate NEW_QEMU` from FastDyn with scopt installed and Arm binutils on the path. [Controlled Cortex-M4 measurements and ArduCopter exposure](../../trebuchet/results/2026-12-03-arducopter-softfloat-callees.md)

## Select native ARM floating-point arithmetic

Two historical experiments used separate patched producers. The current SCOPT pipeline uses generic capture.

- `patches/qemu-vfp-square.patch` with `--extra-cflags=-DCONFIG_SCOPT_VFP_SQUARE` recognizes scalar `VMUL.F32` when the decoder identifies the same source S register twice. The ordinary VFP translator performs its CPU, instruction-access and exception checks. At translation time it selects a same-ABI helper that exposes the identical inputs to the compiler. The original helper handles distinct source registers and short vectors.
- `patches/qemu-fma-result-bits.patch` with `--extra-cflags=-DCONFIG_SCOPT_FMA_RESULT_BITS` checks the IEEE binary32 magnitude of a nonzero-product host FMA result. Normal finite magnitudes above the minimum normal return directly. Infinity still raises the overflow flag, and zero, subnormals and the exact minimum normal still reach the original software fallback. This composes with the optional ARM unflagged-FMA entry.

After relinking, recapture with the new QEMU. The patch names use repository paths relative to `tools/scopt`. The differential guest accepts either `--operation square` or `--operation fma`.

```sh
python tools/scopt/tests/qemu/vfp_arithmetic.py --operation square \
  --control "$REFERENCE_QEMU" --candidate "$SQUARE_QEMU"
```

[Numerical validation, component timings and ArduCopter exposure](../../trebuchet/results/2026-12-03-arducopter-generic-fp.md)

## Specialize model features in the NZCV helper

Use `scopt helper-catalog --helper-model cortex-m4` with the normal catalog build options to fold the realized Cortex-M4 model's static feature bits while rebuilding ARM translation flags. The helper filter, exact-site selection, and on-demand generic variant generation still apply. The extra build only runs if the selected catalog includes the `helper_cpsr_write` variant whose mask argument is `0xf0000000`. The `helper_model` entry in `preparation.json` records whether the transformation ran and the native and IR inputs used.

The transformer extracts the configured rebuild, FP exception and MMU-index code. LLVM verifies the feature load in the internal `arm_feature` accessor has the same address, type and width as the field in the training executable's debug information. LLVM O3 then optimizes the private rebuild using the mask `0x150102c2e8`. The selected wrapper's original tail jump invokes this clone. Both cached translation flag words are still recomputed on every call, including in exception handlers and when the incoming words are stale.

Add `--helper-model-callees all` to give LLVM the configured implementations of four routines on the NZCV path. The `runtime` setting imports the debug-step test, M-profile MMU index and negative-priority NVIC calculation. The `secure-reg` setting imports the secure-register selector from the hflags translation unit. The ordinary model build uses public native calls for these routines. The extended build verifies that accesses to the folded feature field receive the admitted CPU through the selected call graph. The MMU and NVIC implementations retain their live memory reads, including reads through the interrupt controller's owning CPU pointer. Selection happens offline. The generated helper checks the live feature mask on entry. [Controlled Cortex-M4 measurements](../../trebuchet/results/2026-12-03-nzcv-model-callees.md)

Use `scopt helper-catalog --helper-model cortex-m3 --helper helper_rebuild_hflags_m32_newel` with the normal catalog build options to compile the full M-profile translation-flag rebuild. Additional `--helper` options include ordinary scalar specializations in the same catalog. This QEMU helper takes only the CPU environment. The selected call must have the verified `void(CPUARMState *)` signature. LLVM folds the Cortex-M3 feature mask into the configured HFLAGS, MMU and debug routines and retains live architectural and interrupt-controller reads. SCOPT generates a feature guard in the native helper entry. A different feature word tail-calls the original helper.

In the historical runtime-selection experiment, adding this rebuild to the full 99-entry scalar catalog at fixed O4 settings increased guest throughput **3.86% on Kernbench** and **1.14% on Packet**. Kernbench's frequent critical-section entries and exits account for most of its rebuild calls. [Measurements and call-site controls](../../trebuchet/results/2026-12-13-packet-helper-throughput.md)

The catalog linker requires the current native feature-guard contract for model-specific objects. Regenerate older model catalogs before using them.

A configured build generates the selected frontend modules from its compile database. To reuse an independently reproduced build with `--bitcode`, extend the usual trusted `--bitcode-provenance` receipt with an `arm_model_modules` object. The model requires `hflags` for `target/arm/tcg/hflags.c` and `helper` for `target/arm/helper.c`. The `runtime` and `all` groups also require `debug` for `target/arm/debug_helper.c`, `v7m` for `target/arm/tcg/m_helper.c` and `nvic` for `hw/intc/armv7m_nvic.c`. Each entry gives `frontend` and `native_object` paths relative to the receipt, and the corresponding `frontend_sha256`, `native_object_sha256` and `source_sha256`. Generate the frontend bitcode with the same configured target, host ABI and hardening flags and Clang's `-Xclang -disable-llvm-passes`. Keep the native objects used in the attested capture QEMU link. The compiler checks all digests against the files, the executable and the selected source paths under `--qemu-source`.

## Specializing a predicate inside an open helper

The `study-arguments` pipeline can propagate proven caller arguments through
a straight-line native prologue to a direct call to an integer predicate.
SCOPT folds signed and unsigned range checks and SETcc instructions, follows
the surviving register-only path, and removes overwritten results. If that
result decides the caller's next branch, SCOPT can jump back to the chosen
instruction in the original helper. The remaining helper can call other
functions, access memory, or exit the CPU loop. An actual root CALL supplies
the continuation. The splice reproduces the removed child CALL's stack write,
preserves the flags from the caller's comparison and authenticates the child
against its original ELF bytes. Older receipts replay their original lowering.

On the Compute release capture, two previously rejected sites now eliminate
one nested call and three branches apiece. Across six independently checked
argument values, the captured 40-byte predicate specializes to 10–11 bytes.
Libbench emitted identical cache bodies, records and semantic extension.

The Compute comparison used the same study pipeline, profile and snapshots
with and without range folding. Each of three held-out inputs ran in both
orders on two pinned cores. Each window length had 24 measured pairs and
every replay checked its guest output. Separate breakpoint runs counted the
two emitted sites between benchmark start and end.

| Compute window | Calls on the three held-out inputs | Change in vCPU time (95% paired interval) |
| --- | --- | --- |
| Full | 76,693 / 77,707 / 78,962 | +0.07% (−0.57% to +0.71%) |
| Short | 137 / 145 / 170 | +2.00% (−0.80% to +4.88%) |

For a 1% reduction in full Compute time, the two sites together would need
to save an average of 106–109 ns per invocation, calculated from each
input's baseline median. The measurements leave the sign of the actual
performance change unresolved. Ordinary O4 retains its existing policy.
[Paired vCPU samples](native-program-evaluation/helper-predicate-vcpu.csv)

In a separate full-Compute run, randomized vCPU-time sampling placed 985 of
1,297 samples in generated TB code. Every one mapped to a published cache
body. Four public TBs accounted for 423 samples. Of the generated-code
samples, 119 landed on the load of the host addend from a software TLB
entry. An instruction-pointer sample identifies where execution was observed.
It does not establish the latency of that instruction.

## Inspect individual stages

The implementation lives in `scopt.helper_spec`. Its collector proves scalar integer arguments from the emitted host instructions at annotated helper calls, checks the call binding and signature against the capture, and limits propagation to supported instructions within a basic block. Each proof records the TB identifier, call offset, instruction offsets and code hash.

```sh
python3 -m scopt.helper_spec.collect --snapshot "$SNAPSHOT" --profile "$HELPER_SITE_PROFILE" \
    --qemu "$QEMU" --out "$WORK/facts"

python3 -m scopt.helper_spec.generate --bitcode "$QEMU_BITCODE" --site-facts "$WORK/facts/site-facts.jsonl" \
    --llvm-bin "$LLVM_BIN" --opt-level 3 --output "$WORK/variants"
```

Use linked `QEMU_BITCODE` from the exact build that produced the snapshot. The generator groups the proofs, runs LLVM verification and O3 native code generation, and records the ELF object hash and exported symbol. In `--site-facts` mode the manifest also maps eligible TB call offsets to symbols for auditing. Use `--opt-level 2` for an O2 comparison. The manifest records the level.

To inspect a single variant, give the specializer the helper symbol and one or more zero-based `INDEX=VALUE` arguments. It prints the exported symbol and writes bitcode ready for `opt` or `llvm-dis`. Exit status 1 identifies an unsupported candidate. Status 2 indicates a command, input, or toolchain failure.

```sh
python3 -m scopt.helper_spec.specialize --llvm-bin "$LLVM_BIN" "$QEMU_BITCODE" "$WORK/shl-one.bc" helper_shl_cc 1=1
"$LLVM_BIN/llvm-dis" "$WORK/shl-one.bc" -o -
```

The specializer checks each binding against the original LLVM integer width, names a variant with the same calling convention and signature, and selects one layer of eligible direct calls with literal integer arguments for inlining. Its LLVM bridge clones and edits the IR, checks which call frames are safe to inline, and verifies that surviving references can be linked into QEMU. Address-insignificant private literal data can travel with the clone. Other surviving private dependencies cause the candidate to be skipped.

To link a manifest from the standalone generator, run the SCOPT catalog linker with the same QEMU source tree.

```sh
python3 -m scopt.helper_spec.link_catalog --manifest "$WORK/variants/variants.json" \
    --qemu-source "$QEMU_SOURCE" --output "$WORK/helper-catalog.o"
```

Trebuchet can also build the runtime directly from this manifest. From the FastDyn checkout root, run `tools/trebuchet/runner/build-runtime.sh --helper-catalog "$WORK/variants/variants.json"`.
