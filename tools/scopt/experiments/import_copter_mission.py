"""Import an ordinary Courbet mission recorded with FastDyn's full launcher."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

from scopt.formats.bundle_v1 import (
    admission_facts, extend_runtime_identity, identity_bundle, run_info_fields, runtime_identity,
)
from scopt.formats.envlayout_v1 import find_envlayout
from scopt.formats.sc_records import HEADER_SIZE, ScHeader
from scopt.formats.scm_v1 import read_scm
from scopt.importer.import_cache import import_snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("config", "cache", "capture", "virtuals", "store"):
        parser.add_argument("--" + option, required=True, type=Path)
    parser.add_argument("--fastdyn-src", required=True, type=Path,
                        help="Source checkout used to build the FastDyn plugin")
    args = parser.parse_args()
    manifest_path = args.cache.with_name(args.cache.name + ".fastdyn.json")
    manifest = json.loads(manifest_path.read_bytes())
    inputs = manifest["inputs"]
    for name, path in (("fastdyn_config", args.config), ("virtuals", args.virtuals)):
        if hashlib.sha256(path.read_bytes()).hexdigest() != inputs["content_files"][name]["sha256"]:
            parser.error(f"{path} differs from the captured {name}")

    native = inputs["native_files"]
    plugin = Path(native["plugin"]["path"])
    bundle = identity_bundle(args.config, manifest)
    with args.cache.open("rb") as cache:
        header = ScHeader.from_bytes(cache.read(HEADER_SIZE))
    run_info = read_scm(args.capture).run_info
    if run_info is None:
        parser.error(f"{args.capture} lacks capture RUN_INFO")
    config_text = args.config.read_text()
    runtime = runtime_identity(qemu=native["qemu"]["path"], plugin=plugin,
                               config_text=config_text, sc_header=header,
                               run_info=run_info_fields(run_info), fastdyn_src=args.fastdyn_src)
    digest = runtime["qemu_sha256"]
    facts = admission_facts(manifest=manifest, qemu_sha256=digest, envlayout=find_envlayout(digest),
                            config_text=config_text, virtuals_text=args.virtuals.read_text(),
                            plugin_path=plugin)
    result = import_snapshot(sc=args.cache, scms=[args.capture], manifest=manifest_path,
                             bundle=bundle, runtime_identity=extend_runtime_identity(runtime, facts),
                             firmware=native["firmware"]["path"], plugin=plugin, store=args.store,
                             progress=lambda message: print(message, file=sys.stderr, flush=True))
    print(result.store_dir)


if __name__ == "__main__":
    main()
