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
from scopt.decode.symbols import load_elf
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import read_scm
from scopt.importer.import_cache import import_snapshot, open_compiler_snapshot
from scopt.helper_spec import HELPER_SPEC_ENV, resolve_helper_spec
from scopt.lookup_state_reuse import lookup_state_functions
from scopt.run.helper_pgo import _COUNTER_MAGIC, _diagnostic_cache
from scopt.run.restore_stats import check_immutable_firmware, restore_environment

from arducopter_mission import flight, qmp
import arducopter_sealed as sealed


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


def trained_helper_spec_env(receipt, requested=None):
    """Check the offline selection and replay with the generic translator."""
    setting = receipt.get("o4", {}).get("helper_spec")
    enabled = setting["enabled"] if setting is not None else False
    if setting and setting.get("captured_enabled"):
        raise ValueError("this cache requires a legacy capture-time helper selector")
    if type(enabled) is not bool or (requested is not None and requested != enabled):
        raise ValueError("helper specialization does not match the trained cache")
    return {HELPER_SPEC_ENV: "off", "QEMU_TB_DIRECT_BL": "off"}


@contextmanager
def instrument(*, clean_sealed_producer=False, **settings):
    # Capture, profiling and replay modes are phase-specific. QEMU and plugin
    # placement belong to the whole campaign, from cold capture through replay.
    saved = {k: v for k, v in os.environ.items() if k.startswith("QEMU_SC_") or
             (clean_sealed_producer and k.startswith("QEMU_SCOPT_SEALED_"))}
    for key in saved:
        if key not in ("QEMU_SC_NEAR_HELPERS", "QEMU_SC_STABLE_PLUGIN_LAYOUT"):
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


