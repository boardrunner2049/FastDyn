"""``scopt optimize``, ``scopt load`` and optional ``scopt audit``."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import click

from .select_warm import selection_timing_options


def register(group: click.Group) -> None:
    group.add_command(optimize_cmd)
    group.add_command(load_cmd)
    group.add_command(validate_cmd, name="audit")
    group.add_command(validate_cmd, name="validate")  # deprecated explicit-audit alias


@click.command("load")
@click.argument("artifact", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--runtime-identity", "runtime_file",
              type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="RuntimeIdentity to check against the cache header.")
@click.option("--trusted", is_flag=True, help="Trust stored record and payload checksums while checking structural bounds and references.")
@click.option("--json", "as_json", is_flag=True)
def load_cmd(artifact: Path, runtime_file: Path | None, as_json: bool, trusted: bool) -> None:
    """Check only loader-required format, bounds, and runtime compatibility."""
    from contextlib import nullcontext
    from ..canon import hexaddr
    from ..formats.artifact import SIDECAR
    from ..formats.sc_records import ScFormatError, read_sc, structural_findings, trusted_record_input
    from ..formats.supercache import checked_cache_end

    cache = artifact / "cache.sc"
    if not cache.is_file():
        raise click.ClickException("artifact has no cache.sc")
    with trusted_record_input() if trusted else nullcontext():
        parsed = read_sc(cache)
    problems = list(parsed.header_problems)
    problems.extend(f"slot {row.slot}: {row.reason}" for row in parsed.skipped[:8])
    problems.extend(f"{row.code}: {row.detail}" for row in
                    structural_findings(parsed, scan_zeros=False)
                    if row.code not in parsed.header_problems)
    end = parsed.max_end
    if not problems:
        try:
            end = checked_cache_end(parsed, trusted_input=trusted)
        except ScFormatError as exc:
            problems.append(str(exc))
    runtime = json.loads(runtime_file.read_text()) if runtime_file else None
    if runtime is not None:
        for key in ("runtime_signature", "code_address", "code_size", "prologue_end"):
            expected = runtime.get(key)
            actual = hexaddr(getattr(parsed.header, key))
            if expected is not None and expected != actual:
                problems.append(f"runtime mismatch: {key} {expected} != {actual}")
        for key in ("tb_size", "host_page_size", "target_page_bits"):
            expected = runtime.get(key)
            actual = getattr(parsed.header, key)
            if expected is not None and expected != actual:
                problems.append(f"runtime mismatch: {key} {expected} != {actual}")
    sidecar = None
    if (artifact / SIDECAR).is_file():
        sidecar = json.loads((artifact / SIDECAR).read_text())
        if "x_required_host_features" in sidecar:
            from ..run.host_features import host_feature_problem

            problem = host_feature_problem(sidecar["x_required_host_features"])
            if problem:
                problems.append(problem)
    artifact_runtime = None
    if (artifact / "runtime_identity.json").is_file():
        artifact_runtime = json.loads((artifact / "runtime_identity.json").read_text())
    if runtime is not None:
        if sidecar is not None and sidecar.get("runtime_identity_id") not in (
                None, runtime.get("runtime_identity_id")):
            problems.append("runtime mismatch: runtime_identity_id")
        if artifact_runtime is not None:
            for key in ("runtime_identity_id", "qemu_sha256", "plugin_sha256",
                        "normalized_config_sha256", "cpuinfo", "supercache_flat"):
                expected = runtime.get(key)
                actual = artifact_runtime.get(key)
                if expected is not None and actual is not None and expected != actual:
                    problems.append(f"runtime mismatch: {key} {expected} != {actual}")
    doc = {"loadable": not problems, "problems": problems, "user_trusted_input": trusted,
           "version": parsed.header.version, "units": len(parsed.valid_slots),
           "max_end": end,
           "assurance": None if sidecar is None else sidecar.get("x_assurance"),
           "audited": None if sidecar is None else sidecar.get("x_audited")}
    if as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
    else:
        click.echo(("loadable" if not problems else "REFUSED") +
                   f": v{doc['version']}, {doc['units']} units, max_end={doc['max_end']:#x}")
        for problem in problems:
            click.echo(f"  {problem}", err=True)
    if problems:
        raise click.exceptions.Exit(2)


def _open_snapshot(spec: str, store: str | None, *, audit: bool = False):
    from ..importer.import_cache import (is_store_snapshot, open_compiler_snapshot,
                                        open_snapshot)

    p = Path(spec)
    if not is_store_snapshot(p) and store is not None:
        p = Path(store) / "snapshots" / spec.split(":", 1)[-1]
    if not is_store_snapshot(p):
        raise click.UsageError(f"{spec}: not a store snapshot directory (or id in --store)")
    return open_snapshot(p) if audit else open_compiler_snapshot(p)


def _splice_generation(snap, stage, store, views, params):
    """Compile the native prefix and pass its in-memory IR to the next stage."""
    from ..manager import PipelineError
    from ..validate import optimize

    intermediate = Path(store) / "native-generations"
    res = optimize(snap, stage, intermediate, profiles=views, params=params)
    doc = res.to_json()
    doc["passes"] = [p.to_json() for p in res.candidate.passes]
    doc["convergence"] = dict(res.candidate.convergence)
    if not res.published or any(p["outcome"] == "failed" for p in doc["passes"]):
        raise PipelineError(f"native prefix rejected: {res.reason or doc['passes']}")
    if res.output_snapshot is None:
        raise PipelineError("native generation did not return compiler IR")
    compiled = res.output_snapshot
    return compiled, {"snapshot_dir": None, "input_snapshot": snap.snapshot_id,
                      "output_snapshot": compiled.snapshot_id,
                      "artifact_dir": str(res.artifact_dir), "artifact_id": res.artifact_id,
                      "assurance": "compiler-produced/user-vouched", "audited": False,
                      "passes": doc["passes"], "validation": doc["validation"],
                      "convergence": doc["convergence"]}


def _helper_prefix_profiles(views, source, compiled):
    """Carry training counts across this invocation's host-only helper splice."""
    from ..formats.profile_v1 import ProfileView
    from ..formats.region_v1 import unit_exits

    if not views:
        return []
    if source.unit_ids() != compiled.unit_ids():
        raise click.UsageError("helper prefix changed the captured unit set or slot order")
    def transfers(unit):
        return [(e.id, e.kind, e.slot, e.static_dest_vaddr) for e in unit_exits(unit)]

    for old, new in zip(source.units(), compiled.units(), strict=True):
        if old.key != new.key or old.vaddrs != new.vaddrs:
            raise click.UsageError(f"helper prefix changed guest translation identity for {old.uid}")
        if new.splice_applied and transfers(old) != transfers(new):
            raise click.UsageError(f"helper prefix changed guest transfers for {old.uid}")
    return [ProfileView.open(view.profile, compiled, kind="helper_splice",
                             input_snapshot_ids=(source.snapshot_id,)) for view in views]


def _profiles(sources, snap):
    from ..formats.profile_v1 import Profile, ProfileIncompatible, ProfileView, read_profile

    views, notes = [], []
    for source in sources:
        prof = source if isinstance(source, Profile) else read_profile(source)
        try:
            views.append(ProfileView.open(prof, snap))
        except ProfileIncompatible as e:
            notes.append(f"profile {prof.profile_id}: incompatible ({e})")
    return views, notes


def _inline_pipeline(pipeline, enable, only):
    from ..manager import load_pipeline, split_host_inline_selector

    options = set()
    enable = tuple(split_host_inline_selector(name, options) for name in enable)
    only = split_host_inline_selector(only, options)
    return load_pipeline(pipeline, inline_options=options), enable, only


