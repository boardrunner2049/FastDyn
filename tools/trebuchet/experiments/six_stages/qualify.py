"""Resume the ordinary post-publication ArduCopter O4 mission qualification."""
import argparse
import json
import shutil
from pathlib import Path

from arducopter_training import (copy_cache, frozen_cache, flight, instrument, restore_environment,
                                 trained_helper_spec_env, verify_restore)
from scopt.formats.artifact import verify_manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("training", "repo", "work"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    training = args.training.resolve()
    receipt = json.loads((training / "optimization.json").read_bytes())
    if receipt["status"] != "published" or receipt["downgraded"]:
        raise ValueError("O4 publication did not pass")
    artifact = Path(receipt["artifact_dir"])
    problems = verify_manifest(artifact)
    if problems:
        raise ValueError(problems)
    cache = training / "active.sc"
    output = training / "optimized-flight"
    restore = output / "restore.json"
    with frozen_cache(training, cache):
        copy_cache(artifact / "cache.sc", cache)
        shutil.copyfile(training / "ordinary.sc.fastdyn.json", cache.with_suffix(".sc.fastdyn.json"))
        env = restore_environment(restore, immutable_firmware=True) | trained_helper_spec_env(receipt)
        with instrument(**env):
            result = flight(training / "warm.toml", args.repo.resolve(), args.work.resolve(), output)
        if not result["valid"] or result["exit"] or result["max_item"] != 5 or not result["marks"].get("landing"):
            raise ValueError("O4 guest did not complete the five-waypoint landing")
        verify_restore(restore, immutable_firmware=True)
    print(json.dumps({"mission": result, "restore": json.loads(restore.read_bytes()),
                      "artifact_id": receipt["artifact_id"]}, indent=2))


if __name__ == "__main__":
    main()
