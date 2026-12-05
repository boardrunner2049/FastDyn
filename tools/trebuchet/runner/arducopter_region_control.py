"""Measure private region routing on the same published O4 artifact in six paired blocks."""

import argparse
import os
from pathlib import Path
from types import SimpleNamespace

from arducopter_bench import config_inputs, read, sha
from arducopter_stages import summarize
from arducopter_task_sample import run
from arducopter_training import verify_restore, write_json
from scopt.formats.sc_records import sha256_sparse


def qualify(case, disabled, published):
    result = read(case / "result.json")
    stats = read(case / "regions.json")
    verify_restore(case / "restore.json", immutable_firmware=True)
    if not (
        result["valid"]
        and result["max_item"] == 5
        and result["exit"] == 0
        and stats["mode"] == "safe"
        and stats["loaded"]
        and stats["regions_loaded"] > 0
        and stats["artifact_id8"] == published
        and stats["experiment"]["no_regions"] == disabled
        and stats["try_region_calls"] > 0
        and (stats["region_entries"] == 0) == disabled
        and (stats["region_activations"] == 0) == disabled
    ):
        raise ValueError(f"private-region diagnostic did not qualify: {case}")
    return {key: read(case / f"{key}.json") for key in ("result", "regions", "restore")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (
        "training",
        "debug",
        "envlayout",
        "enabled-diagnostic",
        "disabled-diagnostic",
        "output",
    ):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--observer-cpu", type=int, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[3]
    training = args.training.resolve(strict=True)
    config = training / "warm.toml"
    doc, image, contract = config_inputs(config, repo)
    receipt = read(training / "optimization.json")
    if (
        sha(image) != sha(args.debug)
        or read(args.envlayout)["exe_sha256"] != "sha256:" + contract["qemu_sha256"]
    ):
        raise ValueError("firmware or emulator layout does not match training")
    routed, public = "routed", "public"
    orders = [
        (a, routed if a == public else public)
        for a in (public, routed, routed, public, public, routed)
    ]
    aid = receipt["artifact_id"]
    artifact = Path(receipt["artifact_dir"])
    runtime_id = read(artifact / "cache.sc.scopt.json")["x_firmware_artifact_id8"]
    diagnostics = {
        a: qualify(p, a == public, runtime_id)
        for a, p in (
            (routed, args.enabled_diagnostic),
            (public, args.disabled_diagnostic),
        )
    }
    if (
        diagnostics[routed]["regions"]["regions_loaded"]
        != diagnostics[public]["regions"]["regions_loaded"]
    ):
        raise ValueError("diagnostics loaded different region sets")
    cpus = sorted(os.sched_getaffinity(0))
    arms = (public, routed)
    fingerprint = sha256_sparse(artifact / "cache.sc")
    mode = "open"
    plan = {
        "blocks": len(orders),
        "orders": [list(o) for o in orders],
        "reference": public,
        "modes": {a: mode for a in arms},
        "affinity": cpus,
        "observer_cpu": args.observer_cpu,
        "configuration": str(config),
        "config_sha256": sha(config),
        "envlayout_sha256": sha(args.envlayout),
        "guest_sha256": {a: sha(image) for a in arms},
        "qemu_sha256_by_arm": {a: contract["qemu_sha256"] for a in arms},
        "plugin_sha256": contract["plugin_sha256"],
        "artifact": aid,
        "cache_sha256": fingerprint,
        "private_regions_disabled": {a: a == public for a in arms},
    }
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if (output / "plan.json").exists() and read(output / "plan.json") != plan:
        raise ValueError("output already contains a different experiment")
    write_json(output / "plan.json", plan)
    write_json(output / "diagnostics.json", diagnostics)
    for b, order in enumerate(orders, 1):
        seed = 9341 + 101 * (b - 1)
        step = (3500, 7000)[(b - 1) % 2]
        for arm in order:
            disabled = arm == public
            case = output / f"b{b}-{arm}"
            if not (case / "observation.json").exists():
                run(
                    SimpleNamespace(
                        mode=mode,
                        repo=repo,
                        training=training,
                        debug=args.debug,
                        envlayout=args.envlayout,
                        observer_cpu=args.observer_cpu,
                        step_ns=step,
                        seed=seed,
                        no_private_regions=disabled,
                        direct_bl="off",
                        diagnostic=False,
                        helper_spec=None,
                        coverage=None,
                        trace=None,
                        work=Path(doc["Memory"]["main"]["memory_file"]).parent / "work",
                        output=case,
                    )
                )
            obs, result = (read(case / f"{n}.json") for n in ("observation", "result"))
            if not (
                result["valid"]
                and result["max_item"] == 5
                and result["exit"] == 0
                and obs["artifact"] == aid
                and obs["cache_sha256"] == fingerprint
                and obs["private_regions_disabled"] == disabled
                and obs["contract"] == contract
                and obs["guest_sha256"] == plan["guest_sha256"][arm]
                and obs["cpu_affinity"] == cpus
                and obs["observer_cpu"] == args.observer_cpu
                and obs["seed"] == seed
                and obs["step_ns"] == step
                and not (case / "regions.json").exists()
            ):
                raise ValueError(f"inconsistent timed flight: {case}")
            verify_restore(case / "restore.json", immutable_firmware=True)
            print(f"block {b} completed {arm}", flush=True)
    write_json(
        output / "summary.json", summarize(output, arms, len(orders), reference=public)
    )


if __name__ == "__main__":
    main()