def _automatic_loop_pgo(snap, store, launch, prep, views, options, *, trusted=False,
                        wanted_phase="steady", phase_arg="auto"):
    """Collect the training replay(s) and set ``options['phase']``.

    Returns the ``training_phase`` record (None when existing ``views`` are
    reused): which phase the passes read and why.  A training launch, launch
    ``benchmark_start`` virtual or kernel with a work-start marker keeps
    ``wanted_phase`` (normally ``steady``) and the replay must reach it
    (``TrainingPhaseError`` otherwise); without any marker the whole run
    (``boot``) is used and recorded, never silently."""
    import shutil
    import subprocess
    import tempfile
    from ..canon import sha256_id
    from ..formats.profile_v1 import ProfileView, ingest, write_profile
    from ..run.helper_pgo import (TrainingPhaseError, collect,
                                  resolve_training_phases)

    store = Path(store).resolve()
    store.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="helper-pgo-", dir=store))
    if launch is None:
        if not prep:
            raise click.UsageError("hot-loop-inline needs a training --helper-pgo-launch or --prep")
        launch = Path(prep) / "launch.json"
        if not launch.is_file():
            config = Path(prep) / "run.toml"
            fastdyn = shutil.which("fastdyn")
            if not config.is_file() or not fastdyn:
                raise click.UsageError("provide --helper-pgo-launch or a prep/run.toml and fastdyn on PATH")
            command = [fastdyn, "compile-launch", "-c", str(config), "-o", str(work / "baseline")]
            status = subprocess.run(command, stdout=sys.stderr).returncode
            if status:
                raise ValueError(f"training launch compilation exited {status}")
            launch = work / "baseline" / "launch.json"
    source = Path(snap.path)
    counts = work / "calls.json"
    edges = None if views else work / "training.qprof"
    training = None
    phases = None
    if edges:
        training = resolve_training_phases(Path(launch), phase_arg, wanted_phase)
        phases = training["phases"]
    collect(source, Path(launch), counts, edge_profile_path=edges, trusted=trusted, phases=phases)
    options.update(site_profile_path=str(counts), site_profile_sha256=sha256_id(counts.read_bytes()))
    if edges:
        meta = json.loads((source / "snapshot.json").read_bytes())
        profile = ingest(edges, source / "cache.sc", source, bundle_id=meta["bundle_id"],
                         contract_id=meta["contract_id"], runtime_identity=snap.runtime)
        write_profile(work / "training-profile.json", profile)
        views.append(ProfileView.open(profile, snap))
        row = None
        if phases:
            pid = profile.phase_id(training["phase"])
            row = next((p for p in profile.phases if p["id"] == pid), None)
        training = {**training, "reached": None if row is None else bool(row["reached"]),
                    "first_dispatch_index": None if row is None else row["first_dispatch_index"],
                    "match": None if row is None else row["match"],
                    "profile_id": profile.profile_id}
        if phases and not training["reached"]:
            # Never fall back to the whole run behind the user's back: a dead
            # marker (e.g. an inlined vComputeWindowStart) would train the
            # passes on boot.  --pgo-phase boot asks for that explicitly.
            tried = "; ".join(f"{c['source']} {c['vaddr']}"
                              + (f" (not chosen: {c['not_chosen']})" if "not_chosen" in c else "")
                              for c in training.get("candidates", ()))
            raise TrainingPhaseError(
                f"training replay never reached phase marker {training['phase']}@"
                f"{training['marker']} (source {training['source']}"
                + (f"; candidates: {tried}" if tried else "") + "); pass --pgo-phase "
                f"{training['phase']}@0xADDR of an executed marker, or --pgo-phase boot to "
                f"train on the whole run (training profile: {work / 'training-profile.json'})")
        if training["source"] == "whole_run_unmarked":
            # whole_run_explicit is a request (--pgo-phase boot or a boot pipeline).
            print(f"warning: training replay has no reached work-start marker "
                  f"({training['source']}); hot-site selection uses the whole-run "
                  f"'boot' phase instead of {wanted_phase!r}", file=sys.stderr)
        # An unmarked replay occupies QEMU's phase zero, named "boot", through
        # exit; a marked one names the measured window.  An explicit --params
        # phase still wins.
        options.setdefault("phase", training["phase"])
        training = {**training, "phase": options["phase"], "wanted": wanted_phase,
                    "qprof": str(edges)}
    return training


# These experiments share O4's exact-input, runtime and required-stage checks.
_O4_STUDIES = {"study-layout", "study-public", "study-arguments", "study-switches"}
_O4_HELP = "see docs/O4.md, 'Using O4'"


def is_o4_pipeline(pl) -> bool:
    return pl.name == "O4"


def _o4_profiles(paths, snap):
    """``(views, problems)``: the ``--profile`` files opened against ``snap``."""
    from ..formats.profile_v1 import ProfileIncompatible, ProfileView, read_profile

    views, problems = [], []
    for path in paths:
        try:
            prof = read_profile(path)
            views.append(ProfileView.open(prof, snap))
        except ProfileIncompatible as e:
            problems.append(f"--profile {path}: incompatible with the snapshot ({e})")
        except (OSError, ValueError, KeyError) as e:
            problems.append(f"--profile {path}: unreadable ({e})")
    return views, problems


def _o4_preflight(snap, pl, *, customized, profiles, ri_file, prep, elf, pgo_launch, exes,
                  helper_site_profile=None, runtime_mode="sealed"):
    """Fail fast, before any build work, when scopt O4 could not run as measured.

    ``customized``: the option names given that change what runs.  ``exes``:
    ``{capability: allowlist flag tuple}``. Returns the effective pipeline, the resolved
    allowlists and the preflight receipt, together with the validated profile views.
    Raises one usage error naming every problem."""
    import shutil
    from ..analysis.helper_hot_loop import exact_loop_profile
    from ..analysis.profitability import calibration_params
    from ..analysis.store import profile_phase_info
    from ..canon import hexaddr
    from ..decode.search import is_pcrel
    from ..formats.enums import RunInfoFlag
    from ..manager import DEFAULT_MIN_PROFILE_MATCH, PIPELINES_DIR, PipelineError, load_pipeline
    from ..passes.base import EditKind
    from ..validate import _ri_exe, qemu_capability, semantic_capable_exes

    problems = []
    path = PIPELINES_DIR / ("runtime/irq.toml" if runtime_mode == "irq" else f"{pl.name}.toml")
    try:
        packaged = load_pipeline(path)
    except PipelineError:
        packaged = None
    if packaged is None or packaged.pipeline_id != pl.pipeline_id:
        problems.append(f"pipeline {pl.name!r} is not the packaged {path}. "
                        "O4 is fixed. Give custom pipelines a distinct name.")
    if customized:
        problems.append(f"{', '.join(customized)}: O4 is fixed. Give custom pipelines a distinct name.")
    for flag, value in (("--runtime-identity", ri_file), ("--prep", prep), ("--elf", elf),
                        ("--profile", profiles)):
        if not value:
            problems.append(f"{flag} is required")

    phase = "steady"
    report = {"pipeline": pl.name, "pipeline_id": pl.pipeline_id, "phase": phase}
    if is_o4_pipeline(pl):
        report.update(lowering="public-tbs", disabled_passes=[])
    views = []
    if profiles:
        views, bad = _o4_profiles(profiles, snap)
        problems += bad
        exact = [v for v in views if exact_loop_profile(v, snap.snapshot_id, phase)]
        if views and not exact:
            problems.append(f"no --profile is an exact profile of this snapshot with phase "
                            f"{phase!r} reached (complete, exact dispatch, no overflow, "
                            "chaining disabled): record it with scopt profile run --sealed "
                            f"--trusted --phase {phase}@<marker>")
        matches = [profile_phase_info(v, phase, snap.unit_ids())[2] for v in exact]
        best = max((m for m in matches if m is not None), default=None)
        if exact and (best is None or best < DEFAULT_MIN_PROFILE_MATCH):
            problems.append(f"profile match of phase {phase!r} is {best} "
                            f"< {DEFAULT_MIN_PROFILE_MATCH}")
        report["profile_match"] = best

    run_info = snap.run_info
    icount = run_info is None or bool(run_info.flags & RunInfoFlag.ICOUNT_ENABLED)
    ordinary = any(is_pcrel(u.key.cflags) for u in snap.units())
    if runtime_mode == "irq":
        if run_info is None or not icount:
            problems.append("--o4-runtime irq requires a capture with instruction counting enabled")
    elif icount or (ordinary and not pl.fixed_point):
        problems.append(
            ("the snapshot was captured with icount on (or has no run info)" if icount else
             "the snapshot is not a sealed whole-firmware capture (CF_PCREL entry keys)")
            + "; O4 targets sealed icount-off captures; for ordinary captures use the SFB+B3 "
            "recipe (docs/b3-passes.md, configuration c5)")
    report["runtime_mode"] = "ordinary" if ordinary and runtime_mode != "irq" else runtime_mode
    report["snapshot"] = {"icount_off": not icount, "sealed": not ordinary}

    exes = {c: tuple(v) for c, v in exes.items()}
    runtime = {}
    exe = ri = None
    if ri_file:
        try:
            ri = json.loads(Path(ri_file).read_text())
            exe = _ri_exe(ri)
            if exe is None:
                problems.append(f"--runtime-identity {ri_file} names no qemu_sha256")
        except (OSError, ValueError, AttributeError) as e:
            problems.append(f"--runtime-identity {ri_file}: {e}")
            ri = None
    signature = hexaddr(snap.header.runtime_signature)
    if isinstance(ri, dict):
        # The capability table is consulted for this file's QEMU, but the artifact keeps
        # the snapshot's runtime_signature and ships its runtime identity (validate.py):
        # a sealed run refuses it on any QEMU other than the one that captured it.
        snap_exe = _ri_exe(snap.runtime)
        if ri.get("runtime_signature") != signature:
            problems.append(f"--runtime-identity {ri_file} does not describe the QEMU that "
                            f"captured this snapshot: runtime_signature "
                            f"{ri.get('runtime_signature')} against the snapshot's {signature}")
        if snap_exe is not None and snap_exe != exe:
            problems.append(f"--runtime-identity {ri_file} does not describe the QEMU that "
                            f"captured this snapshot: qemu_sha256 {exe} against the "
                            f"snapshot's {snap_exe}")
    if exe and pl.allowed_capabilities & {EditKind.CLONE, EditKind.REDIRECT_EXIT, EditKind.ADD_ENTRY}:
        verdict = qemu_capability(exe, "semantic")
        if verdict is False:
            problems.append(f"QEMU {exe} is marked incapable of semantic in "
                            "scopt/data/qemu_capabilities.json; no flag overrides that.")
            runtime["semantic"] = "known_incapable"
        elif verdict is True:
            exes["semantic"] += ("sha256:" + exe,)
            runtime["semantic"] = "capability_table"
        elif exe in semantic_capable_exes(exes["semantic"]):
            runtime["semantic"] = "allowlisted"
        else:
            problems.append(f"QEMU {exe} is not in scopt/data/qemu_capabilities.json and not "
                            f"allowlisted for semantic: confirm it supports the semantic extension, "
                            f"then pass --semantic-exe sha256:{exe} (or set SCOPT_SEMANTIC_EXES)")
            runtime["semantic"] = "unknown"
    report["runtime"] = {"exe": exe, "runtime_signature": signature, "capabilities": runtime}

    # A workspace or environment calibration changes the B3 passes' costs (manager.py);
    # O4 was measured with the built-in ones.
    cal = calibration_params()
    if cal:
        problems.append(f"B3 cost calibration {cal} is active (SCOPT_B3_CALIBRATION or "
                        "$FASTDYN_ROOT/runs/b3-explore/wp16/calibration.json); O4 was measured "
                        "with the built-in costs")

    if any(e.name == "host-inline" and e.params.get("hot_loop_only") for e in pl.passes):
        launch = None
        if helper_site_profile:
            launch = "--helper-site-profile"
        elif pgo_launch:
            launch = "--pgo-launch"
        elif prep and (Path(prep) / "launch.json").is_file():
            launch = "prep launch.json"
        elif prep and (Path(prep) / "run.toml").is_file() and shutil.which("fastdyn"):
            launch = "prep run.toml"
        if launch is None:
            problems.append("host-inline hot_loop_only needs a training launch: --pgo-launch "
                            "<sealed compiled launch.json>, a complete --helper-site-profile with --profile, or a --prep with launch.json, or "
                            "with run.toml and fastdyn on PATH")
        report["pgo_launch"] = launch
    if problems:
        raise click.UsageError("scopt O4 preflight failed (" + _O4_HELP + "):\n  - "
                               + "\n  - ".join(problems))
    report["required_stages"] = [e.name for e in pl.passes]
    return pl, exes, report, views


