"""Train and compile an O4 scopt cache on the Courbet ArduCopter AUTO mission."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tomllib

from elftools.elf.elffile import ELFFile
from scopt.formats.bundle_v1 import (
    admission_facts, extend_runtime_identity, identity_bundle, run_info_fields, runtime_identity,
)
from scopt.formats.envlayout_v1 import find_envlayout
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import read_scm
from scopt.importer.import_cache import import_snapshot, open_compiler_snapshot
from scopt.run.helper_pgo import _COUNTER_MAGIC, _diagnostic_cache
from scopt.run.restore_stats import check_immutable_firmware, restore_environment

from arducopter_mission import flight, qmp


def write_json(path, data):
    path.write_text(json.dumps(data, separators=(",", ":")) + "\n")


def copy_cache(source, target):
    subprocess.run(["cp", "--sparse=always", "--reflink=auto", source, target], check=True)


@contextmanager
def frozen_cache(training, active):
    """Serialize campaigns that share a trained cache and restore its ordinary image on exit."""
    with (training / ".staging.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            copy_cache(training / "ordinary.sc", active)
            shutil.copyfile(training / "ordinary.sc.fastdyn.json", active.with_suffix(".sc.fastdyn.json"))


def verify_restore(path, *, immutable_firmware=False):
    if not path.is_file():
        raise ValueError(f"no warm restore receipt at {path}; check the FastDyn configuration fingerprint")
    stats = json.loads(path.read_bytes())
    if not stats["records_validated"] or not stats["all"]["attempted"]:
        raise ValueError(f"the flight restored no translation records: {path}")
    if immutable_firmware:
        check_immutable_firmware(stats)


def qualified_immutable_firmware(training):
    receipt = training / "optimized-flight/restore.json"
    stats = json.loads(receipt.read_bytes())
    if stats.get("immutable_firmware") is True:
        check_immutable_firmware(stats)
        return True
    return False


@contextmanager
def instrument(**settings):
    # A capture and an exact edge profile use different QEMU execution modes.
    saved = {k: v for k, v in os.environ.items() if k.startswith("QEMU_SC_")}
    for key in saved:
        del os.environ[key]
    os.environ.update({k: str(v) for k, v in settings.items()})
    try:
        yield
    finally:
        for key in settings:
            os.environ.pop(key, None)
        os.environ.update(saved)


def qemu_child(supervisor, executable):
    pending, matches, visited = [supervisor], [], set()
    while pending:
        pid = pending.pop()
        if pid in visited:
            continue
        visited.add(pid)
        proc = Path("/proc", str(pid))
        try:
            if (proc / "exe").resolve(strict=True) == executable:
                matches.append(proc)
            for task in (proc / "task").iterdir():
                pending.extend(map(int, (task / "children").read_text().split()))
        except FileNotFoundError:
            continue
    if len(matches) != 1:
        raise ValueError(f"expected one mission QEMU child, found {len(matches)}")
    return matches[0]


def model_evidence(work, output, manifest):
    # Keep the compiler input prepared by this flight while it still owns the work lock.
    for name in ("modifiers", "virtuals"):
        content = (work / "virtuals" / (name + ".txt")).read_bytes()
        if hashlib.sha256(content).hexdigest() != manifest["inputs"]["content_files"][name]["sha256"]:
            raise ValueError(f"prepared {name} differs from the cache manifest")
        (output / (name + ".txt")).write_bytes(content)


def train(config, repo, work, output, runtime_source, immutable_firmware=True):
    config, repo, work, output, runtime_source = (
        p.resolve() for p in (config, repo, work, output, runtime_source))
    source = config.read_text()
    cfg = tomllib.loads(source)
    cpu, = cfg["CPU"]["cpu0"]
    machine = cfg["Machine"]
    if "supercache" in machine or source.count("[Machine]") != 1:
        raise ValueError("supply the uncached mission TOML with a single [Machine] table")
    qemu = Path(machine["qemu_path"]).resolve(strict=True)
    plugin = Path(cpu["plugin_library"]).resolve(strict=True)
    elf = Path(cpu["binary"])
    elf = (repo / elf).resolve(strict=True)
    output.mkdir(parents=True, exist_ok=False)
    prep = output / "prep"
    evidence = prep / "work/virtuals"
    evidence.mkdir(parents=True)
    cache = output / "active.sc"
    config = output / "warm.toml"
    config.write_text(source.replace("[Machine]", "[Machine]\nsupercache = " +
                                     json.dumps(str(cache)) + "\nsupercache_flat = false"))
    shutil.copyfile(config, prep / "run.toml")
    sidecar = cache.with_suffix(".sc.fastdyn.json")
    def run(label, callback=None, **env):
        with instrument(**env):
            result = flight(config, repo, work, output / label, at_landing=callback)
        if not result["valid"]:
            raise ValueError(f"{label} did not complete the AUTO mission")

    cold, warm = output / "cold.scm", output / "warm.scm"
    run("cold", QEMU_SC_CAPTURE=cold)
    run("warm", lambda _pid, _qmp: model_evidence(work, evidence, json.loads(sidecar.read_bytes())),
        QEMU_SC_CAPTURE=warm, QEMU_SC_RESTORE_STATS=output / "warm/restore.json")
    verify_restore(output / "warm/restore.json")
    ordinary = output / "ordinary.sc"
    ordinary_manifest = ordinary.with_suffix(".sc.fastdyn.json")
    copy_cache(cache, ordinary)
    shutil.copyfile(sidecar, ordinary_manifest)
    manifest = json.loads(ordinary_manifest.read_bytes())
    bundle = identity_bundle(config, ordinary_manifest)
    write_json(output / "bundle.json", bundle)
    header = read_sc(ordinary, strict=True).header
    runtime = runtime_identity(qemu=qemu, plugin=plugin, config_text=config.read_text(),
                               sc_header=header, run_info=run_info_fields(read_scm(warm).run_info),
                               fastdyn_src=runtime_source)
    runtime = extend_runtime_identity(runtime, admission_facts(
        manifest=manifest, qemu_sha256=runtime["qemu_sha256"], envlayout=find_envlayout(runtime["qemu_sha256"]),
        config_text=config.read_text(), virtuals_text=(evidence / "virtuals.txt").read_text(), plugin_path=plugin))
    runtime_file = output / "runtime.json"
    write_json(runtime_file, runtime)
    imported = import_snapshot(sc=str(ordinary), scms=[str(cold), str(warm)],
                               manifest=str(ordinary_manifest), bundle=str(output / "bundle.json"),
                               runtime_identity=str(runtime_file), firmware=str(elf), store=str(output / "store"))
    snapshot_dir = Path(imported.store_dir)
    del imported
    with elf.open("rb") as stream:
        marker, = ELFFile(stream).get_section_by_name(".symtab").get_symbol_by_name("_ZN8ModeAuto3runEv")
        steady_pc = marker["st_value"] & ~1

    profile = output / "steady.json"
    helpers = output / "helper-sites.json"
    try:
        run("edges", QEMU_SC_PROFILE=output / "mission.qprof", QEMU_SC_PROFILE_PHASES=f"steady@{steady_pc:#x}")
        subprocess.run([sys.executable, "-m", "scopt", "profile", "ingest", output / "mission.qprof",
                        "--staged-sc", cache, "--snapshot", snapshot_dir, "--bundle-id", bundle["bundle_id"],
                        "--contract-id", bundle["contract_id"], "--runtime-identity", runtime_file,
                        "--out", profile], check=True)
        snap = open_compiler_snapshot(snapshot_dir)
        sites, address = _diagnostic_cache(snap, output / "diagnostic.sc")
        copy_cache(output / "diagnostic.sc", cache)
        shutil.copyfile(ordinary_manifest, sidecar)

        def count_sites(pid, sock):
            qmp(sock, "stop")
            size = len(_COUNTER_MAGIC) + 8 * len(sites)
            if sites:
                proc = qemu_child(pid, qemu)
                with (proc / "mem").open("rb", buffering=0) as mem:
                    raw = os.pread(mem.fileno(), size, address - len(_COUNTER_MAGIC))
            else:
                raw = _COUNTER_MAGIC
            if len(raw) != size or not raw.startswith(_COUNTER_MAGIC):
                raise ValueError("the mission did not load the matching counted cache")
            for site, (count,) in zip(sites, struct.iter_unpack("<Q", raw[len(_COUNTER_MAGIC):]), strict=True):
                site["count"] = count
            write_json(helpers, {"schema": "scopt.helper-call-profile/1", "snapshot_id": snap.snapshot_id,
                                "scope": "whole_run", "counts": sites, "complete": True})

        run("helpers", count_sites)
    finally:
        copy_cache(ordinary, cache)
        shutil.copyfile(ordinary_manifest, sidecar)
    exe = runtime["qemu_sha256"]
    receipt = output / "optimization.json"
    with receipt.open("w") as stream:
        subprocess.run([sys.executable, "-m", "scopt", "optimize", snapshot_dir, "-O4",
                        "--o4-runtime", "irq", "--semantic-exe", exe, "--v7-exe", exe,
                        "--runtime-identity", runtime_file, "--profile", profile, "--helper-site-profile", helpers,
                        "--prep", prep, "--elf", elf, "--store", output / "optimized", "--json"],
                       check=True, stdout=stream)
    result = json.loads(receipt.read_bytes())
    if result.get("status") != "published" or result.get("downgraded"):
        raise RuntimeError(f"O4 publication failed: {result.get('reason')}")
    artifact = Path(result["artifact_dir"])
    try:
        copy_cache(artifact / "cache.sc", cache)
        restore = output / "optimized-flight/restore.json"
        run("optimized-flight", **restore_environment(restore, immutable_firmware=immutable_firmware))
        verify_restore(restore, immutable_firmware=immutable_firmware)
    finally:
        copy_cache(ordinary, cache)
        shutil.copyfile(ordinary_manifest, sidecar)
    return artifact


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "repo", "work", "output", "runtime-source"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--verify-guest-code", dest="immutable_firmware", action="store_false",
                        help="Hash live guest instructions when restoring the optimized cache.")
    print(train(**vars(parser.parse_args())))
