"""Declare and prove the replay used for a JIT-capable warm-cache comparison."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from ..formats.sc_records import (
    HEADER_SIZE, RECORD_SIZE, SC_CODE_OFFSET, ScHeader, ScRecord, data_extents, read_sc,
)
from ..formats.supercache import checked_cache_end

MODE_ENV = {
    "direct_bl": "QEMU_TB_DIRECT_BL", "helper_spec": "QEMU_TCG_HELPER_SPECIALIZE",
    "immutable_firmware": "QEMU_SC_IMMUTABLE_FIRMWARE", "trusted": "QEMU_SC_TRUSTED",
    "sealed": "QEMU_SC_SEALED", "stable_plugin_layout": "QEMU_SC_STABLE_PLUGIN_LAYOUT",
}


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _header(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(HEADER_SIZE)
    _require(len(raw) == HEADER_SIZE, f"truncated SuperCache header: {path}")
    header = ScHeader.from_bytes(raw)
    _require(not header.problems(), f"invalid SuperCache header: {path}")
    return header


def replay_environment(contract, extra=None):
    modes = contract["modes"]
    _require(set(modes) == set(MODE_ENV) and all(type(v) is bool for v in modes.values())
             and not modes["sealed"], "invalid ordinary replay modes")
    env = dict(extra or {})
    for key, variable in MODE_ENV.items():
        value = ("on" if modes[key] else "off") if key == "helper_spec" else (
            ("on" if key == "direct_bl" else "1") if modes[key] else None)
        if variable in env and env[variable] != value:
            raise ValueError(f"launch setting conflicts with measured {variable}")
        env[variable] = value
    return env


def observed_modes(env):
    modes = {key: variable in env for key, variable in MODE_ENV.items()}
    for key, enabled in (("direct_bl", "on"), ("helper_spec", "on"),
                         ("stable_plugin_layout", "1")):
        modes[key] = env.get(MODE_ENV[key]) == enabled
    return modes


def load_replay(path):
    path = Path(path).resolve(strict=True)
    doc = json.loads(path.read_text())
    _require(doc.get("schema") == "scopt.ordinary_replay/1" and isinstance(doc.get("artifacts"), dict),
             "invalid ordinary replay declaration")
    return {digest: {**row, "source": str((path.parent / row["source"]).resolve(strict=True))}
            for digest, row in doc["artifacts"].items()}


def bind_replay(artifact, digest, declaration):
    """Bind capture settings to the deployed runtime, firmware, plugin and exact cache."""
    from .launcher import file_sha256
    from ..formats.bundle_v1 import read_bundle, read_runtime_identity

    _require(not artifact.get("restore_hints"), "restore hints require the strict replay protocol")
    _require(declaration is not None, f"ordinary replay declaration missing for {digest}")
    _require(set(declaration) == {"source", "immutable_firmware", "trusted"} and
             all(type(declaration[k]) is bool for k in ("immutable_firmware", "trusted")),
             "ordinary replay requires explicit immutable_firmware and trusted booleans")
    source = Path(declaration["source"]).resolve(strict=True)
    capture = json.loads(source.read_text())
    bundle = read_bundle(artifact["bundle"])
    runtime = read_runtime_identity(artifact["runtime_identity"])
    qemu, plugin, image = runtime["qemu_sha256"], runtime["plugin_sha256"], bundle["image_hash"]
    header = _header(artifact["sc"])
    _require(all((qemu, plugin, image)) and header.record_count > 0
             and header.runtime_signature == int(runtime["runtime_signature"], 0),
             "ordinary replay requires a nonempty cache with exact runtime and bundle identity")
    modes = {name: declaration[name] for name in ("immutable_firmware", "trusted")}
    if capture.get("schema") == "fastdyn.compiled-launch/1":
        argv = capture["argv"]
        kernel = argv[argv.index("-kernel") + 1]
        plugin_arg = argv[argv.index("--plugin") + 1].split(",", 1)[0]
        accel = argv[argv.index("-accel") + 1]
        cache = next((v.removeprefix("supercache=") for v in accel.split(",")
                      if v.startswith("supercache=")), None)
        cwd = Path(capture["cwd"])
        _require(cache and _header(cwd / cache).runtime_signature == header.runtime_signature
                 and [file_sha256(cwd / p) for p in (argv[0], plugin_arg, kernel)] == [qemu, plugin, image],
                 "compiled launch has a different capture signature, QEMU, plugin or firmware")
        kind = "compiled_launch"
        captured = observed_modes(capture["env_set"])
        for key in ("direct_bl", "helper_spec", "sealed", "stable_plugin_layout"):
            modes[key] = captured[key]
        _require("QEMU_TB_DIRECT_BL" not in capture["env_set"]
                 or capture["env_set"]["QEMU_TB_DIRECT_BL"] in ("on", "off"),
                 "unknown captured direct-BL mode")
        _require(capture["env_set"].get("QEMU_TCG_HELPER_SPECIALIZE", "off") in ("on", "off"),
                 "unknown captured helper specialization mode")
        sidecar = json.loads(Path(artifact["sc"] + ".scopt.json").read_text())
        _require(sidecar.get("x_helper_spec", False) is modes["helper_spec"]
                 and sidecar.get("bundle_id") == bundle["bundle_id"]
                 and sidecar.get("runtime_identity_id") == runtime["runtime_identity_id"],
                 "compiled capture disagrees with artifact sidecar")
    else:
        kind = "ordinary_capture"
        _require(capture.get("cache_sha256") == digest.removeprefix("sha256:")
                 and [capture.get(k) for k in ("qemu_sha256", "plugin_sha256", "elf_sha256")]
                 == [v.removeprefix("sha256:") for v in (qemu, plugin, image)],
                 "ordinary capture differs from cache, QEMU, plugin or firmware")
        _require(capture.get("immutable") is modes["immutable_firmware"] and not modes["trusted"],
                 "ordinary capture disagrees with restore policy")
        modes.update(direct_bl=capture.get("direct_bl"), helper_spec=capture.get("helper_specialization"),
                     sealed=capture.get("sealed"), stable_plugin_layout=capture.get("stable_plugin_layout", False))
    result = {"schema": "scopt.ordinary_arm/1", "source": str(source),
              "source_kind": kind, "source_sha256": file_sha256(source), "cache_sha256": digest, "modes": modes,
              "runtime_signature": runtime["runtime_signature"], "bundle_id": bundle["bundle_id"],
              "qemu_sha256": qemu, "plugin_sha256": plugin, "image_hash": image}
    replay_environment(result)
    return result


def verify_binding(artifact, digest, contract):
    declaration = {"source": contract["source"], **{key: contract["modes"][key]
                    for key in ("immutable_firmware", "trusted")}}
    _require(contract == bind_replay(artifact, digest, declaration), "ordinary replay contract changed")


@lru_cache(maxsize=8)
def _starting_arena(path, identity):
    cache = read_sc(path, strict=True)
    return checked_cache_end(cache, trusted_input=False)


def equal_sparse_ranges(left, right, size, ranges):
    """Compare sorted logical intervals, skipping holes shared by both files."""
    covered, index = 0, 0
    for lo, hi in sorted([*data_extents(left, size), *data_extents(right, size)]):
        start = max(covered, lo)
        covered = max(covered, hi)
        if start >= hi:
            continue
        while index < len(ranges) and ranges[index][1] <= start:
            index += 1
        window = index
        while window < len(ranges) and ranges[window][0] < hi:
            begin, end = ranges[window]
            stop = min(hi, end)
            for off in range(max(start, begin), stop, 1 << 20):
                count = min(stop - off, 1 << 20)
                block = os.pread(left, count, off)
                if len(block) != count or block != os.pread(right, count, off):
                    return False
            window += 1
    return True


def unchanged_start(source, measured):
    """Allow only valid new TB bodies in unused space and their trailing records.

    Compare every other logical byte of the original cache, including sparse
    holes, private code, semantic payloads, and the original public table.
    """
    source = Path(source)
    before, after = _header(source), _header(measured)
    n, total = before.record_count, after.record_count
    _require(n > 0 and total >= n and before.replace(record_count=total).with_checksum() == after,
             "ordinary cache header changed")
    old_size, size = before.file_size_for(n), after.file_size_for(total)
    stat = source.stat()
    _require(stat.st_size == old_size and Path(measured).stat().st_size == size,
             "ordinary cache has an incomplete or unaccounted record tail")
    high = _starting_arena(source, (stat.st_dev, stat.st_ino, stat.st_size,
                                    stat.st_ctime_ns, stat.st_mtime_ns))
    with source.open("rb") as lhs, Path(measured).open("rb") as rhs:
        right, left = rhs.fileno(), lhs.fileno()
        rhs.seek(old_size)
        ranges = []
        for _ in range(total - n):
            new = ScRecord.from_bytes(rhs.read(RECORD_SIZE))
            _require(new.problem(after.code_size, after.tb_size) is None and new.tb_offset >= high,
                     "invalid appended TB or overlap with the starting cache")
            ranges.append((new.tb_offset, new.tc_offset, new.end_offset))
        immutable = []
        pos = HEADER_SIZE
        for start, code, end in sorted(ranges):
            _require(start >= high, "overlapping appended TBs")
            high = end
            immutable.append((pos, SC_CODE_OFFSET + code))
            pos = SC_CODE_OFFSET + end
        immutable.append((pos, old_size))
        _require(equal_sparse_ranges(left, right, old_size, immutable),
                 "immutable starting cache bytes changed")
        for _, code, end in ranges:
            for off in range(code, end, 1 << 20):
                _require(not any(os.pread(left, min(end - off, 1 << 20), SC_CODE_OFFSET + off)),
                         "appended TB overwrote initialized cache bytes")
    return {"initial_records": n, "record_count_after": total, "appended": total - n}


def trial_proof(path, run, state, contract, counts):
    stats = json.loads((path / "restore-stats.json").read_text())
    modes = contract["modes"]
    initial = counts["initial_records"]
    attempted = stats["all"]["attempted"]
    benchmark = stats["benchmark"]["attempted"]
    checks = stats["guest_hash_checks"]
    verify_guest_bytes = not (modes["immutable_firmware"] or modes["trusted"])
    diff = run["env_diff"]
    set_modes = observed_modes(diff["set"])
    for key, variable in MODE_ENV.items():
        _require((variable not in diff["set"] or set_modes[key] is modes[key])
                 and (variable not in diff["unset"] or not modes[key]),
                 f"recorded launch environment differs for {variable}")
    _require(run.get("replay_modes") == modes and run["qemu_sha256"] == contract["qemu_sha256"]
             and stats["schema"] == "fastdyn.supercache_restore_stats/1"
             and stats["hint_file_valid"] is False and stats["immutable_firmware"] is modes["immutable_firmware"]
             and type(checks) is int and (checks > 0 if verify_guest_bytes else checks == 0)
             and all(type(i) is int for i in (stats["records_validated"], attempted, benchmark))
             # A TB flush makes the same record eligible for restore again.
             and 0 < benchmark <= attempted
             and stats["records_validated"] == counts["record_count_after"]
             and all(type(v) is int for v in (run["appended"], state["n"], run["proof"]["appended"],
                                              run["proof"]["n"], run["proof"]["record_count_after"]))
             and counts["appended"] == run["appended"] == run["proof"]["appended"]
             and state["n"] == initial == run["proof"]["n"]
             and counts["record_count_after"] == run["proof"]["record_count_after"],
             "ordinary cache restores, replay modes or appended records were not proved")
    return {**counts, "restores_attempted": attempted, "benchmark_restores_attempted": benchmark,
            "guest_hash_checks": checks}