def _select_output(doc, original_snapshot, cases_path, out, timing=None):
    doc["warm_baseline"] = str(original_snapshot) if original_snapshot is not None else None
    doc["warm_baseline_sha256"] = (timing or {}).get("expected_warm_sha256")
    if cases_path is None:
        doc.update(selected_artifact=str(original_snapshot) if original_snapshot is not None else None,
                   selection_reason="candidate_unmeasured" if original_snapshot is not None
                   else "warm_baseline_unverified")
        return
    from .select_warm import _cases
    from ..run.warm_selection import select_warm_cache

    try:
        cases, excluded = _cases(cases_path)
        choice = select_warm_cache(original_snapshot, Path(doc["artifact_dir"]), out,
                                   inputs=cases, training_inputs=excluded, **(timing or {}))
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    doc.update(selection=str(out.resolve() / "selection.json"), selection_status=choice["status"],
               selected_artifact=choice["selected_artifact"], selection_reason=choice["reason"])


@click.command("optimize")
@click.argument("snapshot")
@click.option("--pipeline", "pipeline", default=None,
              help="Pipeline name or TOML file. Combine host-inline options, e.g. host-inline=faulting,4-level. "
                   "N-level sets the maximum inline depth to a positive integer. Add extreme to "
                   "require full site coverage; maximal exhausts every supported certified "
                   "chain and keeps the proved subset.")
@click.option("-O", "opt_level", type=click.Choice(["4"]), default=None,
              help="Select the current O4 optimization pipeline.")
@click.option("--store", required=True, type=click.Path(file_okay=False),
              help="Store: artifacts/ and rejections/ are written here.")
