"""Measure matched FastDyn stages on the Courbet AUTO mission in paired blocks."""
import argparse
from copy import deepcopy
import itertools
import json
import math
import os
from pathlib import Path
from statistics import fmean
from types import SimpleNamespace

from arducopter_bench import config_inputs, read, sha
from arducopter_task_sample import run
from arducopter_training import write_json


def comparable(contract, separate_reference):
    contract = deepcopy(contract)
    # MAVProxy writes mav.parm and telemetry in its cwd. Each guest has its own
    # output directory and the same absolute module path and launch arguments.
    contract["Run"]["processes"]["mavproxy"].pop("cwd")
    if separate_reference:
        contract.pop("qemu_sha256")
    return contract


def summarize(root, labels, blocks, reference="fastdyn"):
    cases = [{k: read(root / f"b{b + 1}-{k}/tasks.json") for k in labels} for b in range(blocks)]
    names = read(root / f"b1-{labels[0]}/observation.json")["names"]
    for b in range(blocks):
        for arm in labels:
            trial = root / f"b{b + 1}-{arm}"
            if read(trial / "observation.json")["names"] != names or not read(trial / "result.json")["valid"]:
                raise ValueError(f"scheduler identity or mission validation failed in {trial}")
    matched = [i for i in range(len(names)) if all(
        case[arm]["tasks"][i]["calls"] and case[arm]["tasks"][i]["active_ns"]
        for case in cases for arm in labels)]
    if not matched:
        raise ValueError("no common measured scheduler callbacks")
    ratios = {arm: [] for arm in labels}
    for case in cases:
        mix = [t["calls"] for t in case[reference]["tasks"]]
        costs = {arm: sum(mix[i] * case[arm]["tasks"][i]["active_ns"] / case[arm]["tasks"][i]["calls"]
                          for i in matched) for arm in labels}
        for arm in labels:
            ratios[arm].append(costs[reference] / costs[arm])
    return {"blocks": blocks, "names": names, "matched": matched, "block_throughput_ratios": ratios,
            "throughput_change_percent": {arm: 100 * math.expm1(fmean(map(math.log, vals)))
                                          for arm, vals in ratios.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "training", "output", "envlayout", "debug"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--rewritten", type=Path, help="uncached FirmBOLT TOML for the rewritten guest cohort")
    parser.add_argument("--reference-envlayout", type=Path, help="architecture layout for the stock FastDyn pin")
    parser.add_argument("--raw-training", type=Path, help="ordinary cache for the stock FastDyn pin")
    parser.add_argument("--observer-cpu", type=int, required=True)
    parser.add_argument("--blocks", type=int, default=6)
    args = parser.parse_args()
    if args.blocks < 2:
        parser.error("at least two paired blocks are required")
    repo = Path(__file__).resolve().parents[3]
    args.output.mkdir(parents=True, exist_ok=True)
    original = args.baseline.resolve(strict=True)
    warm = (args.training / "warm.toml").resolve(strict=True)
    rows = {"fastdyn": ("plain", original)}
    if args.rewritten:
        rows.update(firmbolt=("plain", args.rewritten), full=("open", warm))
    else:
        raw = (args.raw_training / "warm.toml").resolve(strict=True) if args.raw_training else warm
        rows.update(warm=("warm", raw), scopt=("open", warm))
    if args.raw_training and args.rewritten:
        parser.error("--raw-training applies to the original guest cohort")
    configs = {k: config_inputs(p, repo) for k, (_, p) in rows.items()}
    if any(comparable(c, args.reference_envlayout) != comparable(configs["fastdyn"][2], args.reference_envlayout)
           for _, _, c in configs.values()):
        raise ValueError("mission, runtime, clock or plant differs between arms")
    layouts = {k: (args.envlayout if k in ("full", "scopt") else args.reference_envlayout or args.envlayout)
               for k in rows}
    for arm, layout in layouts.items():
        if read(layout)["exe_sha256"] != "sha256:" + configs[arm][2]["qemu_sha256"]:
            raise ValueError(f"engine executable and architecture layout disagree for {arm}")
    baseline_digest = sha(configs["fastdyn"][1])
    if baseline_digest != sha(args.debug):
        raise ValueError("debug ELF must identify the original O0 firmware")
    guest_digests = {k: sha(v[1]) for k, v in configs.items()}
    if args.rewritten:
        if guest_digests["firmbolt"] != guest_digests["full"] or guest_digests["full"] == baseline_digest:
            raise ValueError("the rewritten cohort needs two matching FirmBOLT guests")
    elif set(guest_digests.values()) != {baseline_digest}:
        raise ValueError("the original cohort must use one guest throughout")
    orders = list(itertools.permutations(rows))
    manifest = {"guest_sha256": guest_digests, "blocks": args.blocks, "orders": orders,
                "affinity": sorted(os.sched_getaffinity(0)), "observer_cpu": args.observer_cpu,
                "configuration": {k: str(p.resolve()) for k, (_, p) in rows.items()},
                "config_sha256": {k: sha(p) for k, (_, p) in rows.items()},
                "qemu_sha256": configs["fastdyn"][2]["qemu_sha256"],
                "qemu_sha256_by_arm": {k: v[2]["qemu_sha256"] for k, v in configs.items()},
                "plugin_sha256": configs["fastdyn"][2]["plugin_sha256"]}
    plan = args.output / "plan.json"
    if plan.exists() and read(plan) != json.loads(json.dumps(manifest)):
        raise ValueError("output contains a different campaign")
    write_json(plan, manifest)
    for b in range(args.blocks):
        for arm in orders[b % len(orders)]:
            path = args.output / f"b{b + 1}-{arm}"
            mode, cfg = rows[arm]
            bank = configs[arm][0]["Memory"]["main"]
            seed, step_ns = 9341 + 101 * b, (3500, 7000)[b % 2]
            if (path / "observation.json").is_file():
                saved = read(path / "observation.json")
                if ((saved["mode"], saved["guest_sha256"], saved["step_ns"], saved["seed"], saved["contract"]) !=
                        (mode, guest_digests[arm], step_ns, seed, configs[arm][2]) or
                        saved.get("cpu_affinity") != manifest["affinity"] or saved.get("observer_cpu") != args.observer_cpu
                        or not read(path / "result.json")["valid"]):
                    raise ValueError(f"saved observation differs from the plan in {path}")
                continue
            training = (args.raw_training or args.training) if mode == "warm" else args.training
            stage = SimpleNamespace(mode=mode, config=cfg, training=training if mode != "plain" else None,
                                    debug=args.debug, envlayout=layouts[arm], repo=repo,
                                    work=Path(bank["memory_file"]).parent / "work", output=path,
                                    guest_sha256=guest_digests[arm], helper_spec=None, direct_bl="off",
                                    coverage=None, trace=None, diagnostic=False, observer_cpu=args.observer_cpu,
                                    seed=seed, step_ns=step_ns)
            run(stage)
            print(f"block {b+1} completed {arm}", flush=True)
    write_json(args.output / "summary.json", summarize(args.output, list(rows), args.blocks))


if __name__ == "__main__":
    main()
