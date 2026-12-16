"""Track ordinary captures separately from reimported optimizer generations."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from ..formats.artifact import ArtifactError, MANIFEST, SIDECAR, read_artifact, verify_manifest
from ..formats.sc_records import sha256_sparse
from ..formats.supercache import canonical_snapshot_id


@dataclass(frozen=True)
class WarmBaseline:
    path: Path
    snapshot_id: str
    cache_sha256: str


def _read(path):
    return json.loads(path.read_text())


def _hex(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", sid):
        raise ValueError(f"invalid snapshot ID: {sid}")
    return sid[7:]


def _prepared(prep, *, strict=False):
    if not prep or not (Path(prep) / "prep.json").is_file():
        return None
    doc = _read(Path(prep) / "prep.json")
    if (doc.get("schema") == "scopt.prepare/1" and doc.get("verdict") == "PASS"
            and doc.get("runs") and doc["runs"][0].get("kind") == "cold"):
        digest = doc.get("sc_sha256")
        if isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            return digest
    if strict:
        raise ValueError(f"invalid ordinary capture receipt: {Path(prep) / 'prep.json'}")
    return None


def _stage(path):
    artifact = read_artifact(path)
    if verify_manifest(path) or artifact.output_snapshot_id != canonical_snapshot_id(path / "cache.sc"):
        raise ValueError(f"optimizer stage failed manifest or output-snapshot verification: {path}")
    _hex(artifact.input_snapshot_id)
    return artifact.output_snapshot_id, artifact.input_snapshot_id


def _origin_dir(store, sid):
    return store / "warm-origins" / _hex(sid)


def sealed_preparation_binding(prep, sc):
    if prep is None:
        return None
    manifest = Path(prep) / "sealed-firmware.json"
    if not manifest.is_file():
        return None
    from ..formats.sealed_firmware import MANIFEST_SCHEMA

    doc = _read(manifest)
    digest = _prepared(prep, strict=True)
    if (doc.get("schema") != MANIFEST_SCHEMA or doc["identities"]["cache"] != digest
            or digest != "sha256:" + sha256_sparse(sc)
            or doc["coverage"]["complete"] is not True
            or doc["contract"]["jit_fallback"] is not False
            or doc["contract"]["user_verified_immutable_firmware"] is not True):
        raise ValueError(f"sealed coverage manifest does not bind the imported capture: {manifest}")
    mode = doc["contract"].get("sealed_runtime")
    if mode not in ("legacy", "icount"):
        raise ValueError(f"unknown sealed firmware mode: {mode}")
    return {"sc_sha256": digest, "sealed_mode": "icount" if mode == "icount" else "1"}


def _cache_digest(path):
    return "sha256:" + sha256_sparse(path)


def published_sealed_binding(snapshot, digest=None, *, deployed_cache=None, read_digest=_cache_digest):
    """Check the portable mode declaration against the bytes used by this consumer."""
    snapshot = Path(snapshot)
    sidecar = snapshot / SIDECAR
    if not sidecar.is_file():
        return None
    metadata = sidecar.read_bytes()
    doc = json.loads(metadata)
    if not isinstance(doc, dict):
        raise ValueError(f"invalid published cache metadata: {sidecar}")
    if "x_sealed_mode" not in doc:
        return None
    mode = doc["x_sealed_mode"]
    if mode not in ("icount", "1"):
        raise ValueError(f"unknown published sealed mode: {sidecar}")
    if digest is None:
        digest = read_digest(deployed_cache or snapshot / "cache.sc")
    known = {"cache.sc": _hex(digest), SIDECAR: hashlib.sha256(metadata).hexdigest()}
    if verify_manifest(snapshot, known=known):
        raise ValueError(f"sealed mode does not bind the published cache: {sidecar}")
    return {"sc_sha256": digest, "sealed_mode": mode}


def captured_sealed_mode(snapshot, digest=None, *, deployed_cache=None, read_digest=_cache_digest):
    """Return the verified replay mode of an imported snapshot or published cache."""
    snapshot = Path(snapshot).resolve()
    if snapshot.name == "cache.sc" and snapshot.is_file():
        snapshot = snapshot.parent
    path = None
    if snapshot.parent.name == "snapshots" and re.fullmatch(r"[0-9a-f]{64}", snapshot.name):
        sid = "sha256:" + snapshot.name
        path = _origin_dir(snapshot.parent.parent, sid) / "sealed" / "capture.json"
    if path is None or not path.is_file():
        binding = published_sealed_binding(snapshot, digest, deployed_cache=deployed_cache,
                                           read_digest=read_digest)
        return binding["sealed_mode"] if binding is not None else None
    doc = _read(path)
    if digest is None:
        digest = read_digest(deployed_cache or snapshot / "cache.sc")
    if (not isinstance(doc, dict) or doc.get("snapshot_id") != sid or doc.get("sc_sha256") != digest
            or doc.get("sealed_mode") not in ("1", "icount")):
        raise ValueError(f"sealed capture binding changed: {path}")
    return doc["sealed_mode"]


def compiled_sealed_fields(snapshot, output_cache):
    """Carry the verified source replay contract into the published artifact."""
    source = getattr(snapshot, "path", None)
    mode = captured_sealed_mode(source) if source else None
    if mode is None:
        return {}
    from ..run.profile_run import ProfileRunError, target_sealed_mode

    try:
        actual = target_sealed_mode(output_cache)
    except ProfileRunError as exc:
        raise ValueError(str(exc)) from exc
    if actual != mode:
        raise ValueError("compiled cache records disagree with the sealed source mode")
    return {"x_sealed_mode": mode}


def record_import(snapshot, sc, prep, *, sealed_binding=None):
    """Write local evidence outside the immutable snapshot and its file manifest."""
    snapshot, sc = Path(snapshot), Path(sc)
    sid = _read(snapshot / "snapshot.json")["snapshot_id"]
    root = _origin_dir(snapshot.parent.parent, sid)
    stored_digest = None
    if sealed_binding is not None:
        stored_digest = "sha256:" + sha256_sparse(snapshot / "cache.sc")
        if stored_digest != sealed_binding["sc_sha256"]:
            raise ValueError("sealed cache changed while copying it into the store")
        _write_binding(root / "sealed", "capture.json", {"snapshot_id": sid, **sealed_binding})
    if (sc.parent / SIDECAR).is_file() and sc.name == "cache.sc":
        if not (sc.parent / MANIFEST).is_file():
            return
        try:
            child, parent = _stage(sc.parent)
        except (ArtifactError, KeyError, ValueError):
            # A raw/unpublished input can still be imported for experimentation.
            return
        if child != sid or parent == child:
            return
        name, fields = _hex(parent) + ".json", {"parent": parent}
    else:
        digest = _prepared(prep)
        if digest is None or digest != (stored_digest or "sha256:" + sha256_sparse(snapshot / "cache.sc")):
            return
        name, fields = "capture.json", {"sc_sha256": digest}

    _write_binding(root, name, {"snapshot_id": sid, **fields})


def _write_binding(root, name, binding):
    root.mkdir(parents=True, exist_ok=True)
    # Identical imports may finish concurrently. A reader sees one whole binding.
    with tempfile.NamedTemporaryFile("w", dir=root, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(binding, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, root / name)
    finally:
        tmp.unlink(missing_ok=True)


def ordinary_warm(input_path, *, baseline=None, prep=None, stages=()):
    """Return a reachable, capture-bound store snapshot or None when unproved.

    Each traversed edge connects a packaged artifact's input and output
    SnapshotIds. A caller can supply missing cross-store or historical edges.
    """
    input_path = Path(input_path).resolve()
    if not (input_path / "snapshot.json").is_file():
        return None
    sid = _read(input_path / "snapshot.json")["snapshot_id"]
    baseline = Path(baseline).resolve() if baseline is not None else None
    roots = {input_path.parent.parent}
    if baseline is not None:
        roots.add(baseline.parent.parent)
    expected_capture = _prepared(prep, strict=bool(baseline or stages))
    supplied = {}
    for stage in stages:
        child, parent = _stage(Path(stage))
        supplied.setdefault(child, set()).add(parent)

    pending, seen, found = [sid], set(), {}
    while pending:
        child = pending.pop()
        if child in seen:
            continue
        seen.add(child)
        child_hex = _hex(child)
        candidates = [baseline] if baseline else [root / "snapshots" / child_hex for root in roots]
        for candidate in candidates:
            meta = candidate / "snapshot.json"
            if not meta.is_file() or _read(meta)["snapshot_id"] != child:
                continue
            origin = _origin_dir(candidate.parent.parent, child) / "capture.json"
            digests = {expected_capture}
            if expected_capture is None and origin.is_file():
                doc = _read(origin)
                if doc["snapshot_id"] != child:
                    raise ValueError(f"capture binding changed: {origin}")
                digests.add(doc["sc_sha256"])
            digests.discard(None)
            if digests:
                digest = "sha256:" + sha256_sparse(candidate / "cache.sc")
                if digest in digests:
                    if canonical_snapshot_id(candidate / "cache.sc") != child:
                        raise ValueError("ordinary warm cache snapshot ID disagrees with its recorded capture")
                    found[(child, digest)] = WarmBaseline(candidate, child, digest)
        parents = set(supplied.get(child, ()))
        for root in roots:
            for path in _origin_dir(root, child).glob("*.json"):
                if path.name != "capture.json":
                    record = _read(path)
                    if record["snapshot_id"] != child or path.stem != _hex(record["parent"]):
                        raise ValueError(f"stage binding changed: {path}")
                    parents.add(record["parent"])
        pending.extend(sorted(parents))
    # Independent original captures can converge on the same emitted snapshot.
    # Only the caller can distinguish the intended control in that situation.
    return next(iter(found.values())) if len(found) == 1 else None