@click.option("--helper-site-profile", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Complete per-site call counts collected on this snapshot. Requires its exact edge --profile.")
@click.option("--o4-runtime", type=click.Choice(["sealed", "irq"]), default=None,
              help="Runtime contract for -O4. Use irq for instruction-counted execution with live interrupts.")
@click.option("--preserve-memory-bl-layout", is_flag=True,
              help="Keep otherwise relocated --chain-memory-bl callers in place when their local literal pool permits.")
@click.option("--reuse-address-values", is_flag=True, help="Reuse available native addresses across verified memory paths on O4.")
@click.option("--fold-tlb-index", is_flag=True, help="Enable capture-matched x86-64 BMI2 TLB index folding on O4.")
@click.option("--icount-entry-sfb/--no-icount-entry-sfb", default=None,
              help="Split the budget and IRQ checks in eligible public TBs. Counted O4 enables "
                   "this with a verified x86-64 CPU layout. The positive flag requires that layout.")
@click.option("--chain-private-memory-bl", is_flag=True,
              help="Route proved residual private memory callers through recoverable, chainable public TBs.")
@click.option("--chain-memory-bl", is_flag=True,
              help="Chain calls after guest memory operations under one cache-wide Cortex-M3/M4 specialization. "
                   "Requires a complete cold capture with no MPU/debug/unsupported-mode history.")
@click.option("--chain-spill-bl", is_flag=True,
              help="Extend memory or FP call chaining across proved x86-64 TCG spill/reload pairs.")
@click.option("--chain-fp-bl", is_flag=True,
              help="Chain direct Thumb calls following verified scalar floating-point helpers.")
@click.option("--chain-conditional-b", is_flag=True,
              help="Chain the proved taken exit of a Thumb conditional branch across guest pages.")
@click.option("--chain-page-fallthrough", is_flag=True,
              help="Chain proved sequential Thumb exits at a guest page boundary.")
@click.option("--chain-direct-b", is_flag=True,
              help="Chain unconditional off-page Thumb branches on the reviewed Cortex-M4 runtime.")
@click.option("--group-stack-loads", is_flag=True,
              help="Reuse one checked software TLB entry for consecutive Cortex-M4 stack return loads.")
@click.option("--lookup-multi-ram-returns", is_flag=True,
              help="Specialize the existing RAM path of verified multi-register Thumb stack returns.")
@click.option("--lookup-ram-returns", is_flag=True,
              help="Reuse the proven ARM translation context on RAM hits for stack returns.")
@click.option("--chain-ram-bl", is_flag=True,
              help="Chain proven RAM-load paths before direct Thumb calls on Cortex-M4.")
@click.option("--rank-guarded-slots", is_flag=True,
              help="Prioritize proved public chains by exact steady lookup counts when the slot table fills.")
@click.option("--relocate-packed-bl", is_flag=True,
              help="Enable --chain-multi-bl and relocate eligible callers that lack space for a direct slot.")
@click.option("--chain-pure-static", is_flag=True,
              help="Chain proved off-page unconditional branches and fallthroughs from single-page integer TBs.")
@click.option("--chain-multi-bl", is_flag=True,
              help="Chain proven immediate Thumb calls at the end of public multi-instruction Cortex-M3/M4 TBs.")
@click.option("--relax-region-helper-calls", is_flag=True,
              help="Also relax proven helper calls in private WHOPR members. Requires --relax-helper-calls.")
@click.option("--relax-helper-calls", is_flag=True,
              help="Use same-size direct host calls for verified in-range pooled QEMU helper calls after linking.")
@click.option("--fold-helper-tails", is_flag=True,
              help="Call the final function directly when a captured x86-64 helper only jumps to it.")
@click.option("--lookup-state-reuse", is_flag=True,
              help="Use proven ARM state at eligible public lookup exits (Cortex-M3/M4).")
@click.option("--prove-helper-calls", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              metavar="SOLVER_PYTHON", help="Keep only helper substitutions proved in the emitted caller.")
@click.option("--helper-spec/--no-helper-spec", default=None,
              help="Bind proven constant helper arguments while linking the cache. "
                   "O4 enables this when the capture executable contains an offline helper catalog.")
@click.option("--trusted", "trust_input", is_flag=True,
              help="Use trusted-development record reads during compilation and training.")
@click.option("--profile", "profiles", multiple=True, type=click.Path(exists=True),
              help="Profile v1 file (profile.json); repeatable.")
@click.option("--pgo-launch", "--helper-pgo-launch", "helper_pgo_launch", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Ordinary compiled training launch.json for automatic hot-loop profiling.")
@click.option("--pgo-phase", "pgo_phase", default="auto", show_default=True,
              help="Training phase marker for automatic PGO (without --profile): auto (the "
                   "launch's QEMU_SC_PROFILE_PHASES, else its single benchmark_start virtual, "
                   "else <phase>@vComputeWindowStart from the kernel, else the whole run; a "
                   "marker the replay never reaches is an error), boot (whole run), "
                   "NAME@0xADDR or NAME@SYMBOL.")
@click.option("--disable", multiple=True,
              help="Skip this pass.")
@click.option("--enable", multiple=True,
              help="Opt a pipeline pass back in (repeatable). Accepts host-inline=<options>.")
@click.option("--only", default=None,
              help="Restrict execution to one pass. Accepts host-inline=<options>. Default-disabled "
                   "passes still need --enable unless the pipeline entry sets enabled = true.")
@click.option("--params", "params_file", type=click.Path(exists=True, dir_okay=False),
              help='JSON file {"<pass>": {<param>: <value>}} overlaid on the pipeline params.')
@click.option("--b3", "b3_mode", is_flag=True,
              help="B3/B4 mode (design §3.4-3.9, WP21): enable CLONE/REDIRECT_EXIT/ADD_ENTRY/"
                   "ATTACH_FACT/PURE_REWRITE and region-scope passes; package a canonical v7 "
                   "semantic artifact using compiler/linker checks only (implied by a pipeline "
                   "that allows a B3 kind).")
@click.option("--runtime-identity", "ri_file", type=click.Path(exists=True, dir_okay=False),
              help="--b3: RuntimeIdentity the artifact targets (default: the snapshot's).")
@click.option("--semantic-exe", "--v6-exe", "semantic_exes", multiple=True,
              help="--b3: admit a QEMU executable digest for the v7 semantic extension.")
@click.option("--v7-exe", "v7_exes", multiple=True,
              help="--b3: firmware-region-v7-capable exe sha256 (repeatable; separate from the "
                   "semantic-extension capability).")
@click.option("--v7-trusted-exe", "trusted_v7_exes", multiple=True,
              help="--b3: trusted firmware-region-v7 exe sha256 (distinct unsafe ABI).")
@click.option("--v7-member-skip-exe", "member_skip_exes", multiple=True,
              help="--b3: exe sha256 whose loader honours composed v7 member skip flags "
                   "(repeatable; also SCOPT_V7_MEMBER_SKIP_EXES).")
@click.option("--selftest", "selftest_file", type=click.Path(dir_okay=False),
              help="Deprecated optimize option; proof self-tests belong to explicit scopt audit.")
@click.option("--prep", type=click.Path(exists=True, file_okay=False),
              help="--b3: scopt prepare dir (patch-plan content for patch-join).")
@click.option("--elf", type=click.Path(exists=True, dir_okay=False),
              help="--b3: guest firmware ELF (sha256 must equal the bundle image_hash).")
@click.option("--warm-baseline", type=click.Path(path_type=Path, exists=True, file_okay=False),
              help="Ordinary warm store snapshot, including when it is in another store.")
@click.option("--warm-stage", multiple=True, type=click.Path(path_type=Path, exists=True, file_okay=False),
              help="Published intermediate artifact proving a missing reimport edge (repeatable).")
@click.option("--select-with", type=click.Path(path_type=Path, exists=True, dir_okay=False),
              help="After packaging, compare against the original warm snapshot using these timing cases.")
@click.option("--selection-out", type=click.Path(path_type=Path, file_okay=False),
              help="Fresh evidence directory for --select-with.")
@selection_timing_options
@click.option("--json", "as_json", is_flag=True)
def optimize_cmd(snapshot, pipeline, store, profiles, disable, enable, only, params_file, b3_mode,
                 ri_file, semantic_exes, v7_exes, trusted_v7_exes, member_skip_exes, selftest_file, prep,
                 elf, as_json, select_with=None, selection_out=None, sealed_replay=False,
                 qemu=None, pairs=12, seed=193483, timeout=90.0, alpha=0.05, warm_baseline=None, warm_stage=(),
                 helper_pgo_launch=None, trust_input=False, pgo_phase="auto", opt_level=None,
                 o4_runtime=None, helper_site_profile=None, helper_spec=None, prove_helper_calls=None, lookup_state_reuse=False,
                 lookup_ram_returns=False, lookup_multi_ram_returns=False, group_stack_loads=False, fold_helper_tails=False, relax_helper_calls=False, relax_region_helper_calls=False, icount_entry_sfb=None, fold_tlb_index=False, reuse_address_values=False,
                 rank_guarded_slots=False, chain_multi_bl=False, chain_pure_static=False, chain_ram_bl=False, chain_memory_bl=False, chain_private_memory_bl=False, preserve_memory_bl_layout=False, relocate_packed_bl=False,
                 chain_direct_b=False, chain_page_fallthrough=False, chain_conditional_b=False, chain_fp_bl=False, chain_spill_bl=False):
    """Run PIPELINE on SNAPSHOT, link, check loadability, and publish the artifact.

    SNAPSHOT is a store snapshot directory or a SnapshotId in --store. Exit
    status 0 when an artifact is published, 2 when the candidate is rejected
    (store/rejections/<candidate>.json; nothing published).  -O4 runs scopt O4
    (docs/O4.md): a preflight refuses inputs O4 was not measured on, and a stage
    gate rejects (exit 2, nothing published) a build in which any O4 pass did not run.
    """
    from ..manager import PIPELINES_DIR, PipelineEntry, PipelineError
    from ..passes.base import B3_EDIT_KINDS, NATIVE_EDIT_KINDS, EditKind
    from ..validate import optimize

    if (pipeline is None) == (opt_level is None):
        raise click.UsageError("give exactly one of --pipeline and -O4")
    chain_multi_bl = chain_multi_bl or relocate_packed_bl
    if chain_spill_bl and not (chain_memory_bl or chain_fp_bl):
        raise click.UsageError("--chain-spill-bl requires --chain-memory-bl or --chain-fp-bl")
    if chain_private_memory_bl and not chain_memory_bl:
        raise click.UsageError("--chain-private-memory-bl requires --chain-memory-bl")
    if preserve_memory_bl_layout and not chain_memory_bl:
        raise click.UsageError("--preserve-memory-bl-layout requires --chain-memory-bl")
    public_calls = any((chain_multi_bl, chain_pure_static, chain_ram_bl, chain_memory_bl, chain_direct_b,
                        chain_page_fallthrough, chain_conditional_b, chain_fp_bl))
    if rank_guarded_slots and not (public_calls and profiles):
        raise click.UsageError("--rank-guarded-slots requires a public chaining pass and --profile")
    any_ram_returns = lookup_ram_returns or lookup_multi_ram_returns
    if relax_region_helper_calls and not relax_helper_calls:
        raise click.UsageError("--relax-region-helper-calls requires --relax-helper-calls")
    if (lookup_state_reuse or any_ram_returns or group_stack_loads or public_calls or relax_helper_calls or fold_helper_tails or icount_entry_sfb) and only is not None:
        raise click.UsageError("public linker passes cannot run with --only")
    named_o4 = opt_level is not None or pipeline == "O4"
    if icount_entry_sfb and (not named_o4 or o4_runtime != "irq"):
        raise click.UsageError("--icount-entry-sfb requires -O4 --o4-runtime irq")
    if reuse_address_values and not named_o4:
        raise click.UsageError("--reuse-address-values requires -O4. Select the pass in a custom pipeline instead.")
    if fold_tlb_index and not named_o4:
        raise click.UsageError("--fold-tlb-index requires -O4. Select the pass in a custom pipeline instead.")
    if o4_runtime and not named_o4:
        raise click.UsageError("--o4-runtime requires -O4")
    if helper_site_profile and (not profiles or helper_pgo_launch):
        raise click.UsageError("--helper-site-profile requires --profile and is exclusive with --pgo-launch")
    if named_o4:
        pipeline = str(PIPELINES_DIR / ("runtime/irq.toml" if o4_runtime == "irq" else "O4.toml"))
    # Older O4 invocations explicitly requested public TBs with this switch.
    if named_o4 and disable == ("firmware-inline",):
        disable = ()
    customized = [flag for flag, given in (("--disable", disable), ("--enable", enable),
                                           ("--only", only), ("--params", params_file),
                                           (f"--pgo-phase {pgo_phase}", pgo_phase != "auto"))
                  if given]
    snap = _open_snapshot(snapshot, store)
    params = json.loads(Path(params_file).read_text()) if params_file else None
    try:
        pl, enable, only = _inline_pipeline(pipeline, enable, only)
        enable, disable, only, params = pl.resolve_pass_options(enable, disable, only, params)
        pl.validate_pass_options(enable, disable, only)
    except PipelineError as e:
        raise click.UsageError(str(e)) from e
    o4 = None
    if is_o4_pipeline(pl) or pl.name in _O4_STUDIES:
        pl, exes, o4, views = _o4_preflight(
            snap, pl, customized=customized,
            profiles=profiles, ri_file=ri_file, prep=prep,
            elf=elf, pgo_launch=helper_pgo_launch, helper_site_profile=helper_site_profile,
            runtime_mode=o4_runtime or "sealed",
            exes={"semantic": semantic_exes, "trusted_v7": trusted_v7_exes, "member_skip": member_skip_exes})
        semantic_exes, trusted_v7_exes, member_skip_exes = (
            exes["semantic"], exes["trusted_v7"], exes["member_skip"])
    if reuse_address_values:
        pl = replace(pl, passes=(*pl.passes, PipelineEntry("reuse-address-values", 1, enabled=True)))
    if fold_tlb_index:
        from ..passes.fold_tlb_index import CPUINFO_BMI2

        if snap.run_info is None or not snap.run_info.cpuinfo & CPUINFO_BMI2:
            raise click.UsageError("--fold-tlb-index requires a capture with x86-64 BMI2")
        pl = replace(pl, passes=(*pl.passes, PipelineEntry("fold-tlb-index", 1, enabled=True)))
        o4.update(pipeline_id=pl.pipeline_id, required_stages=[entry.name for entry in pl.passes])
    from ..helper_spec import captured_helper_spec, check_capture_mode, resolve_helper_spec
    from ..run.launcher import file_sha256

    capture_info = getattr(snap, "run_info", None)
    offline_helpers = None
    captured = captured_helper_spec(capture_info)
    if o4 is not None or helper_spec is not None or captured or prove_helper_calls:
        provided = json.loads(Path(ri_file).read_text()) if ri_file else {}
        identities = (snap.runtime or {}, provided)
        paths = ((identity.get("qemu_exe_stat") or {}).get("path") for identity in identities)
        target = qemu or next((Path(path) for path in paths if path and Path(path).is_file()), None)
        try:
            if target:
                digest = file_sha256(target)
                if any(identity.get("qemu_sha256") not in (None, digest) for identity in identities):
                    raise ValueError(f"helper specialization executable {target} differs from the capturing QEMU")
            decision = resolve_helper_spec(helper_spec, is_o4=o4 is not None, qemu=target)
            check_capture_mode(decision, capture_info)
            if decision.enabled and (only is not None or not (b3_mode or pl.allowed_capabilities & B3_EDIT_KINDS)):
                raise ValueError("offline helper specialization requires the full TB-chaining linker or -O4")
            if prove_helper_calls and not decision.enabled:
                raise ValueError("--prove-helper-calls requires enabled offline helper specialization")
            if decision.enabled:
                from ..helper_spec.offline import prepare_offline_helpers
                proof_options = {"proof_python": prove_helper_calls} if prove_helper_calls else {}
                offline_helpers = prepare_offline_helpers(snap, target, **proof_options)
        except (ValueError, OSError) as exc:
            raise click.UsageError(str(exc)) from exc
        if o4 is not None:
            o4["helper_spec"] = {**decision.to_json(), "captured_enabled": captured}
        if not as_json:
            click.echo(f"helper specialization {('on' if decision.enabled else 'off')} ({decision.reason})")
    icount_entries = None
    if named_o4 and o4_runtime == "irq":
        from ..o4_icount import IcountEntryUnavailable, prepare_public_icount

        reason = "disabled_by_user"
        if icount_entry_sfb is not False:
            try:
                icount_entries = prepare_public_icount(snap, target, profiles=views)
                reason = "verified_icount_layout"
            except IcountEntryUnavailable as exc:
                if icount_entry_sfb:
                    raise click.UsageError(str(exc)) from exc
                reason = str(exc)
            except (OSError, ValueError) as exc:
                raise click.UsageError(str(exc)) from exc
        o4["icount_entry_policy"] = {"enabled": icount_entries is not None, "reason": reason}
    lookup_bindings = helper_tails = helper_calls = ram_returns = multi_ram_returns = grouped_loads = None
    multi_bl = pure_static = ram_bl = memory_bl = None
    if lookup_state_reuse or any_ram_returns or group_stack_loads or public_calls or relax_helper_calls or fold_helper_tails:
        if not (b3_mode or pl.allowed_capabilities & B3_EDIT_KINDS):
            raise click.UsageError("public linker passes require the TB-chaining linker or -O4")
        from ..lookup_state_reuse import prepare_bindings

        try:
            if ri_file and json.loads(Path(ri_file).read_bytes()) != snap.runtime:
                raise ValueError("optimization runtime differs from the capturing runtime")
            if relax_helper_calls:
                from ..helper_relax import prepare_helper_calls

                helper_calls = prepare_helper_calls(snap, qemu)
            if fold_helper_tails:
                from ..helper_tail import prepare_helper_tails

                helper_tails = prepare_helper_tails(snap, qemu)
            if lookup_state_reuse or any_ram_returns or group_stack_loads or public_calls:
                bindings = prepare_bindings(snap, qemu, require_wrappers=lookup_state_reuse or any_ram_returns)
            if group_stack_loads:
                from ..grouped_stack_loads import prepare_grouped_loads

                grouped_loads = prepare_grouped_loads(bindings, qemu, elf=elf, prep=prep, live_thumb=lookup_multi_ram_returns)
            if any_ram_returns:
                from ..ram_returns import prepare_ram_returns

                option = "--lookup-ram-returns" if lookup_ram_returns else "--lookup-multi-ram-returns"
                return_binding = prepare_ram_returns(bindings, elf=elf, prep=prep, option=option)
                ram_returns = return_binding if lookup_ram_returns else None
                multi_ram_returns = return_binding if lookup_multi_ram_returns else None
            if lookup_state_reuse:
                lookup_bindings = bindings
            if public_calls:
                from ..multi_bl import prepare_multi_bl

                option = "--chain-pure-static" if chain_pure_static and not chain_multi_bl else "--chain-multi-bl"
                call_bindings = prepare_multi_bl(bindings, elf=elf, prep=prep, option=option)
                if preserve_memory_bl_layout or chain_private_memory_bl:
                    raise ValueError("guarded public slots grow the source TB. Fixed-layout and "
                                     "private-frontier public slots require the retired loader contract.")
                if chain_multi_bl:
                    multi_bl = replace(call_bindings, append_packed=relocate_packed_bl)
                pure_static = call_bindings if chain_pure_static else None

                if chain_ram_bl or chain_memory_bl or chain_direct_b or chain_page_fallthrough or chain_conditional_b or chain_fp_bl:
                    from ..memory_bl import prepare_memory_bl

                    memory_bl = replace(prepare_memory_bl(call_bindings, qemu=qemu, fp=chain_fp_bl, spills=chain_spill_bl, prep=prep),
                                        chain_spills=chain_spill_bl,
                                        private_frontier=chain_private_memory_bl,
                                        preserve_layout=preserve_memory_bl_layout,
                                        chain_calls=chain_memory_bl, chain_branches=chain_direct_b,
                                        chain_fallthroughs=chain_page_fallthrough,
                                        chain_conditional_branches=chain_conditional_b)
                    if chain_ram_bl:
                        ram_bl = memory_bl
        except (KeyError, OSError, ValueError) as exc:
            raise click.UsageError(f"public linker pass: {exc}") from exc
    if trust_input:
        from ..formats.sc_records import trusted_record_input
        click.get_current_context().with_resource(trusted_record_input())
    if bool(select_with) != bool(selection_out):
        raise click.UsageError("Use --select-with and --selection-out together.")
    if sealed_replay and not select_with:
        raise click.UsageError("--sealed-replay requires --select-with")
    timing = dict(qemu=qemu, pairs=pairs, seed=seed, timeout_s=timeout, alpha=alpha)
    if sealed_replay:
        timing["sealed"] = True
    origin = None
    if warm_baseline or warm_stage or select_with:
        from ..formats.artifact import ArtifactError
        from ..importer.warm_origin import ordinary_warm

        try:
            origin = ordinary_warm(Path(getattr(snap, "path", None) or snapshot),
                                   baseline=warm_baseline, prep=prep, stages=warm_stage)
        except (OSError, KeyError, ValueError, ArtifactError) as exc:
            raise click.UsageError(f"Invalid ordinary warm baseline evidence: {exc}") from exc
    original_snapshot = origin.path if origin else None
    if origin:
        timing["expected_warm_sha256"] = origin.cache_sha256
    if origin is None and (warm_baseline or warm_stage or select_with):
        raise click.UsageError("Cannot establish the original warm baseline. Supply --warm-baseline "
                               "and its --prep directory for older imports, and --warm-stage for "
                               "any missing intermediate artifacts.")
    if o4 is None:
        views, notes = _profiles(profiles, snap)
    else:
        # Recheck compatibility with the native output using the same documents
        # that passed preflight, even if a profile path is replaced during PGO.
        profiles = tuple(view.profile for view in views)
        notes = []
    training_phase = None
    reused_helper_sites = False
    for hot in pl.passes:
        policy = {**hot.params, **(params or {}).get(hot.name, {})}
        if hot.name in disable or only not in (None, hot.name):
            continue
        if hot.name != "host-inline" or not policy.get("hot_loop_only"):
            continue
        if notes:
            raise click.UsageError("; ".join(notes))
        params = dict(params or {})
        overrides = dict(params.get(hot.name, {}))
        collecting_edges = not views
        if helper_site_profile:
            from ..analysis.helper_hot_loop import exact_loop_profile, load_site_counts
            from ..canon import sha256_id

            phase = policy.get("phase", "steady")
            if not any(exact_loop_profile(v, snap.snapshot_id, phase) for v in views):
                raise click.UsageError(f"--helper-site-profile needs an exact edge profile reaching {phase!r}")
            try:
                digest = sha256_id(helper_site_profile.read_bytes())
                load_site_counts(helper_site_profile, snap, digest)
            except (KeyError, OSError, TypeError, ValueError) as e:
                raise click.UsageError(f"invalid --helper-site-profile: {e}") from e
            params[hot.name] = {**overrides, "site_profile_path": str(helper_site_profile.resolve()),
                                "site_profile_sha256": digest, "phase": phase}
            reused_helper_sites = True
            continue
        from ..run.helper_pgo import PhaseSpecError, TrainingPhaseError
        try:
            trained = _automatic_loop_pgo(snap, store, helper_pgo_launch, prep, views, overrides,
                                          trusted=trust_input,
                                          wanted_phase=policy.get("phase", "steady"),
                                          phase_arg=pgo_phase)
        except (PhaseSpecError, TrainingPhaseError) as exc:
            raise click.ClickException(f"training phase: {exc}") from exc
        except (OSError, ValueError, RuntimeError) as exc:
            raise click.ClickException(f"training replay failed: {exc}") from exc
        params[hot.name] = overrides
        if collecting_edges:
            training_phase = trained
    if helper_site_profile and not reused_helper_sites:
        raise click.UsageError("--helper-site-profile requires an enabled hot-loop host-inline pass")
    ignored = None
    if pgo_phase != "auto" and training_phase is None:
        ignored = ("no training edge profile was collected (it applies to --pgo-launch "
                   "training without --profile; helper call counts are always whole-run)")
    elif (pgo_phase not in ("auto", "boot") and training_phase is not None
          and training_phase["source"] == "whole_run_explicit"):
        # Only a pipeline phase "boot" resolves a marker spec to the whole run.
        ignored = (f"the pipeline phase is {training_phase['wanted']!r}, which always trains "
                   "on the whole unmarked run")
    if ignored:
        # Informational (after the incompatible-profile check above, which
        # turns every _profiles note into a usage error).
        note = f"--pgo-phase {pgo_phase} had no effect: {ignored}"
        notes.append(note)
        click.echo(f"note: {note}", err=True)
    native_stage = None
    from ..manager import HOST_INLINE_ALIASES
    native_names = {"host-inline", *HOST_INLINE_ALIASES}
    if (pl.passes and pl.passes[0].name in native_names
            and pl.allowed_capabilities & B3_EDIT_KINDS):
        from ..passes.host_inline import host_inline_mode

        splice, *rest = pl.passes
        if not rest or any(p.name in native_names for p in rest):
            raise click.UsageError("one native prefix followed by B3 passes is required")
        stage_params = {splice.name: params[splice.name]} if params and splice.name in params else {}
        standalone = replace(pl, name=splice.name, passes=(splice,),
                             allowed_capabilities=pl.allowed_capabilities & {EditKind.INLINE_CALL})
        if only == splice.name:
            pl = standalone
            params, b3_mode = stage_params, False
            disable = tuple(name for name in disable if name == splice.name)
            enable = tuple(name for name in enable if name == splice.name)
        else:
            if only is None and splice.name not in disable:
                if (splice.name == "host-inline" and
                        host_inline_mode({**splice.params, **stage_params.get(splice.name, {})}) == "island"):
                    raise click.UsageError("native_combination_unsupported: host-inline island mode "
                                           "requires a standalone pipeline; choose a splice mode for B3")
                try:
                    source = snap
                    snap, native_stage = _splice_generation(source, standalone, store, views, stage_params)
                except PipelineError as exc:
                    raise click.UsageError(str(exc)) from exc
                if profiles:
                    views, stage_notes = _profiles(profiles, snap)
                    notes.extend(stage_notes)
                else:
                    views = _helper_prefix_profiles(views, source, snap)
            limits = dict(pl.fixed_point)
            if limits and native_stage:
                limits["max_growth_bytes"] -= native_stage["convergence"]["growth_bytes"]
                if limits["max_growth_bytes"] <= 0:
                    raise click.UsageError("native prefix exhausted the pipeline growth budget")
            pl = replace(pl, fixed_point=limits, passes=tuple(rest),
                         allowed_capabilities=pl.allowed_capabilities - {EditKind.INLINE_CALL})
            disable = tuple(name for name in disable if name != splice.name)
            enable = tuple(name for name in enable if name != splice.name)
            params = {k: v for k, v in (params or {}).items() if k != splice.name}
    native = bool(pl.allowed_capabilities & NATIVE_EDIT_KINDS) or any(
        unit.inline_start is not None for unit in snap.units())
    layout_caps = {EditKind.PIN, EditKind.LAYOUT_ORDER, EditKind.PLACE}
    if native and (b3_mode or pl.allowed_capabilities & (B3_EDIT_KINDS | layout_caps)):
        raise click.UsageError("native_combination_unsupported: native islands need a standalone pipeline")
    if b3_mode or (pl.allowed_capabilities & B3_EDIT_KINDS):
        _optimize_b3(snap, pl, store, views, notes, params, disable, only, ri_file,
                     semantic_exes, v7_exes, trusted_v7_exes,
                     selftest_file, prep, elf, as_json, native_stage=native_stage,
                     selection=(original_snapshot, select_with, selection_out, timing), enable=enable,
                     training_phase=training_phase, member_skip_exes=member_skip_exes, o4=o4,
                     rank_guarded_slots=rank_guarded_slots,
                     lookup_bindings=lookup_bindings, multi_bl=multi_bl, pure_static=pure_static, ram_bl=ram_bl, memory_bl=memory_bl, ram_returns=ram_returns, multi_ram_returns=multi_ram_returns, grouped_loads=grouped_loads, icount_entries=icount_entries,
                     helper_tails=helper_tails, helper_calls=helper_calls,
                     region_calls=helper_calls if relax_region_helper_calls else None, offline_helpers=offline_helpers)
        return
    if o4 is not None:
        raise click.UsageError("scopt O4 needs the B3 path (" + _O4_HELP + ")")
    try:
        res = optimize(snap, pl, store, profiles=views, params=params,
                       disable=disable, only=only, enable=enable)
    except PipelineError as e:
        raise click.UsageError(str(e)) from e
    doc = res.to_json()
    doc["passes"] = [p.to_json() for p in res.candidate.passes]
    doc["convergence"] = dict(res.candidate.convergence)
    doc["notes"] = notes
    doc["training_phase"] = training_phase
    if res.published:
        _select_output(doc, original_snapshot, select_with, selection_out, timing)
    if as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
    else:
        for n in notes:
            click.echo(n)
        c = res.candidate
        for p in c.passes:
            click.echo(f"pass {p.name}@{p.version}: {p.outcome.value} ({p.reason})")
        if res.link is not None:
            lk = res.link
            click.echo(f"link: {'ok' if lk.ok else 'FAILED'}; moved "
                       f"{sum(1 for u in lk.units if u.moved)}/{len(lk.units)}; "
                       f"rollbacks {len(lk.rollbacks)}")
        if res.validation is not None:
            click.echo("validation: " + " ".join(f"{k}={v}" for k, v in
                                                 res.validation.codes().items()))
        if res.published:
            click.echo(f"artifact {res.artifact_id} ({res.publish_status})")
            click.echo(f"  {res.artifact_dir}")
            click.echo(f"  output snapshot {res.output_snapshot_id}")
        else:
            click.echo(f"REJECTED: {res.reason}")
            click.echo(f"  {res.rejection_path}")
    if doc.get("selection_reason") and not as_json:
        click.echo(f"deployment selection: {doc['selected_artifact'] or 'none'} ({doc['selection_reason']})")
    sys.exit(0 if res.published and doc.get("selection_status") != "error" else 2)


def _optimize_b3(snap, pl, store, views, notes, params, disable, only, ri_file,
                 semantic_exes, v7_exes, trusted_v7_exes,
                 selftest_file, prep, elf, as_json, native_stage=None, selection=None, enable=(),
                 training_phase=None, member_skip_exes=(), o4=None, rank_guarded_slots=False, lookup_bindings=None, multi_bl=None, pure_static=None, ram_bl=None, ram_returns=None, multi_ram_returns=None, grouped_loads=None, icount_entries=None,
                 memory_bl=None, helper_tails=None, helper_calls=None, region_calls=None, offline_helpers=None):
    from ..analysis.b3_inputs import resolve_for_snapshot
    from ..manager import PipelineError
    from ..manager_b3 import B3Env, optimize_b3

    try:
        resolve_for_snapshot(snap, elf=elf, prep=prep)
    except Exception as e:  # noqa: BLE001 - a mismatching input is a usage error
        raise click.UsageError(f"{getattr(e, 'code', type(e).__name__)}: {e}") from e
    ri = json.loads(Path(ri_file).read_text()) if ri_file else None
    env = B3Env(runtime=ri, semantic_exes=tuple(semantic_exes), v7_exes=tuple(v7_exes),
                trusted_v7_exes=tuple(trusted_v7_exes),
                member_skip_exes=tuple(member_skip_exes),
                selftest=None)
    gate = {} if o4 is None else {
        "required_stages": o4["required_stages"],
        "prior_stages": native_stage["passes"] if native_stage else ()}
    try:
        r = optimize_b3(snap, pl, store, env=env, profiles=views, params=params,
                        rank_guarded_slots=rank_guarded_slots,
                        disable=disable, only=only, enable=enable, lookup_bindings=lookup_bindings,
                        multi_bl=multi_bl, pure_static=pure_static, ram_bl=ram_bl, memory_bl=memory_bl, ram_returns=ram_returns, multi_ram_returns=multi_ram_returns, grouped_loads=grouped_loads, icount_entries=icount_entries, helper_tails=helper_tails, helper_calls=helper_calls, region_calls=region_calls, offline_helpers=offline_helpers, **gate)
    except PipelineError as e:
        raise click.UsageError(str(e)) from e
    c, pk, m = r["candidate"], r["package"], r["materialized"]
    doc = {"path": r["path"], "outcome": r["outcome"], "status": pk.status, "reason": pk.reason,
           "artifact_id": getattr(pk, "artifact_id", None),
           "artifact_dir": getattr(pk, "artifact_dir", None),
           "publish_status": getattr(pk, "publish_status", None),
           "rejection_path": getattr(pk, "rejection_path", None),
           "passes": [p.to_json() for p in c.passes], "notes": notes,
           "convergence": dict(c.convergence),
           "training_phase": training_phase,
           "downgraded": None if m is None else m.downgraded,
           "pass_byte_delta": None if m is None else m.pass_bytes,
           "validation": None if pk.validation is None else pk.validation.codes()}
    for name in ("icount_entry_sfb", "chain_multi_bl", "chain_pure_static", "chain_memory_bl", "chain_direct_b", "chain_page_fallthrough", "chain_conditional_b", "chain_fp_bl", "chain_spill_bl", "chain_ram_bl", "lookup_ram_returns", "lookup_multi_ram_returns", "group_stack_loads", "lookup_state_reuse", "fold_helper_tails", "specialize_helper_calls", "relax_helper_calls", "relax_region_helper_calls"):
        row = getattr(pk, name, None)
        if row is not None:
            doc[name] = row
            doc["passes"].append(row)
            if o4 is not None:
                o4[name] = {"enabled": True, "public_sites": row["n_edits"]}
                if name == "chain_memory_bl" and row["stats"].get("preserve_memory_bl_layout"):
                    o4[name]["preserve_memory_bl_layout"] = True
    if native_stage:
        doc["native_stage"] = native_stage
        doc["passes"] = [*native_stage["passes"], *doc["passes"]]
    if o4 is not None:
        from ..run.pass_policy import effective_configuration, gate_status

        doc["o4"] = o4
        doc["effective_configuration"] = effective_configuration(doc, status=gate_status)
    if selection and pk.status == "published":
        _select_output(doc, *selection)
    if as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True, default=str))
    else:
        for n in notes:
            click.echo(n)
        for p in c.passes:
            click.echo(f"pass {p.name}@{p.version}: {p.outcome.value} ({p.reason})")
        for name in ("icount_entry_sfb", "chain_multi_bl", "chain_pure_static", "chain_memory_bl", "chain_direct_b", "chain_page_fallthrough", "chain_conditional_b", "chain_fp_bl", "chain_spill_bl", "chain_ram_bl", "lookup_ram_returns", "lookup_multi_ram_returns", "group_stack_loads", "lookup_state_reuse", "fold_helper_tails", "specialize_helper_calls", "relax_helper_calls", "relax_region_helper_calls"):
            row = getattr(pk, name, None)
            if row is not None:
                unit = "helper call sites" if name in ("fold_helper_tails", "specialize_helper_calls", "relax_helper_calls", "relax_region_helper_calls") else "public exits"
                if name == "icount_entry_sfb":
                    unit = "public icount entries"
                click.echo(f"{name.replace('_', '-')}: {row['n_edits']} {unit}")
        if m is not None:
            click.echo(f"plan: {len(m.plan.grow)} grown units, {len(m.plan.variants)} variants, "
                       f"{len(m.downgraded)} downgraded (no_simplification); bytes per pass "
                       f"{m.pass_bytes}")
        if doc["validation"]:
            click.echo("validation: " + " ".join(f"{k}={v}" for k, v in doc["validation"].items()))
        if pk.status == "published":
            click.echo(f"artifact {doc['artifact_id']} ({doc['publish_status']})\n"
                       f"  {doc['artifact_dir']}")
        else:
            click.echo(f"REJECTED ({r['outcome']}): {pk.reason}\n  {doc['rejection_path']}")
    if doc.get("selection_reason") and not as_json:
        click.echo(f"deployment selection: {doc['selected_artifact'] or 'none'} ({doc['selection_reason']})")
    sys.exit(0 if pk.status == "published" and doc.get("selection_status") != "error" else 2)


