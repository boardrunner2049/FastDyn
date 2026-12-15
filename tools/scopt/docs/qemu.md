# QEMU for scopt

scopt works on the persistent TCG cache ("supercache", `.sc`) of FastDyn's QEMU fork.
It needs three things from QEMU that the stock FastDyn fork does not have: a capture of
the relocation metadata of every cached translation block (`.scm`), an exact software
profile of a warm run (`.qprof`), and the canonical `.sc` v7 loader used by every newly
published artifact. They live on the `treb-wip` branch of `https://github.com/boardrunner2049/qemu.git`,
which is what this repository's `third_party/common/qemu` submodule is pinned to.

Build steps are in `docs/getting-started.md` §3. This page explains the branch, what
each part is for, and how scopt's data is tied to one QEMU executable.

## The branch

Base: `12f5e68807` "tcg: add persistent supercache support" (branch `fastdyn`), the
FastDyn QEMU with the supercache backend (`tcg/supercache.c`, `.sc` v5). On top of it:

The version names in the next table describe historical commits. They are accepted
ancestry, not alternative current publication formats; current capture and publication
use canonical v7.

| commit | title | what it adds | used by |
|---|---|---|---|
| `00c19f7ee0` | fastdyn: plugin icount compat patch | FastDyn's `patches/qemu-fastdyn-plugin-icount.patch` as a commit: virtual-time plugin API (`qemu_plugin_set_budget_exact_stop`, virtual-time budget timers), QOM/QMP additions | FastDyn itself (all runs) |
| `2dfce24b2a` | tcg/supercache: base hooks for scc capture and scp profile | small accessors (`tcg_supercache_buffer`, `tcg_supercache_loaded_max_end`, `tcg_target_tb_ret_addr`) and empty capture/profile modules wired into the build, so the next two commits touch disjoint files | the two commits below |
| `409e90ca08` | tcg/sc-capture: Tier 0 preparation capture | `QEMU_SC_CAPTURE=/abs/path.scm`: for every TB committed to the `.sc`, record its relocation sites (helper calls, branches, label jumps, exits, pool entries, slow paths), guest exits, code/guest hashes, host maps and RAM blocks, in the chunked `.scm` v1 format; observe only | `scopt prepare`, `scopt import` |
| `a0681a6ac3` | accel/tcg: supercache exact software profile | `QEMU_SC_PROFILE=/abs/run.qprof` (+ `QEMU_SC_PROFILE_PHASES=name@0xVADDR,...`): run a warm cache with chaining disabled at run time only, count every TB entry and the edge into it, write `.qprof` v1 at exit | `scopt profile run` |
| `934890ed51` | tcg/supercache: .sc v6 loader | load and arm the `.sc` v6 extension table (variants, guarded slots, SPEC links); disarm on TLB flush, breakpoints, single-step and plugin changes; `QEMU_SC_V6_STATS=/abs/file` counters. v5 files take the unchanged path; this binary still writes v5 | B3 artifacts, the v6 dynamic oracles |
| `ff8ec2f` through `2de4376` | firmware-region v7 loader | validate, load, invalidate and index safe/trusted private firmware regions | `firmware-inline` artifacts |
| `bd331f8` | tcg: make v7 the canonical supercache format | write and load public-only and semantic-extension artifacts under the single top-level v7 format | every newly captured or published cache |
| `af4905c`, `86f583a` | sealed whole-firmware replay | exhaustive immutable-ROM coverage, fail-closed replay, optional interrupt-poll bypass, and cached hot-loop configuration | trusted sealed caches |

The `treb-wip` runtime also supports `QEMU_SC_SEALED=1` for a verified
whole-firmware cache.  Production uses `QEMU_SCOPT_SEALED_RANGES` and
`QEMU_SCOPT_SEALED_TRACE`. Replay indexes the guest PC directly and uses a
bounded radix lookup when the PC has multiple execution contexts. A missing
key stops execution.  This opt-in contract removes guest
hash validation and in-QEMU fault recovery.  It retains per-TB interrupt polls
by default; `QEMU_SC_SEALED_SKIP_IRQ=1` is a separate unsafe opt-out.  Full
commands and limitations are in [`sealed-firmware.md`](sealed-firmware.md).

### Sealed replay with instruction counting

