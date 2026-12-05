"""Run a supplemental six-block comparison of two flight ELFs on the same uncached engine."""

import argparse
import os
from pathlib import Path
from types import SimpleNamespace

from arducopter_bench import config_inputs, read, sha
from arducopter_stages import comparable, summarize
from arducopter_task_sample import run
from arducopter_training import write_json

FIRST_ARMS = ("fastdyn", "firmbolt", "firmbolt", "fastdyn", "fastdyn", "firmbolt")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "rewritten", "debug", "envlayout", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--observer-cpu", type=int, required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[3]
    configs = {"fastdyn": args.baseline.resolve(), "firmbolt": args.rewritten.resolve()}
    inputs = {k: config_inputs(v, repo) for k, v in configs.items()}
    original, rewritten = (inputs[k][1] for k in ("fastdyn", "firmbolt"))
    if sha(original) != sha(args.debug) or sha(original) == sha(rewritten):
        raise ValueError("firmware identity mismatch")
    if comparable(inputs["fastdyn"][2], False) != comparable(
        inputs["firmbolt"][2], False
    ):
        raise ValueError("clock, device, emulator or plugin differs across arms")
    if any("supercache" in cfg[0]["Machine"] for cfg in inputs.values()):
        raise ValueError("both arms must run from uncached JIT")
    cpus = sorted(os.sched_getaffinity(0))
    orders = [(a, "firmbolt" if a == "fastdyn" else "fastdyn") for a in FIRST_ARMS]
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=True)
    plan = {
        "schema": 1,
        "blocks": len(orders),
        "orders": [list(o) for o in orders],
        "configuration": {a: str(p) for a, p in configs.items()},
        "config_sha256": {a: sha(p) for a, p in configs.items()},
        "guest_sha256": {a: sha(v[1]) for a, v in inputs.items()},
        "qemu_sha256": inputs["fastdyn"][2]["qemu_sha256"],
        "qemu_sha256_by_arm": {arm: x[2]["qemu_sha256"] for arm, x in inputs.items()},
        "plugin_sha256": inputs["fastdyn"][2]["plugin_sha256"],
        "envlayout_sha256": sha(args.envlayout),
        "affinity": cpus,
        "observer_cpu": args.observer_cpu,
    }
    if (root / "plan.json").is_file() and read(root / "plan.json") != plan:
        raise ValueError("output already contains a different plan")
    write_json(root / "plan.json", plan)
    for b, order in enumerate(orders, 1):
        for arm in order:
            dest = root / f"b{b}-{arm}"
            seed, step = 9341 + 101 * (b - 1), (3500, 7000)[(b - 1) % 2]
            if not (dest / "observation.json").is_file():
                mem = Path(inputs[arm][0]["Memory"]["main"]["memory_file"])
                run(
                    SimpleNamespace(
                        mode="plain",
                        config=configs[arm],
                        training=None,
                        debug=args.debug,
                        envlayout=args.envlayout,
                        repo=repo,
                        work=mem.parent / "work",
                        output=dest,
                        guest_sha256=plan["guest_sha256"][arm],
                        helper_spec=None,
                        direct_bl="off",
                        coverage=None,
                        trace=None,
                        diagnostic=False,
                        observer_cpu=args.observer_cpu,
                        seed=seed,
                        step_ns=step,
                    )
                )
            obs = read(dest / "observation.json")
            result = read(dest / "result.json")
            if (
                obs["mode"] != "plain"
                or obs["guest_sha256"] != plan["guest_sha256"][arm]
                or obs["cache_sha256"] is not None
                or obs["cpu_affinity"] != cpus
                or obs["observer_cpu"] != args.observer_cpu
                or obs["seed"] != seed
                or obs["step_ns"] != step
                or obs["contract"] != inputs[arm][2]
                or not result["valid"]
                or result["exit"]
                or result["max_item"] != 5
            ):
                raise ValueError(f"invalid guest-only observation in {dest}")
            print(f"block {b} completed {arm}", flush=True)
    write_json(root / "summary.json", summarize(root, list(inputs), len(orders)))


if __name__ == "__main__":
    main()