@click.command("audit")
@click.argument("artifact", type=click.Path(exists=True, file_okay=False))
@click.option("--snapshot", "snapshot", default=None,
              help="Input snapshot directory (default: <store>/snapshots/<input id> next to "
                   "the artifact's store).")
@click.option("--dynamic", is_flag=True, help="V10: deploy and run (WP8 harness).")
@click.option("--sealed", is_flag=True,
              help="--dynamic: replay both exact-PC caches in their captured instruction counting mode.")
@click.option("-c", "--config", "configs", multiple=True,
              type=click.Path(exists=True, dir_okay=False),
              help="--dynamic: base FastDyn TOML; repeat for several held-out inputs.")
@click.option("--out", "out_dir", type=click.Path(file_okay=False),
              help="--dynamic: directory for the run directories and dynamic.json.")
@click.option("--reps", type=int, default=1, show_default=True)
@click.option("--qemu", type=click.Path(exists=True, dir_okay=False),
              help="--dynamic: QEMU binary (default: the RuntimeIdentity's executable).")
@click.option("--baseline", type=click.Path(exists=True, file_okay=False),
              help="--dynamic: baseline artifact/snapshot dir. Overrides --snapshot and defaults to the input snapshot.")
@click.option("--inputs", "inputs", multiple=True, type=click.Path(exists=True, dir_okay=False),
              help="--dynamic: held-out input files for the input RAM bank (one pair each).")
