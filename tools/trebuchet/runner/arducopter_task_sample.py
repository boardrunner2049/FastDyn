"""Measure one validated ArduCopter flight using a qualified plain, open or sealed arm."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import tempfile

from arducopter_bench import config_inputs, read, sha
from arducopter_mission import flight
from arducopter_tasks import ANCHORS, Observer, build_meter, layout, qemu_layout, symbols
from arducopter_training import copy_cache, frozen_cache, instrument, trained_helper_spec_env, verify_restore, write_json
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.o4 import matches_o4_receipt
from scopt.formats.artifact import verify_manifest
from scopt.formats.sc_records import sha256_sparse
from scopt.formats.sealed_firmware import range_argument, sha256_file
from scopt.run.restore_stats import restore_environment


def check(condition, why):
    if not condition:
        raise ValueError(why)


def cache_input(args, config, image, contract):
    training = args.training.resolve(strict=True)
    if args.mode == "warm":
        check(read(training / "warm/result.json")["valid"], "ordinary warm qualification failed")
        verify_restore(training / "warm/restore.json")
        runtime = read(training / "runtime.json")
        bundle = read(training / "bundle.json")
        check(runtime["qemu_sha256"] == "sha256:" + contract["qemu_sha256"]
              and runtime["plugin_sha256"] == "sha256:" + contract["plugin_sha256"]
              and bundle["image_hash"] == sha256_file(image), "ordinary cache identity mismatch")
        return training / "ordinary.sc", {}, bundle["bundle_id"]
    receipt = read(training / "optimization.json")
    o4 = receipt.get("o4", {})
    check(receipt.get("status") == "published" and not receipt.get("downgraded")
          and matches_o4_receipt(o4, "irq") and o4.get("phase") == "steady"
          and o4.get("pgo_launch") == "--helper-site-profile", "expected published steady helper-profiled IRQ O4")
    artifact = Path(receipt["artifact_dir"])
    check(not verify_manifest(artifact), "invalid scopt artifact manifest")
    runtime = read(artifact / "runtime_identity.json")
    bundle = read(artifact / "bundle.json")
    check(runtime["qemu_sha256"] == "sha256:" + contract["qemu_sha256"]
          and bundle["image_hash"] == sha256_file(image),
          "the published artifact does not match this QEMU or firmware")
    if any(o4.get(name, {}).get("enabled") for name in ("chain_memory_bl", "chain_direct_b", "chain_page_fallthrough", "chain_conditional_b", "chain_fp_bl", "chain_spill_bl")):
        from scopt.formats.bundle_v1 import check_bundle, identity_bundle
        from scopt.run.toml_rewrite import normalized_config_sha256

        check(runtime["plugin_sha256"] == "sha256:" + contract["plugin_sha256"]
              and runtime["normalized_config_sha256"] == normalized_config_sha256(config.read_text()),
              "memory-helper chaining requires the captured board, plugin and configuration")
        check_bundle(bundle, identity_bundle(config, training / "ordinary.sc.fastdyn.json"))
    check(read(training / "optimized-flight/result.json")["valid"], "O4 failed mission qualification")
    source = artifact / "cache.sc"
    mode_env = trained_helper_spec_env(receipt, getattr(args, "helper_spec", None))
    qualification = training / "sealed/qualification.json"
    if args.mode == "sealed" or args.coverage:
        checked = read(qualification)
        check(checked["hot_artifact"] == receipt["artifact_id"] and checked["config"] == sha256_file(config),
              "sealed qualification belongs to different hot code or configuration")
        if args.mode == "sealed":
            source = training / "sealed/cache.sc"
            check(sha256_file(source) == checked["cache"], "sealed artifact changed after qualification")
            mode_env["QEMU_SC_SEALED"] = "icount"
        else:
            coverage = read(args.coverage)
            check(checked["producer_coverage"] == sha256_file(args.coverage)
                  and coverage["coverage"]["complete"] and coverage["identities"]["trace"] == sha256_file(args.trace)
                  and coverage["identities"]["qemu"] == "sha256:" + contract["qemu_sha256"]
                  and coverage["identities"]["firmware"] == sha256_file(image), "incorrect exact-PC coverage for this arm")
            mode_env.update(QEMU_SCOPT_SEALED_RANGES=range_argument(tuple((r["start"], r["end"]) for r in coverage["ranges"])),
                            QEMU_SCOPT_SEALED_TRACE=str(args.trace.resolve()))
    elif qualification.exists():
        raise ValueError("open exact-PC replay requires the producer's --coverage and --trace")
    return source, mode_env, receipt["artifact_id"]


def run(args):
    repo = args.repo.resolve(strict=True)
    output = args.output.resolve()
    config = (args.training / "warm.toml" if args.training else args.config).resolve(strict=True)
    doc, image, contract = config_inputs(config, repo)
    qemu = (repo / doc["Machine"]["qemu_path"]).resolve(strict=True)
    if args.observer_cpu in os.sched_getaffinity(0):
        raise ValueError("pin the flight process away from the observer CPU")
    check(symbols(image, ANCHORS) == symbols(args.debug, ANCHORS), "guest and DWARF scheduler anchors differ")

    env = {"QEMU_TB_DIRECT_BL": args.direct_bl, HELPER_SPEC_ENV: "off"}
    no_regions = getattr(args, "no_private_regions", False)
    if no_regions:
        check(args.mode == "open", "the private-region ablation requires an open V7 cache")
        env["QEMU_SC_V7_EXPERIMENT"] = "no-regions"
    # The original training TOML binds the private RAM, plugin and native executable.
    # The caller supplies the same plugin model work directory and input ports.
    aid = cache_digest = None
    started = datetime.now(timezone.utc).isoformat()
    with ExitStack() as stack:
        if args.mode == "plain":
            digest = getattr(args, "guest_sha256", None) or sha(args.debug)
            check("supercache" not in doc["Machine"] and sha(image) == digest,
                  "uncached guest identity mismatch")
        else:
            training = args.training.resolve(strict=True)
            active = Path(doc["Machine"]["supercache"]).resolve()
            check(active == training / "active.sc", "expected the private training staging cache")
            source, mode_env, aid = cache_input(args, config, image, contract)
            stack.enter_context(frozen_cache(training, active))
            cache_digest = sha256_sparse(source)
            copy_cache(source, active)
            shutil.copyfile(training / "ordinary.sc.fastdyn.json", active.with_suffix(".sc.fastdyn.json"))
            env.update(restore_environment(output / "restore.json", immutable_firmware=args.mode != "warm"))
            env.update(mode_env)
            if args.diagnostic:
                env["QEMU_SC_V7_STATS"] = str(output / "regions.json")
                env["QEMU_SC_V6_STATS"] = str(output / "semantic.json")

        # instrument clears QEMU_SC_*; producer options have their own prefix.
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(("QEMU_SCOPT_", "QEMU_TB_"))}
        stack.callback(os.environ.update, saved)
        stack.enter_context(instrument(**env))
        obs = None
        if not args.diagnostic:
            temp = stack.enter_context(tempfile.TemporaryDirectory())
            meter = Path(temp) / "meter"
            build_meter(meter)
            bank = doc["Memory"]["main"]
            base = int(bank["base_address"], 0) if isinstance(bank["base_address"], str) else bank["base_address"]
            obs = Observer(meter, qemu, qemu_layout(qemu, args.envlayout), Path(bank["memory_file"]),
                           base, layout(args.debug), output / "tasks.json", args.observer_cpu,
                           args.step_ns, args.seed, image)
            stack.callback(obs.reap)
        result = flight(config, repo, args.work, output, on_mark=obs.mark if obs else None)
        check(result["valid"] and result["exit"] == 0 and result["max_item"] == 5, "invalid AUTO mission")
        if args.mode != "plain":
            verify_restore(output / "restore.json", immutable_firmware=args.mode != "warm")
            restored = read(output / "restore.json")
            if args.mode == "warm":
                check(restored.get("guest_hash_checks", 0) > 0, "ordinary warm replay did not verify guest code")
            check((restored.get("direct_bl_links_installed", 0) > 0) == (args.direct_bl == "on"),
                  "unexpected direct-call activation")
            if args.diagnostic:
                stats = read(output / "regions.json")
                check(stats.get("sealed_runtime", "off") == ("icount" if args.mode == "sealed" else "off")
                      and stats["mode"] == "safe", "incorrect diagnostic loader or O4 region mode")
                receipt = read(args.training / "optimization.json")
                if receipt["o4"].get("lowering") == "public-tbs":
                    semantic = read(output / "semantic.json")
                    metadata = read(Path(receipt["artifact_dir"]) / "cache.sc.scopt.json")
                    check(not no_regions and stats["regions_loaded"] == 0, "expected public O4 TBs")
                    if metadata.get("x_ext_artifact_id8"):
                        check(semantic["loaded"] and semantic["artifact_id8"] == metadata["x_ext_artifact_id8"],
                              "incorrect public O4 semantic table")
                else:
                    check(stats["loaded"] and stats["regions_loaded"] > 0, "expected O4 firmware regions")
                check(stats["experiment"]["no_regions"] == no_regions, "unexpected private-region routing")
                if no_regions:
                    check(stats["try_region_calls"] > 0 and stats["region_activations"] == 0
                          and stats["region_entries"] == 0, "the runtime did not suppress private regions")
        if obs:
            tasks = read(output / "tasks.json")
            check(all(t["calls"] == tasks["kept_ticks"] for n, t in zip(obs.names, tasks["tasks"], strict=True) if n.endswith("*")),
                  "unverified fast task invocation count")
            write_json(output / "observation.json", {"names": obs.names, "step_ns": args.step_ns,
                       "seed": args.seed, "mode": args.mode, "direct_bl": args.direct_bl, "artifact": aid,
                       "cache_sha256": cache_digest, "cpu_affinity": sorted(os.sched_getaffinity(0)),
                       "private_regions_disabled": no_regions,
                       "observer_cpu": args.observer_cpu, "started_utc": started,
                       "completed_utc": datetime.now(timezone.utc).isoformat(),
                       "helper_spec": bool(aid and read(args.training / "optimization.json").get("o4", {}).get("helper_spec", {}).get("enabled")),
                       "guest_sha256": sha(image), "contract": contract})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--mode", choices=("plain", "warm", "open", "sealed"), required=True)
    p.add_argument("--guest-sha256", help="expected SHA-256 of an uncached rewritten guest")
    p.add_argument("--direct-bl", choices=("off",), default="off")
    p.add_argument("--helper-spec", action=argparse.BooleanOptionalAction, default=None,
                   help="Require this helper-specialization setting in the trained cache.")
    for name in ("config", "training", "coverage", "trace"):
        p.add_argument("--" + name, type=Path)
    for name in ("repo", "work", "envlayout", "debug", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--observer-cpu", type=int, required=True)
    p.add_argument("--step-ns", type=int, choices=(3500, 7000), default=3500)
    p.add_argument("--seed", type=int, default=9341)
    p.add_argument("--diagnostic", action="store_true", help="record V7 counters separately from timed samples")
    p.add_argument("--no-private-regions", action="store_true", help="replay the same open V7 artifact with private region routing disabled")
    args = p.parse_args()
    if args.mode != "plain" and args.guest_sha256:
        p.error("--guest-sha256 applies to uncached guests")
    if args.mode == "warm" and (args.diagnostic or args.helper_spec):
        p.error("ordinary warm measurements use the plain runtime and guest-code verification")
    if (args.mode == "plain") != bool(args.config) or (args.mode != "plain") != bool(args.training):
        p.error("plain needs --config; open and sealed need --training")
    if bool(args.coverage) != bool(args.trace) or (args.coverage and args.mode != "open"):
        p.error("supply --coverage and --trace together for open exact-PC replay")
    if args.mode == "plain" and (args.direct_bl != "off" or args.diagnostic):
        p.error("plain uses ordinary FastDyn with direct-call optimization disabled")
    if args.mode == "plain" and args.helper_spec:
        p.error("--helper-spec requires a trained cache")
    run(args)


if __name__ == "__main__":
    main()