def train(config, repo, work, output, runtime_source, immutable_firmware=True, sealed_producer=None,
          helper_spec=None, lookup_state_reuse=False, lookup_ram_returns=False, chain_multi_bl=False, chain_ram_bl=False,
          chain_memory_bl=False, preserve_memory_bl_layout=False, relocate_packed_bl=False, chain_direct_b=False, chain_page_fallthrough=False,
          chain_conditional_b=False, chain_fp_bl=False, chain_spill_bl=False, fold_helper_tails=False,
          lookup_multi_ram_returns=False, group_stack_loads=False, chain_pure_static=False):
    config, repo, work, output, runtime_source = (
        p.resolve() for p in (config, repo, work, output, runtime_source))
    source = config.read_text()
    cfg = tomllib.loads(source)
    cpu, = cfg["CPU"]["cpu0"]
    machine = cfg["Machine"]
    if sealed_producer and not immutable_firmware:
        raise ValueError("sealed icount requires immutable firmware")
    if ("supercache" in machine and not sealed_producer) or source.count("[Machine]") != 1:
        raise ValueError("supply the uncached mission TOML with a single [Machine] table")
    qemu = Path(machine["qemu_path"]).resolve(strict=True)
    if lookup_state_reuse or lookup_ram_returns or lookup_multi_ram_returns:
        lookup_state_functions(load_elf(qemu))
    specialization = resolve_helper_spec(helper_spec, is_o4=True, qemu=qemu)
    plugin = Path(cpu["plugin_library"]).resolve(strict=True)
    elf = Path(cpu["binary"])
    elf = (repo / elf).resolve(strict=True)
    output.mkdir(parents=True, exist_ok=False)
    prep = output / "prep"
    evidence = prep / "work/virtuals"
    evidence.mkdir(parents=True)
    cache = output / "active.sc"
    config = output / "warm.toml"
    config.write_text(sealed.staged_config(source, cache))
    shutil.copyfile(config, prep / "run.toml")
    sidecar = cache.with_suffix(".sc.fastdyn.json")
    capture_env = {}
    if sealed_producer:
        staged_manifest, capture_env = sealed_producer.prepare(config, qemu, elf, plugin)
        sealed_producer.layer("seed", cache)
        write_json(sidecar, staged_manifest)

    def run(label, callback=None, *, strict=False, **env):
        phase_env = env if strict else capture_env | env
        with instrument(clean_sealed_producer=bool(sealed_producer), **(phase_env | specialization.env)):
            result = flight(config, repo, work, output / label, at_landing=callback)
        if not result["valid"]:
            raise ValueError(f"{label} did not complete the AUTO mission")

    cold, warm = output / "cold.scm", output / "warm.scm"
    run("cold", QEMU_SC_CAPTURE=cold)
    run("warm", lambda _pid, _qmp: model_evidence(work, evidence, json.loads(sidecar.read_bytes())),
        QEMU_SC_CAPTURE=warm, QEMU_SC_RESTORE_STATS=output / "warm/restore.json")
    verify_restore(output / "warm/restore.json")
    if sealed_producer:
        cold, warm = sealed_producer.extract_capture(cache, cold, warm, output)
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
    if sealed_producer and (len(imported.join.captures) != 2 or
                            imported.join.histogram() != {"bound": header.record_count}):
        raise ValueError("expected both rebound SCMs to bind every public hot record before profiling")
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
    spec_args = [] if helper_spec is None else ["--helper-spec" if helper_spec else "--no-helper-spec"]
    if lookup_state_reuse:
        spec_args.append("--lookup-state-reuse")
    if chain_pure_static:
        spec_args.append("--chain-pure-static")
    if chain_multi_bl:
        spec_args.append("--chain-multi-bl")
    if relocate_packed_bl:
        spec_args.append("--relocate-packed-bl")
    if lookup_ram_returns:
        spec_args.append("--lookup-ram-returns")
    if lookup_multi_ram_returns:
        spec_args.append("--lookup-multi-ram-returns")
    if group_stack_loads:
        spec_args.append("--group-stack-loads")
    if chain_ram_bl:
        spec_args.append("--chain-ram-bl")
    if chain_memory_bl:
        spec_args.append("--chain-memory-bl")
    if preserve_memory_bl_layout:
        spec_args.append("--preserve-memory-bl-layout")
    if chain_direct_b:
        spec_args.append("--chain-direct-b")
    if chain_page_fallthrough:
        spec_args.append("--chain-page-fallthrough")
    if chain_conditional_b:
        spec_args.append("--chain-conditional-b")
    if fold_helper_tails:
        spec_args.append("--fold-helper-tails")
    if chain_spill_bl:
        spec_args.append("--chain-spill-bl")
    if chain_fp_bl:
        spec_args.append("--chain-fp-bl")
    with receipt.open("w") as stream:
        subprocess.run([sys.executable, "-m", "scopt", "optimize", snapshot_dir, "-O4",
                        "--o4-runtime", "irq", "--semantic-exe", exe, "--v7-exe", exe,
                        "--runtime-identity", runtime_file, "--profile", profile, "--helper-site-profile", helpers,
                        "--prep", prep, "--elf", elf, "--store", output / "optimized", *spec_args, "--json"],
                       check=True, stdout=stream, env=os.environ | specialization.env)
    result = json.loads(receipt.read_bytes())
    if result.get("status") != "published" or result.get("downgraded"):
        raise RuntimeError(f"O4 publication failed: {result.get('reason')}")
    trained_helper_spec_env(result, specialization.enabled)
    artifact = Path(result["artifact_dir"])
    if sealed_producer:
        hot_artifact = artifact
        artifact = output / "sealed"
        artifact.mkdir()
        sealed_producer.layer("compose", artifact / "cache.sc", hot_artifact / "cache.sc")
        shutil.copyfile(ordinary_manifest, artifact / "cache.sc.fastdyn.json")
    try:
        copy_cache(artifact / "cache.sc", cache)
        restore = output / "optimized-flight/restore.json"
        env = restore_environment(restore, immutable_firmware=immutable_firmware)
        if sealed_producer:
            stats = output / "optimized-flight/regions.json"
            semantic_stats = output / "optimized-flight/semantic.json"
            env.update(QEMU_SC_SEALED="icount", QEMU_SC_V7_STATS=stats, QEMU_SC_V6_STATS=semantic_stats)
        run("optimized-flight", strict=bool(sealed_producer), **env)
        verify_restore(restore, immutable_firmware=immutable_firmware)
        if sealed_producer:
            sealed.verify_qualification(result, json.loads(stats.read_bytes()), json.loads(semantic_stats.read_bytes()))
            write_json(artifact / "qualification.json", {
                "schema": "trebuchet.arducopter-sealed-icount/1",
                "cache": sealed.sha256_file(artifact / "cache.sc"),
                "producer_coverage": sealed.sha256_file(sealed_producer.coverage),
                "config": sealed.sha256_file(config),
                "hot_artifact": result["artifact_id"], "optimization": str(receipt),
                "mission": str(restore.parent / "result.json"),
                "restore": str(restore), "runtime": str(stats),
            })
    finally:
        copy_cache(ordinary, cache)
        shutil.copyfile(ordinary_manifest, sidecar)
    return artifact


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "repo", "work", "output", "runtime-source"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--verify-guest-code", dest="immutable_firmware", action="store_false",
                        help="Hash live guest instructions when restoring the optimized cache.")
    parser.add_argument("--helper-spec", action=argparse.BooleanOptionalAction, default=None,
                        help="Let SCOPT specialize proven helper calls in the published cache (O4 default with a linked catalog).")
    parser.add_argument("--lookup-state-reuse", action="store_true",
                        help="Let scopt reuse proven ARM translation state at next-TB lookups.")
    parser.add_argument("--chain-pure-static", action="store_true",
                        help="chain proved off-page integer branches and fallthroughs")
    parser.add_argument("--chain-multi-bl", action="store_true",
                        help="Let scopt chain proven direct Thumb calls at the end of multi-instruction TBs.")
    parser.add_argument("--relocate-packed-bl", action="store_true",
                        help="Enable direct calls for packed multi-instruction TBs by moving their source.")
    parser.add_argument("--group-stack-loads", action="store_true",
                        help="reuse one checked TLB entry across consecutive RAM stack-return loads")
    parser.add_argument("--lookup-multi-ram-returns", action="store_true",
                        help="specialize memory-hit lookups for verified multi-register stack returns")
    parser.add_argument("--lookup-ram-returns", action="store_true",
                        help="Reuse the ARM translation context on proved RAM stack returns.")
    parser.add_argument("--chain-ram-bl", action="store_true",
                        help="Let scopt chain proven RAM-load paths before direct Thumb calls.")
    parser.add_argument("--preserve-memory-bl-layout", action="store_true",
                        help="Use the local literal pool to preserve packed memory-BL caller addresses.")
    parser.add_argument("--chain-memory-bl", action="store_true",
                        help="Chain direct calls after guest memory operations with a verified runtime contract.")
    parser.add_argument("--fold-helper-tails", action="store_true",
                        help="Fold captured helper calls through proven jump-only wrappers.")
    parser.add_argument("--chain-spill-bl", action="store_true",
                        help="Extend memory or FP call chaining across verified native TCG spills.")
    parser.add_argument("--chain-fp-bl", action="store_true",
                        help="Chain direct Thumb calls after audited scalar FP helpers.")
    parser.add_argument("--chain-conditional-b", action="store_true",
                        help="Chain proved taken conditional Thumb exits across guest pages.")
    parser.add_argument("--chain-page-fallthrough", action="store_true",
                        help="Chain proved sequential Thumb exits across guest pages.")
    parser.add_argument("--chain-direct-b", action="store_true",
                        help="Chain unconditional off-page Thumb branches on a reviewed Cortex-M4 runtime.")
    sealed.add_arguments(parser)
    args = parser.parse_args(argv)
    producer = sealed.arguments(parser, args)
    print(train(args.config, args.repo, args.work, args.output, args.runtime_source,
                immutable_firmware=args.immutable_firmware, sealed_producer=producer, helper_spec=args.helper_spec,
                lookup_state_reuse=args.lookup_state_reuse, lookup_ram_returns=args.lookup_ram_returns,
                lookup_multi_ram_returns=args.lookup_multi_ram_returns, group_stack_loads=args.group_stack_loads,
                chain_multi_bl=args.chain_multi_bl, chain_pure_static=args.chain_pure_static,
                chain_ram_bl=args.chain_ram_bl, chain_memory_bl=args.chain_memory_bl,
                preserve_memory_bl_layout=args.preserve_memory_bl_layout,
                relocate_packed_bl=args.relocate_packed_bl, chain_direct_b=args.chain_direct_b,
                chain_page_fallthrough=args.chain_page_fallthrough, chain_conditional_b=args.chain_conditional_b,
                chain_fp_bl=args.chain_fp_bl, chain_spill_bl=args.chain_spill_bl,
                fold_helper_tails=args.fold_helper_tails))


if __name__ == "__main__":
    main()