@click.option("--input-bank", default="input", show_default=True)
@click.option("--timeout", "timeout_s", type=float, default=300.0, show_default=True)
@click.option("--oracles", default=None,
              help="--dynamic: B3/B4 oracles to evaluate, comma separated, from O1,O2a,O2b,"
                   "O3,O5,O6 (design §9.4; WP26). Without it --dynamic runs V10 as before.")
@click.option("--mode", type=click.Choice(["icount", "noicount"]), default=None,
              help="--oracles: O2b mode (default: from the TOML's icount key).")
@click.option("--fixture-expected", type=click.Path(exists=True, dir_okay=False),
              help="--oracles: fixtures/b3/expected.py (per-mode fixture oracle).")
@click.option("--fixture-input", "fixture_inputs", multiple=True,
              help="--oracles: fixture input name per --inputs entry (e.g. 7, 11-heldout).")
@click.option("--o3", "o3_json", default=None,
              help='--oracles: O3 requirements as JSON: {"stats": {counter: ">0"}, '
                   '"hits": {probe label: ">0"}}.')
@click.option("--hit-target", "hit_targets", multiple=True,
              help="--oracles: restrict the gdb hit counters to these probe labels.")
@click.option("--negative-control", "negative_control", is_flag=True,
              help="--oracles: ARTIFACT is a negative control: O4 mode (deploy admits "
                   "it; exit 0 only when the mutant is detected in every case).")
