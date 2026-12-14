"""Measure all Courbet arms in balanced blocks using complete, validated flights."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import shutil
from statistics import fmean, median
import tomllib

from arducopter_mission import flight
from arducopter_training import (
    copy_cache, frozen_cache, instrument, qualified_immutable_firmware, trained_helper_spec_env, verify_restore, write_json,
)
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.o4 import matches_o4_receipt
from scopt.formats.artifact import verify_manifest
from scopt.run.restore_stats import restore_environment


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def config_inputs(path, repo):
    doc = tomllib.loads(path.read_text())
    cpu, = doc["CPU"]["cpu0"]
    image = (repo / cpu["binary"]).resolve(strict=True)
    contract = {k: doc[k] for k in ("FMU", "Rumoca", "Run")}
    contract["machine"] = {k: doc["Machine"][k] for k in ("icount", "timer_irq_period_ns", "platform")}
    contract["cpu"] = {k: cpu[k] for k in ("cpu", "machine", "init_nsvtor")}
    contract["qemu_sha256"] = sha((repo / doc["Machine"]["qemu_path"]).resolve(strict=True))
    contract["plugin_sha256"] = sha((repo / cpu["plugin_library"]).resolve(strict=True))
    return doc, image, contract


def gain(rows, label, reference, metric):
    pairs = [math.log(block[reference][metric] / block[label][metric]) for block in rows]
    rng = random.Random(20261130)
    draws = sorted(fmean(rng.choices(pairs, k=len(pairs))) for _ in range(10000))
    def pct(log_ratio):
        return 100 * math.expm1(log_ratio)
    return {"speedup_percent": pct(fmean(pairs)),
            "paired_bootstrap_95_percent": [pct(draws[249]), pct(draws[9749])]}


def bench(o0_config, firmware_config, training, repo, work, output, blocks, verify_guest_code=False):
    o0_config, firmware_config, training, repo, work, output = (
        p.resolve() for p in (o0_config, firmware_config, training, repo, work, output))
    if blocks < 2:
        raise ValueError("a paired comparison requires at least two complete blocks")
    receipt = read(training / "optimization.json")
    if receipt.get("status") != "published" or receipt.get("downgraded"):
        raise ValueError("the combined O4 artifact was not published")
    o4 = receipt.get("o4", {})
    if (not matches_o4_receipt(o4, "irq") or o4.get("phase") != "steady"
            or o4.get("pgo_launch") != "--helper-site-profile"):
        raise ValueError("expected the mission-trained O4 IRQ pipeline")
    artifact = Path(receipt["artifact_dir"])
    problems = verify_manifest(artifact)
    if problems:
        raise ValueError(f"optimized cache manifest failed verification: {problems}")
    if not read(training / "optimized-flight/result.json")["valid"]:
        raise ValueError("the deployed O4 cache must complete a qualification flight")
    helper_env = trained_helper_spec_env(receipt)
    immutable = qualified_immutable_firmware(training) and not verify_guest_code
    labels = ("fastdyn-o0", "firmbolt", "warm", "scopt")
    configs = (o0_config, firmware_config, training / "warm.toml", training / "warm.toml")
    inputs = [config_inputs(path, repo) for path in configs]
    if any(contract != inputs[0][2] for _, _, contract in inputs):
        raise ValueError("different FastDyn, plugin, CPU, clock, plant or mission configurations")
    hashes = [sha(image) for _, image, _ in inputs]
    if hashes[0] == hashes[1] or len(set(hashes[1:])) != 1:
        raise ValueError("expected one O0 image and one shared FirmBOLT image")
    if any("supercache" in d["Machine"] for d, _, _ in inputs[:2]):
        raise ValueError("the plain FastDyn and guest-only arms must run with SuperCache off")
    active = Path(inputs[-1][0]["Machine"]["supercache"])
    if not active.resolve().is_relative_to(training) or active == training / "ordinary.sc":
        raise ValueError("expected a private staging cache owned by this training run")
    sources = {"warm": training / "ordinary.sc", "scopt": artifact / "cache.sc"}
    sidecar = training / "ordinary.sc.fastdyn.json"
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    n = len(labels)
    first = (0, 1, 3, 2)
    with frozen_cache(training, active):
        for i in range(blocks):
            sequence = [labels[(j + i) % n] for j in first]
            if i // n % 2:
                sequence.reverse()
            block = {}
            for name in sequence:
                path = output / f"block-{i+1:02d}-{name}"
                env = {HELPER_SPEC_ENV: "off"}
                if name in sources:
                    copy_cache(sources[name], active)
                    shutil.copyfile(sidecar, active.with_suffix(".sc.fastdyn.json"))
                    env = restore_environment(path / "restore.json", immutable_firmware=immutable) | helper_env
                with instrument(**env):
                    result = flight(configs[labels.index(name)], repo, work, path)
                if not result["valid"]:
                    raise ValueError(f"{path.name} failed mission validation")
                if name in sources:
                    verify_restore(path / "restore.json", immutable_firmware=immutable)
                block[name] = result
            rows.append(block)
            write_json(output / "blocks.json", rows)
    metrics = ("fixed_wall", "launch_landing", "start_landing")
    summary = {"blocks": len(rows), "reference": labels[0], "artifact_id": receipt["artifact_id"],
               "immutable_firmware": immutable,
               "helper_spec": receipt.get("o4", {}).get("helper_spec", {}).get("enabled", False),
               "qemu_sha256": inputs[0][2]["qemu_sha256"], "plugin_sha256": inputs[0][2]["plugin_sha256"],
               "firmware_sha256": dict(zip(labels, hashes, strict=True)), "arms": {}}
    for name in labels:
        summary["arms"][name] = {
            m: {"median_seconds": median(row[name][m] for row in rows),
                **gain(rows, name, labels[0], m)} for m in metrics}
    summary["scopt_vs_ordinary"] = {m: gain(rows, "scopt", "warm", m) for m in metrics}
    write_json(output / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("o0-config", "firmware-config", "training", "repo", "work", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--blocks", type=int, default=8)
    parser.add_argument("--verify-guest-code", action="store_true",
                        help="Restore with guest-code checks even for an immutable-qualified cache.")
    print(json.dumps(bench(**vars(parser.parse_args())), indent=2))
