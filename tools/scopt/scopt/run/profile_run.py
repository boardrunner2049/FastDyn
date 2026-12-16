"""``scopt profile run``: exact profile runs of a snapshot or artifact (§3.1-3.8, §5.11; WP14).

For each repetition (and input) the target is deployed into a fresh run
directory through the WP8 deploy oracle (a sparse warm copy, so the target is
never written), FastDyn runs once with ``QEMU_SC_PROFILE=<rd>/run.qprof`` and
``QEMU_SC_PROFILE_PHASES`` set (everything else ``QEMU_SC_*`` scrubbed), the
§4.8 proof must PASS, and the ``.qprof`` is ingested against the target with
the run's staged ``.sc`` (§3.6) and the digest of its staged bank input. The
per-run profiles are merged into ``OUT/merged.profile.json``. A passing
campaign also publishes the merged profile when ``--store`` is given.

Sealed snapshots (``sealed=True``, ``scopt profile run --sealed``): a sealed
exact-PC capture (every record has ``CF_PCREL`` clear) only matches its records
under sealed replay (``QEMU_SC_SEALED=icount`` for counted TBs, ``1`` for
uncounted TBs). An ordinary replay misses every record and the profile cannot
join (PROFILE_INCOMPATIBLE). ``sealed`` sets that switch, and
``trusted`` also ``QEMU_SC_TRUSTED=1``, after the scrub; ``QEMU_SC_PROFILE``
(which never chains and refuses sc6 arming) is unchanged. A sealed miss is
fatal, so the cache must cover every PC and execution context of the input. The
key mode is checked before any run: ``sealed_needs_exact_pc`` when ``sealed``
targets a ``CF_PCREL`` record, ``exact_pc_needs_sealed`` when an all-exact-PC
target is profiled without it.

Isolation (T-B1-7): the target's files and every ``watch`` path (published
artifacts, the base manifest, ...) are hashed before the first run and after
the last; any difference fails the command. Rows the runs appended are
``PROFILE_ONLY`` in the profile (never merged into snapshot identities).

Writes ``OUT/profile_run.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..formats.sc_records import sha256_sparse
from .launcher import write_json

__all__ = ["ProfileRunError", "profile_env", "profile_run", "target_key_mode", "tree_hashes"]

SCHEMA = "scopt.profile_run/1"

class ProfileRunError(RuntimeError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _file_hash(p: Path) -> str:
    if p.suffix == ".sc":
        return "sha256:" + sha256_sparse(p)
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return "sha256:" + h.hexdigest()


def _fingerprint(path: Path) -> dict[str, Any]:
    st = path.stat()
    return {"sha256": _file_hash(path), "size": st.st_size,
            "ino": st.st_ino, "mtime_ns": st.st_mtime_ns}


def tree_hashes(paths: Sequence[str | os.PathLike], *, initial: Mapping[str, Any] | None = None
                ) -> dict[str, Any]:
    """``{path: {"sha256", "size", "ino", "mtime_ns"}}`` of every regular file under
    ``paths`` (a ``.sc`` is hashed sparse-aware: data runs plus holes).
    Entries already observed during the same check keep their original fingerprints."""
    out = dict(initial or {})
    for root in paths:
        root = Path(root)
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for p in files:
            if str(p) in out:
                continue
            out[str(p)] = _fingerprint(p)
    return out


def _diff(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
    d = [f"removed {k}" for k in sorted(set(a) - set(b))]
    d += [f"added {k}" for k in sorted(set(b) - set(a))]
    d += [f"changed {k}" for k in sorted(set(a) & set(b)) if a[k] != b[k]]
    return d


def _load_json(p: str | os.PathLike) -> dict[str, Any]:
    return json.loads(Path(p).read_text())


def _target_cflags(target: str | os.PathLike) -> set[int]:
    from ..formats.sc_records import ScFormatError, read_record_cflags
    from .deploy import resolve_artifact

    sc = Path(resolve_artifact(target)["sc"])
    if not sc.is_file():
        return set()
    try:
        return read_record_cflags(sc)
    except (OSError, ScFormatError):
        return set()


def _key_mode(flags: set[int]) -> str | None:
    from ..decode.search import is_pcrel

    modes = {is_pcrel(cflags) for cflags in flags}
    if not modes:
        return None
    if len(modes) == 2:
        return "mixed"
    return "pcrel" if modes == {True} else "exact_pc"


def target_key_mode(target: str | os.PathLike) -> str | None:
    """``"exact_pc"`` when every valid record of the target's ``.sc`` has
    ``CF_PCREL`` clear (a sealed capture), ``"pcrel"`` when every one has it set,
    ``"mixed"`` otherwise; ``None`` when there is no readable ``.sc`` or no record
    (deploy then reports the problem)."""
    return _key_mode(_target_cflags(target))


def _sealed_mode(target: Path, flags: set[int]) -> str:
    from ..formats.sealed_firmware import CF_USE_ICOUNT

    if _key_mode(flags) != "exact_pc":
        raise ProfileRunError("sealed_needs_exact_pc",
                              f"{target} needs a readable cache with only exact-PC records")
    counted = {bool(value & CF_USE_ICOUNT) for value in flags}
    if len(counted) != 1:
        raise ProfileRunError("mixed_sealed_icount",
                              f"{target} contains both counted and uncounted TBs")
    return "icount" if counted == {True} else "1"


def target_sealed_mode(target: Path) -> str:
    return _sealed_mode(target, _target_cflags(target))


def paired_sealed_mode(artifact: Path, baseline: Path, *, requested: bool,
                       baseline_digest: str | None = None, artifact_digest: str | None = None) -> str | None:
    """Bind a sealed comparison to both caches and the producer receipt, when available."""
    from ..importer.warm_origin import captured_sealed_mode

    try:
        captured = captured_sealed_mode(baseline, baseline_digest)
        compiled = captured_sealed_mode(artifact, artifact_digest)
    except (OSError, ValueError) as exc:
        raise ProfileRunError("sealed_capture_binding", str(exc)) from exc
    if not requested and captured is None and compiled is None:
        return None
    mode = target_sealed_mode(artifact)
    if target_sealed_mode(baseline) != mode:
        raise ProfileRunError("sealed_mode_mismatch",
                              "artifact and baseline use different instruction counting modes")
    if any(value is not None and value != mode for value in (captured, compiled)):
        raise ProfileRunError("sealed_mode_mismatch", "sealed replay metadata disagrees with cache records")
    return mode


def sealed_audit_env(artifact: Path, baseline: Path, *, requested: bool = True) -> dict[str, str]:
    mode = paired_sealed_mode(artifact, baseline, requested=requested)
    return {"QEMU_SC_SEALED": mode} if mode is not None else {}


def _replay_env(sealed: bool, trusted: bool, icount: bool) -> dict[str, str]:
    env = {}
    if sealed:
        env["QEMU_SC_SEALED"] = "icount" if icount else "1"
    if trusted:
        env["QEMU_SC_TRUSTED"] = "1"
    return env


def profile_env(qprof: str | os.PathLike, phase_spec: str = "", *, sealed: bool = False,
                trusted: bool = False, icount: bool = False) -> dict[str, str]:
    """The ``extra_env`` of one profile launch (applied after the scrub)."""
    env = {"QEMU_SC_PROFILE": str(qprof)}
    if phase_spec:
        env["QEMU_SC_PROFILE_PHASES"] = phase_spec
    return env | _replay_env(sealed, trusted, icount)


def profile_run(base_toml: str | os.PathLike, target: str | os.PathLike,
                out: str | os.PathLike, *, phases: Sequence[str] = (), reps: int = 1,
                inputs: Sequence[str | os.PathLike] = (), input_bank: str = "input",
                input_split: str = "train", qemu: str | os.PathLike | None = None,
                bundle: str | os.PathLike | None = None,
                runtime_identity: str | os.PathLike | None = None,
                artifact_domain: bool = False, store: str | os.PathLike | None = None,
                watch: Sequence[str | os.PathLike] = (), quiet: bool = False,
                timeout_s: float = 300.0, peer=None, sealed: bool = False,
                trusted: bool = False) -> dict[str, Any]:
    """Profile ``target`` (store snapshot dir, artifact dir or ``.sc``) into ``out``.

    The selected replay switches are recorded in ``profile_run.json``.
    """
    from ..formats.profile_v1 import (ProfileError, SnapshotUnits, check_flow, ingest, merge,
                                      publish_profile, write_profile)
    from ..formats.qprof_v1 import QprofFormatError
    from ..importer.warm_origin import captured_sealed_mode
    from .deploy import DeployError, deploy_new
    from .launcher import launch

    if reps < 1:
        raise ProfileRunError("bad_reps", "reps must be >= 1")
    if input_split not in ("train", "heldout", "final"):
        raise ProfileRunError("bad_split", input_split)
    tgt = Path(target).resolve()
    tdir = tgt if tgt.is_dir() else None
    bpath = Path(bundle) if bundle else (tdir / "bundle.json" if tdir else None)
    rpath = Path(runtime_identity) if runtime_identity else (
        tdir / "runtime_identity.json" if tdir else None)
    if bpath is None or not bpath.is_file():
        raise ProfileRunError("no_bundle", "need the target's bundle.json (or --bundle)")
    if rpath is None or not rpath.is_file():
        raise ProfileRunError("no_runtime_identity",
                              "need the target's runtime_identity.json (or --runtime-identity)")
    bdoc, rdoc = _load_json(bpath), _load_json(rpath)
    if qemu is None:
        qemu = (rdoc.get("qemu_exe_stat") or {}).get("path")
    out = Path(out).resolve()
    if out.exists() and any(out.iterdir()):
        raise ProfileRunError("out_not_fresh", f"{out} exists and is not empty")
    watched = [tgt, *[Path(w).resolve() for w in watch]]
    observed = {}

    def observe_cache(path):
        entry = _fingerprint(path)
        observed[str(path)] = entry
        return entry["sha256"]

    try:
        captured = captured_sealed_mode(tgt, read_digest=observe_cache)
    except (OSError, ValueError) as exc:
        raise ProfileRunError("sealed_capture_binding", str(exc)) from exc
    sealed = sealed or captured is not None
    flags = _target_cflags(tgt)
    key_mode = _key_mode(flags)
    if not sealed and key_mode == "exact_pc":
        raise ProfileRunError("exact_pc_needs_sealed",
                              f"{tgt} is an exact-PC (sealed) capture; an ordinary replay "
                              "matches none of its records (use --sealed)")
    mode = _sealed_mode(tgt, flags) if sealed else None
    if captured is not None and mode != captured:
        raise ProfileRunError("sealed_mode_mismatch", "capture manifest disagrees with cache records")
    replay_env = _replay_env(sealed, trusted, mode == "icount")
    before = tree_hashes(watched, initial=observed)
    out.mkdir(parents=True, exist_ok=True)
    phase_spec = ",".join(phases)

    plan: list[str | None] = [str(Path(i).resolve()) for i in inputs] or [None]
    runs: list[dict[str, Any]] = []
    profiles = []
    snapshot_units = None
    fails: list[str] = []
    for ii, inp in enumerate(plan):
        for rep in range(reps):
            name = f"rep-{rep}" if inp is None else f"in{ii}-rep-{rep}"
            rd_path = out / name
            rec: dict[str, Any] = {"name": name, "run_dir": str(rd_path), "input": inp, "rep": rep}
            runs.append(rec)
            try:
                rd, _dep = deploy_new(tgt, base_toml, rd_path, qemu=qemu, quiet=quiet,
                                      timeout_s=min(timeout_s, 300.0), label=f"profile:{name}",
                                      expected_sealed_mode=mode)
            except DeployError as e:
                rec["deploy_refused"] = e.code
                fails.append(f"{name}: deploy refused {e.code}: {e.detail}")
                continue
            qprof = rd.root / "run.qprof"
            env = profile_env(qprof, phase_spec) | replay_env
            doc = launch(rd, timeout_s=timeout_s, extra_env=env, capture_files_ok=True,
                         inputs={input_bank: inp} if inp else None, **({"peer": peer} if peer is not None else {}))
            rec.update(verdict=doc["verdict"], exit_code=doc["exit_code"],
                       appended=doc["appended"], output_norm_sha256=doc["output_norm_sha256"],
                       guest_norm=doc["guest_norm"], qemu=doc["qemu"],
                       qemu_sha256=doc["qemu_sha256"], qprof=str(qprof))
            log = Path(doc["stdout_log"]).read_text(errors="replace")
            rec["profile_banner"] = "supercache-profile:" in log
            if doc["verdict"] != "PASS":
                fails.append(f"{name}: run verdict {doc['verdict']}")
                continue
            if not qprof.is_file():
                fails.append(f"{name}: {qprof} was not written")
                continue
            in_rows = []
            if inp:
                in_rows = [{"name": os.path.basename(inp), "split": input_split,
                            "sha256": doc["inputs"][input_bank]["sha256"]}]
            try:
                if snapshot_units is None:
                    snapshot_units = SnapshotUnits.from_any(tgt)
                p = ingest(str(qprof), str(rd.cache), snapshot_units,
                           bundle_id=bdoc["bundle_id"], contract_id=bdoc["contract_id"],
                           runtime_identity=rdoc, run_id=f"{out.name}/{name}", inputs=in_rows,
                           domain_kind="artifact_units" if artifact_domain else "snapshot_units")
            except (QprofFormatError, ProfileError) as e:
                rec["ingest_rejected"] = e.reason
                fails.append(f"{name}: ingest rejected {e.reason}: {getattr(e, 'detail', '')}")
                continue
            ppath = write_profile(rd.root / "profile.json", p)
            flow = check_flow(p)
            rec.update(profile=ppath, profile_id=p.profile_id, complete=p.complete,
                       flow_ok=flow.ok, units=len(p.units), profile_only=len(p.profile_only),
                       transient_entries=p.transient["entries"],
                       total_dispatches=sum(r["total_dispatches"] for r in p.collection["runs"]))
            if not flow.ok:
                fails.append(f"{name}: flow conservation fails")
            profiles.append(p)

    del snapshot_units
    after = tree_hashes(watched)
    changed = _diff(before, after)
    if changed:
        fails.append("isolation: " + "; ".join(changed[:10]))
    res: dict[str, Any] = {
        "schema": SCHEMA, "base_toml": str(Path(base_toml).resolve()), "target": str(tgt),
        "phases": list(phases), "reps": reps, "inputs": plan if inputs else [],
        "sealed": sealed, "trusted": trusted, "target_key_mode": key_mode,
        # the replay switches beyond QEMU_SC_PROFILE{,_PHASES} (``phases`` above)
        "replay_env": replay_env,
        "qemu": None if qemu is None else str(qemu), "runs": runs,
        "isolation": {"watched": [str(w) for w in watched], "files": len(before),
                      "changed": changed, "ok": not changed, "before": before},
    }
    if profiles and len(profiles) == len(runs):
        try:
            m = merge(profiles) if len(profiles) > 1 else profiles[0]
            res["merged"] = {"path": write_profile(out / "merged.profile.json", m),
                             "profile_id": m.profile_id, "complete": m.complete,
                             "flow_ok": check_flow(m).ok, "runs": len(m.collection["runs"])}
            if not res["merged"]["flow_ok"]:
                fails.append("merged profile: flow conservation fails")
            if store is not None and not fails:
                res["merged"]["published"] = publish_profile(store, m)
        except ProfileError as e:
            fails.append(f"merge: {e.reason}: {getattr(e, 'detail', '')}")
    res["verdict"] = "PASS" if not fails else "FAIL"
    res["failures"] = fails
    write_json(out / "profile_run.json", res)
    return res