@click.option("--test-policy", "test_policies", multiple=True,
              help="--oracles: admit an artifact built under this test policy.")
@click.option("--json", "as_json", is_flag=True)
def validate_cmd(artifact, snapshot, dynamic, sealed, configs, out_dir, reps, qemu, baseline,
                 inputs, input_bank, timeout_s, oracles, mode, fixture_expected,
                 fixture_inputs, o3_json, hit_targets, negative_control, test_policies,
                 as_json):
    """Explicitly audit a published ARTIFACT, or with --dynamic run V10.

    With --dynamic --oracles O1,O2b,... the B3/B4 dynamic oracles (design §9.4)
    run instead, for canonical v7 artifacts (scopt.run.oracles.dynamic_oracles);
    their verdict is pass, fail or incomplete (a requested oracle not run).
    With --negative-control the verdict is O4's (pass = mutant detected).
    Exit status 0 when every check passes, 1 otherwise (incomplete included),
    2 when refused (an artifact on a QEMU lacking its required v7 features; without
    --dynamic, an artifact the static V1-V9 check does not apply to: B3, B4
    and icount-entry artifacts, whose specialized audit inputs are separate).
    """
    from ..formats.artifact import id_hex, read_artifact
    from ..run.profile_run import ProfileRunError
    from ..validate import validate_artifact, validate_dynamic

    if sealed and not dynamic:
        raise click.UsageError("--sealed requires --dynamic")
    if dynamic and baseline is None and snapshot is not None:
        from ..importer.join import ImportRejected

        try:
            snapshot_id = _open_snapshot(snapshot, None, audit=True).snapshot_id
        except (ImportRejected, OSError, ValueError, KeyError) as exc:
            raise click.BadParameter(str(exc), param_hint="--snapshot") from exc
        expected = read_artifact(artifact).input_snapshot_id
        if snapshot_id != expected:
            raise click.BadParameter(f"expected artifact input {expected}, got {snapshot_id}",
                                     param_hint="--snapshot")
        baseline = snapshot

    if dynamic and oracles:
        from ..run.oracles import OracleRefused, dynamic_oracles

        if not configs or not out_dir:
            raise click.UsageError("--dynamic needs -c BASE.toml and --out DIR")
        try:
            doc = dynamic_oracles(artifact, configs, out_dir, oracles=oracles.split(","),
                                  baseline=baseline, reps=reps, qemu=qemu, timeout_s=timeout_s,
                                  inputs=inputs, input_bank=input_bank, mode=mode,
                                  fixture_expected=fixture_expected,
                                  fixture_inputs=list(fixture_inputs) or None,
                                  o3_requirements=json.loads(o3_json) if o3_json else None,
                                  hit_targets=list(hit_targets) or None,
                                  allow_negative_control=negative_control,
                                  test_policies=test_policies, sealed=sealed)
        except (ProfileRunError, OracleRefused) as e:
            click.echo(f"REFUSED: {e.code}: {e.detail}", err=True)
            sys.exit(2)
        if as_json:
            click.echo(json.dumps(doc, indent=2, sort_keys=True, default=str))
        elif negative_control:
            what = {"pass": "mutant detected", "fail": "mutant NOT detected",
                    "incomplete": "unknown (control not proved to run)"}[doc["verdict"]]
            click.echo(f"negative control O4 {doc['verdict']} ({what}): "
                       f"{len(doc['cases'])} cases")
            for c in doc["cases"]:
                for r in c["rows"]:
                    click.echo(f"  {r['oracle']} {r['verdict']}: {r['detail'][:160]}")
        else:
            click.echo(f"oracles {doc['verdict']}: {len(doc['cases'])} cases")
            for c in doc["cases"]:
                for r in c["rows"]:
                    click.echo(f"  {r['oracle']} {r['verdict']}: {r['detail'][:160]}")
        sys.exit(0 if doc["verdict"] == "pass" else 1)
    if dynamic:
        if not configs or not out_dir:
            raise click.UsageError("--dynamic needs -c BASE.toml and --out DIR")
        try:
            doc = validate_dynamic(artifact, configs, out_dir, baseline=baseline, reps=reps,
                                   qemu=qemu, timeout_s=timeout_s, inputs=inputs,
                                   input_bank=input_bank, sealed=sealed)
        except ProfileRunError as e:
            raise click.BadParameter(e.detail, param_hint="--sealed") from e
        if as_json:
            click.echo(json.dumps(doc, indent=2, sort_keys=True))
        else:
            click.echo(f"V10 {doc['verdict']}: {len(doc['runs'])} pairs; appended "
                       f"{doc['appended']}")
            for f in doc["failures"]:
                click.echo(f"  {f}")
        sys.exit(0 if doc["verdict"] == "pass" else 1)
    from ..formats.sc_records import ScFormatError
    from ..validate import static_not_applicable

    info = read_artifact(artifact)
    why = static_not_applicable(info)
    if why is not None:
        click.echo(f"REFUSED: static_not_applicable: {why}. This legacy static auditor "
                   "does not reconstruct specialized B3/firmware-region plans; use "
                   "`scopt audit --dynamic` for runtime differential checks.", err=True)
        sys.exit(2)
    if snapshot is None:
        snapshot = str(Path(artifact).resolve().parent.parent / "snapshots" /
                       id_hex(info.input_snapshot_id))
    snap = _open_snapshot(snapshot, None, audit=True)
    try:
        doc = validate_artifact(artifact, snap)
    except ScFormatError as e:
        click.echo(f"REFUSED: unreadable_sc: {e}", err=True)
        sys.exit(2)
    if as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
    else:
        click.echo(f"{doc['verdict']}: " + " ".join(f"{k}={v}" for k, v in doc["codes"].items()))
        for r in doc["rows"]:
            if r["result"] == "fail":
                click.echo(f"  FAIL {r['code']} {r['check']}: {r['detail']}")
        click.echo(f"stored validation.json agrees: {doc['stored_codes_agree']}")
    sys.exit(0 if doc["verdict"] == "accepted" else 1)