`QEMU_SC_SEALED=icount` is a QEMU execution mode. The supported workload is Cortex-M Thumb firmware mapped in fixed immutable ROM on the Linux x86-64 system-emulation runner. Each new runtime, plugin set, or changed ROM mapping requires fresh preparation. The destination runs its complete TB entry, including the instruction debit and IRQ check. The host-PC search table restores guest state and the instruction budget at a faulting instruction. An MMIO rewind then requests the cached instruction with its exact `CF_NOIRQ` and instrumentation flags. Asynchronous interrupts retain the normal entry poll and the configured timer cadence. These recovery paths require a cached next dispatch key. A plain instruction deadline can use the cached canonical singleton at the same PC, physical mapping and ARM context. The full entry debits one instruction and QEMU checks the remaining budget normally. A singleton chosen for this one-shot deadline retains a host-PC recovery interval. Ordinary dispatch still selects the preferred longer TB or eligible WHOPR region for the same address. An uncovered PC/context or special compilation mode stops execution. The loader rejects poll bypass, flat restore and trusted-region entry shapes in this mode. [Deadline handling](https://github.com/boardrunner2049/qemu/commit/5f3b9a2237ceb88fc7fcca8083d7ae98be96107b) · [Release regression test](https://github.com/boardrunner2049/qemu/blob/86be4f24f3bdbc8011655145a97a6e290bcda228/tests/tcg/arm/test-sealed-icount-deadline.py)

Capture using `prepare_sealed_firmware.py --icount` with the usual `--config`, `--qemu`, `--out` and `--input` arguments. `--canonical-context FLAGS:CS_BASE` selects a live ARM translation context for the exhaustive sweep. For example, `--canonical-context 10:800400` uses the dominant ordinary context observed on the rehosted Cortex-M4 ArduCopter. With direct QEMU capture these arguments correspond to `QEMU_SCOPT_SEALED_RANGES`, `QEMU_SCOPT_SEALED_TRACE` and optional `QEMU_SCOPT_SEALED_CONTEXT`. `--icount` also sets `QEMU_SCOPT_SEALED_THUMB_IT=1` and `QEMU_SCOPT_SEALED_CONTEXT_PAGES=1`. The cold producer fills each executable page it visits in an additional ARM mode or MMIO-rewind mode. `coverage.trace.pages` records the bounded PC ranges and keys, and the verifier checks their exact singleton records. This captures a singleton at each instruction inside a Thumb IT block with its exact conditional state, so an IRQ deadline can split the block. The certificate independently checks `verified_it_entries` against the linked ELF. The capture and replay must use the same firmware, QEMU, plugin and machine configuration.

`sealed-firmware.json` identifies the executable ranges and canonical context for which every Thumb halfword has a one-instruction TB. `other_cached_contexts` lists keys seen in training and the number of cached records for each. A complete canonical sweep alone does not cover every combination of interrupt state, FP state, IT state and instruction deadline. Qualify the application with its representative input under `QEMU_SC_SEALED=icount` and retain the runtime receipt with `sealed_runtime` equal to `icount`.


Trebuchet pins QEMU at `86be4f24f3` for instruction-counted sealed replay and optional direct-call TB-chaining. `86f583abc6` and its ancestors bring the
earlier restore and FastDyn runtime integration, firmware-region loading, and canonical
v7 publication. On top of them come the safe-region entry index and skipped per-block
integrity checks for trusted cache inputs (through `a79d340ace`); dispatcher-return
counters, chainable trusted residual exits, sc6 activation on sealed lookups and B3
composed with trusted firmware regions (through `a1bdec6743`); and member skip flags
and trusted-to-trusted region chains (through `aacca05f69`, v7 stats counters
revision 4). The pinned source is ready to build.

The capture and profile modes run only in preparation runs, are mutually exclusive, and
refuse a flat supercache. Nothing on the normal vCPU path changes when their variables
are unset (every hook is behind an `unlikely` flag). scopt sets and clears these
variables itself and scrubs every `QEMU_SC_*` variable from the environment of other
runs.

The maintainer's binaries, for reference (their data ships with scopt):

| name | tree | sha256 | role |
|---|---|---|---|
| WP-QINT | base + first four commits | `8864c72671971cf4…5f41` | B1/B2 evaluation |
| gate | the original v6 loader (`934890ed51`; same tree as the maintainer's tag `qint-v6-gate-1`) | `56d8bfb32c91c970…0d90` | B3, B4, B5 evaluation |

Your own build has a different sha256 even from the same sources; see "Binding" below.

## Build options

The default configuration builds ordinary QEMU. FastDyn setup uses this configuration in `third_party/common/qemu/build`. Cache capture, profiling and replay require a second executable. Build it from the repository root with `tools/trebuchet/runner/build-runtime.sh`, or configure it directly.

```sh
cd third_party/common/qemu
mkdir -p build-sc && cd build-sc
../configure --target-list=arm-softmmu --enable-plugins --enable-supercache --disable-docs
ninja qemu-system-arm
```

The setup script builds the pinned source tree as supplied. FastDyn keeps its board and plugin interfaces in QEMU. SCOPT handles helper specialization, TB-to-TB optimization and WHOPR offline. FirmBOLT owns firmware inlining.

- **Debug information is required.** `scopt envlayout produce` reads the layout of
  `CPUArchState` and `CPUState` from DWARF with `gdb -nx -batch 'ptype/o …'`, and the
  gdb-based diagnostics need symbols. QEMU's default configuration builds with `-g`
  (the maintainer's builds report `debug=true`, `optimization=2` in
  `build/meson-info/intro-buildoptions.json`). Do not strip the binary and do not
  configure with `--disable-debug-info`.
- `--enable-debug-tcg` is optional: it adds the profile mode's lookup assertion.
- Build only `qemu-system-arm`. A full `ninja` fails to link `qemu-storage-daemon`,
  because the icount commit references `budget_*` symbols that tool does not have.
- Run gdb from outside the QEMU tree, with `-nx`: the tree has a `.gdbinit`.

## Binding: everything is tied to one executable

The supercache runtime signature covers the QEMU executable, so a `.sc` written by one
binary is discarded by another. scopt goes further and binds its own per-executable
data to the sha256 of `qemu-system-arm`:

- **RuntimeIdentity** (`scopt bundle runtime-identity`) records `qemu_sha256`, the plugin
  and the `.sc` header fields. `import`, `profile`, `deploy` and `validate` compare it
  with the files in use and refuse a mismatch.
- **EnvLayout** (`scopt/formats/envlayouts/<sha hex>.json`, plus the directories in
  `SCOPT_ENVLAYOUT_PATH`): env-relative offset of every field reachable from the TCG
  env pointer. B3 guards, the observation contract and HostOps typing read field names
  only through it. Without a layout for the executable, B3/B4 refuse with
  `guard_layout_unbound`.
- **Helper effect table** (`scopt/formats/helper_effects/<sha hex>.json`, plus the
  directories in `SCOPT_HELPER_EFFECTS_PATH`): for each TCG helper, what it may read and
  write in env, whether it touches host memory, whether it may fault. TCG's call flags
  (`TCG_CALL_NO_RWG`, ...) only speak about TCG globals, so they are not enough. A
  helper without a row, or every helper when no table is bound, is "fail closed": it
  may read and write all of env and host memory and fault. Artifacts stay correct, but
  B3/B4 then cannot move or drop state across helper calls.
- **v7 feature capability**: all new artifacts are top-level v7. Public-only artifacts
  require the canonical loader. Semantic-extension admission still uses the compatibility
  names `SCOPT_V6_EXES` / `--v6-exe`; composite firmware regions use
  `SCOPT_V7_COMPOSITE_EXES` / `--v7-exe`, trusted regions use
  `SCOPT_V7_TRUSTED_EXES` / `--v7-trusted-exe`, and member skip flags in composed
  artifacts use `SCOPT_V7_MEMBER_SKIP_EXES` / `--v7-member-skip-exe` (only a QEMU
  with counters revision 4; never `a1bdec6`). These are feature capability sets, not
  competing output versions. `scopt/data/qemu_capabilities.json` records known binaries
  by sha256: a digest it marks incapable is removed from the matching set whatever lists
  it, and `scopt optimize -O4` admits each capability a row marks true (all three for
  `aacca05`) without a flag.

Any rebuild (even of the same sources) changes the sha256 and the runtime signature.
After a rebuild: prepare again (old snapshots and artifacts do not carry over), produce
the EnvLayout, rebind the helper effect table, and update the applicable capability sets
(including `SCOPT_V7_MEMBER_SKIP_EXES` when the build honours member skip flags).

### Regenerate the EnvLayout

```sh
Q=third_party/common/qemu/build-sc/qemu-system-arm
QSHA=$(sha256sum $Q | cut -d' ' -f1)
scopt envlayout produce --exe $Q --out "$SCOPT_ENVLAYOUT_PATH/$QSHA.json"
scopt envlayout show --exe-sha256 sha256:$QSHA
```

The producer runs gdb from a fresh temporary directory, expands nested structs and
arrays, and checks `offsetof(ArchCPU, env) == sizeof(CPUState)`. The file name must be
the executable's sha256 in hex. The layout's `envlayout_id` is a content hash of the
whole document, and the document records `exe_sha256`, so every build gets its own id,
even from the same sources. What the same sources and compiler do reproduce is the
field list: a fresh build of the `scopt` branch gave the same 2904 fields and offsets as
the gate binary's layout, under a different `envlayout_id`.

### Adopt the helper effect table for a new build

The rows of a table were checked by hand against the helper sources listed in its
`qemu_source` (`files`, with a sha256 of each in `file_sha256`; `commit` names the tree
they were read in). For the shipped gate table that commit is `4671d5ceda`, the
maintainer's commit before the branch was rewritten for publication; it is not on
GitHub, and `934890ed51` has the same tree. If those files are unchanged in your tree, the rows still hold for
your build and you can copy the table:

```sh
scopt helper-effects rebind \
  --from-exe-sha 56d8bfb32c91c970fe0a16237b962c02791ce0a7fcc52bf6246343fbef430d90 \
  --exe $Q [--qemu-src third_party/common/qemu] [--out FILE]
```

- `--qemu-src` defaults to the tree that holds `build/qemu-system-arm`.
- The command hashes each listed file under `--qemu-src` and compares it with
  `file_sha256` (for an older table without hashes it reads the files of
  `qemu_source.commit` with git, which needs that commit in `--qemu-src`). On any
  difference it writes nothing, lists the differing or missing files, and exits 1.
- On a match it writes the same rows bound to the new sha256, with `file_sha256` and
  `rebound_from` recorded and `table_id` recomputed, to `--out` or to
  `<first SCOPT_HELPER_EFFECTS_PATH directory>/<sha hex>.json`. It refuses to overwrite
  a different existing file without `--force`.
- `scopt helper-effects show --exe $Q` prints the table now bound to an executable.

When the sources differ, write a new table: start from a copy, re-read every listed
file (and the source of any helper your snapshots call that has no row; the `.scm`
capture lists every helper with its TCG flags: `scopt meta dump --jsonl --type HELPER
capture.scm`), fix the rows, update `files`/`file_sha256`/`commit`, set `exe_sha256`, and
recompute `table_id` (`HelperEffectTable.build(...).to_json()` in
`scopt/analysis/helper_effects.py`). The format and the rules each row must satisfy are
documented at the top of that module. The design behind the table is
`docs/design/helper-inlining-design.md` (finding F13).

## Running QEMU directly

Everything above runs through scopt, which launches FastDyn under `setarch x86_64 -R`
with a scrubbed environment and a fresh run directory. When you run QEMU or FastDyn
yourself with a supercache, disable ASLR the same way, keep `supercache_flat = false`,
and use icount `shift = 0` for repeatable runs.

### Trusted development replay

Set `QEMU_SC_TRUSTED=1` on a compiled QEMU launch when the caller vouches for
the unchanged cache and matching immutable guest image. This skips public
record checksums, variant/guard hashes, private-code digests, and comparison
of guest bytes at block admission. Normal warm loading still permits
translation and appending on a cache miss. Add `QEMU_SC_SEALED=1` for exact
sealed operation. The region-specific interrupt/recovery contract is encoded
in the compiled artifact and is separate from this input trust setting.

The loader retains its one-time header and runtime-layout compatibility checks,
record commitment and bounds checks, region placement and branch target checks,
and live invalidation checks. `scopt load --trusted` likewise skips the public
record checksum calculation during offline inspection. Trusted PGO training
propagates the trust setting to its diagnostic QEMU processes. Table lookups use ordinary indexing hashes.
Recording fresh translations still writes the standard record format. With
`QEMU_SC_V7_STATS=/absolute/path.json`, verify `user_trusted_input` and compare
`public_record_checksum_checks`, `guest_hash_checks`, and
`artifact_hash_validations` in a separate diagnostic replay.

### Sealed B3

A sealed cache may carry a B3 semantic extension (configuration 6 + B3,
`docs/b3-passes.md`). Sealed lookups activate it exactly as ordinary lookups
do. Each live R or G arms its SPEC links and builds variants. Variants go into
the host-PC tree only, never the exact-PC index, so a sealed miss stays fatal
and nothing is translated. `tcg_supercache_mapping_changed` unlinks every
guarded and variant slot on each TLB/MPU change. Before this, the sealed
lookup returned before `sc6_on_activate`. SPEC links then never armed, and
GENERAL slots chained by the ordinary loop survived TLB flushes. Caches
without an extension behave exactly as before.

A cache with both a B3 extension and trusted firmware regions (composed v7,
`SC7_FEAT_SC6_EXTENSION | SC7_FEAT_SC6_FIRMWARE_REGIONS`, bits 31 and 30) loads
the sc6 extension first, with its arrays limited to `0xFF00`, then the v7
directory from `0xFF00`. The directory's arena disjointness proof also covers
every sc6 variant. A composed directory that is not trusted dies with "sc6
composition requires a trusted directory". Bit 30 without bit 31 dies as an
unknown feature. The v7 stats report `"sc6_composed"`.

Region members copy the pre-B3 bytes of their source, but a member descriptor
is armed from the source's output record, to which B3 growth may have added
guard slots. The member entry's `flags` therefore carry skip bits
(`SC7_MEMBER_SKIP_SLOT(n) = 1 << n` for n = 0, 1; bits 2-31 are invalid): the
loader neither verifies nor arms a flagged slot (an unarmed slot already drops
`last_tb`), and counts it in `trusted_residual_slots_skipped` (counters
revision 4). In a composed trusted directory the flags of a member of a
`SC7_REGION_MEMBER_DESCRIPTORS` region must equal the OR of `1 << slot_n` over
the sc6 slots whose `src_tb_offset` is that member's source; every other member
must have flags 0. A mismatch dies with "member N skip flags ... != B3 slot
mask ...". scopt emits flags only for an allowlisted target exe
(`--v7-member-skip-exe`) and then requires
`qemu-sc-v7-trusted-firmware-regions+sc6+member-skip`. QEMU before counters
revision 4 rejects any member flag ("invalid source, region, or flags").

`QEMU_SC_V7_EXPERIMENT=no-sealed-sc6` restores the old sealed behaviour on the
same bytes, for A/B attribution only, since it reopens the TLB hole. With
`QEMU_SC_V6_STATS`, check `"sealed": true`, `"sealed_activation"` (false in
the token arm), `activations`, `links_armed`, `tlb_hook_calls`,
`slots_unlinked` and `invariant_violations == 0`. The v7 stats experiment
object reports `no_sealed_sc6`.

### v7 dispatcher-return counters

The `QEMU_SC_V7_STATS` file keeps the schema `qemu-sc-v7-stats@1`. Files with
`"counters_revision": 2` also report how often execution came back to the
dispatcher:

- `loop_returns_nonnull`: returns to `cpu_exec_loop` that left a chainable
  `last_tb`. This is counted even when no v7 directory is loaded, so configurations
  with and without regions can be compared.
- `trusted_residual_exits`: the subset of those returns that left a trusted
  region descriptor. It is split by goto_tb slot (`trusted_residual_exits_slot`)
  and by region (`trusted_residual_exit_regions`, with `region`, `region_id8`,
  entry `pc`, `exits` and `benchmark_exits`, listing only regions with exits).
  Exits through `exit_tb(0)` and longjmps have no `last_tb`, so this is a lower
  bound on region-caused dispatcher round trips.
- `trusted_tb_chain_probes`: trusted-membership lookups made by the generic
  chaining path.
- `chain_installs_trusted_source`: installed goto_tb patches whose source is a
  trusted region descriptor.
- `benchmark_*`: the same counters, restricted to the restore benchmark window.

`"counters_revision": 3` (QEMU with chainable trusted residual exits) adds:

- `trusted_residual_exits_chainable` / `trusted_residual_exits_unchainable`: the
  split of `trusted_residual_exits` by whether the exit left through an armed
  residual goto_tb slot of a per-member descriptor. Once a slot is chained it no
  longer returns to the dispatcher, so in the chaining arm these count first uses
  and re-chains rather than traffic.
- `trusted_residual_slots_armed`: slots armed when trusted regions were (re)built;
  0 for legacy shared-descriptor caches, `no-trusted-exit-chain` and
  `QEMU_SC_SEALED_SKIP_IRQ`.
- `chain_allowed_trusted_source`, `chain_skipped_trusted_to_trusted`: chains from a
  trusted source to an ordinary TB, and refusals because the destination is a
  trusted region entry. Every chain attempt now probes both ends, so
  `trusted_tb_chain_probes == 2 * (chain_attempts - chain_skipped_global)`.

The experiment object gains `no_trusted_exit_chain`
(`QEMU_SC_V7_EXPERIMENT=no-trusted-exit-chain`).

`"counters_revision": 4` (one QEMU change: trusted-to-trusted chains and composed
member skip flags) adds two key groups, all 0 when no trusted directory is loaded:

- `chain_allowed_trusted_to_trusted`, `chain_installs_trusted_to_trusted`: chain
  decisions and installed patches from a trusted source to a trusted region entry.
  QEMU patches such a slot to the entry member's first byte (`tc.ptr - 15`), so the
  destination's IRQ/exit-request poll and `can_do_io` store run on every chained
  transfer. `chain_installs_trusted_self` is the subset that re-enters the source's own
  region.
- `chain_skipped_trusted_to_trusted` keeps its name but now counts only refused
  trusted-to-trusted attempts. Without the token below, each refusal has one counted
  reason: `chain_skipped_trusted_unsealed` (a non-sealed load without
  `incoming-chain`, the same rule as ordinary-to-trusted chains) or
  `chain_skipped_trusted_poll_unverified` (the destination's entry prefix did not
  verify at load).
- `trusted_poll_entries_verified` / `trusted_poll_entries_unverified`: one per loaded
  trusted region. A region verifies when its entry poll's `jl` reaches the member's own
  exit stub, which returns the entry descriptor with `TB_EXIT_REQUESTED` to `tb_ret`,
  and its `can_do_io` store writes 1. Only verified regions are trusted-to-trusted
  destinations; an unverified region still loads.
- `trusted_poll_entry_exits`: `TB_EXIT_REQUESTED` returns that name a trusted
  descriptor. Only a `+0` entry, that is a trusted-to-trusted chain, runs a trusted
  poll.
- `trusted_residual_slots_skipped`: member skip bits on valid record slots of the
  member descriptors built (see [Sealed B3](#sealed-b3)). Like
  `trusted_residual_slots_armed` it is counted only while arming, once per region
  build, so it is 0 under `no-trusted-exit-chain` and `QEMU_SC_SEALED_SKIP_IRQ`.

`QEMU_SC_V7_EXPERIMENT=no-trusted-to-trusted-chain` restores the revision-3 refusal
of trusted-to-trusted chains on the same bytes; the experiment object reports it as
`no_trusted_to_trusted_chain`. Trusted-to-trusted chains bypass `tb_lookup`, so
`region_entries` no longer counts them; label the revision when comparing it across
binaries. The new counters use uncounted lookups, so the `trusted_tb_calls` and
`trusted_tb_chain_probes` identities still hold.

`trusted_tb_calls` counts trusted-membership lookups (non-null dispatcher
returns plus chain probes), not region exits. In trusted mode it equals
`loop_returns_nonnull + trusted_tb_chain_probes`.
`scopt.run.v7_stats` holds these definitions. `counter_problems` checks the
invariants, and `scopt rundir launch --v7-stats` and the firmware-inline
ablation diagnostics report or reject any violation. For older files without
`counters_revision`, `legacy_loop_returns` estimates the dispatcher returns as
`trusted_tb_calls - 2 * (chain_attempts - chain_skipped_global)`. This is
still a return count, not a region-exit count.
