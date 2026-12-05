"""Warm an ordinary FastDyn SuperCache on two complete Courbet AUTO flights."""

import argparse
import json
import shutil
from pathlib import Path

from arducopter_bench import config_inputs
from arducopter_mission import flight
from arducopter_sealed import staged_config
from arducopter_training import copy_cache, instrument, verify_restore, write_json
from scopt.formats.bundle_v1 import identity_bundle, run_info_fields, runtime_identity
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import read_scm
from scopt.helper_spec import HELPER_SPEC_ENV
from scopt.run.restore_stats import restore_environment


def train(repo, baseline, output, work):
    output.mkdir(parents=True, exist_ok=True)
    config = output / "warm.toml"
    active = output / "active.sc"
    expected = staged_config(baseline.read_text(), active)
    if config.is_file() and config.read_text() != expected:
        raise ValueError("existing campaign used a different configuration")
    config.write_text(expected)
    env = {HELPER_SPEC_ENV: "off", "QEMU_TB_DIRECT_BL": "off"}
    for label in ("cold", "warm"):
        phase = output / label
        capture = output / (label + ".scm")
        if (phase / "result.json").is_file():
            completed = json.loads((phase / "result.json").read_text())
            if (
                completed["valid"]
                and completed["exit"] == 0
                and completed["max_item"] == 5
                and capture.is_file()
                and active.is_file()
            ):
                continue
            raise ValueError(f"invalid prior {label} receipt")
        settings = dict(env, QEMU_SC_CAPTURE=capture)
        if label == "warm":
            settings.update(
                restore_environment(phase / "restore.json", immutable_firmware=False)
            )
        with instrument(**settings):
            result = flight(config, repo, work, phase)
        if not result["valid"] or result["exit"] or result["max_item"] != 5:
            raise RuntimeError(f"incomplete {label} AUTO mission")
    finish(repo, output)


def finish(repo, output):
    config = output / "warm.toml"
    active = output / "active.sc"
    doc, _, _ = config_inputs(config, repo)
    qemu = (repo / doc["Machine"]["qemu_path"]).resolve(strict=True)
    plugin = (repo / doc["CPU"]["cpu0"][0]["plugin_library"]).resolve(strict=True)
    verify_restore(output / "warm/restore.json")
    ordinary = output / "ordinary.sc"
    manifest = output / "ordinary.sc.fastdyn.json"
    copy_cache(active, ordinary)
    shutil.copyfile(output / "active.sc.fastdyn.json", manifest)
    bundle = identity_bundle(config, manifest)
    runtime = runtime_identity(
        qemu=qemu,
        plugin=plugin,
        config_text=config.read_text(),
        sc_header=read_sc(ordinary, strict=True).header,
        run_info=run_info_fields(read_scm(output / "warm.scm").run_info),
        fastdyn_src=repo,
    )
    write_json(output / "bundle.json", bundle)
    write_json(output / "runtime.json", runtime)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("repo", "baseline", "output", "work"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    train(*(p.resolve() for p in (args.repo, args.baseline, args.output, args.work)))
