#!/usr/bin/env python3
"""Combine specialized helper objects and their registry for the QEMU link."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def link_catalog(manifest, qemu, output, cc):
    manifest = manifest.resolve(strict=True)
    qemu = qemu.resolve(strict=True)
    catalog = json.loads(manifest.read_bytes())
    rows = catalog["variants"]
    objects = [manifest.parent / row["object"] for row in rows if "object" in row]
    if not objects:
        raise ValueError("the manifest contains no generated helper objects")
    variant_count = len(objects)
    getters = catalog.get("tb_state_getters")
    if getters is not None:
        name = getters["object"]
        if Path(name).name != name:
            raise ValueError("invalid model getter object path")
        path = manifest.parent / name
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != getters["sha256"]:
                raise ValueError("TB getter object differs from its catalog digest")
        objects.append(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        source = work / "catalog.c"
        registry = work / "registry.o"
        bundle = work / "bundle.o"
        generator = qemu / "scripts/tcg-helper-specialization-registry.py"
        model_only = any(row.get("constants") == {} and "object" in row for row in rows)
        if model_only and "MODEL_ONLY_CATALOG_VERSION = 1" not in generator.read_text():
            # Apply the pinned generator extension to a temporary copy of the QEMU input.
            patched = work / generator.name
            patch = Path(__file__).with_name("qemu-arm-model-helper-catalog.patch")
            subprocess.run(["patch", "--forward", "--batch", "--fuzz=0", "-o", patched, generator, patch], check=True)
            generator = patched
        # QEMU's generator validates the constants, symbols and object digests.
        subprocess.run(
            [
                sys.executable,
                generator,
                manifest,
                "--output",
                source,
            ],
            check=True,
        )
        subprocess.run(
            [cc, "-O2", "-fPIC", "-I", qemu / "include", "-c", source, "-o", registry],
            check=True,
        )
        subprocess.run(
            [cc, "-nostdlib", "-r", registry, *objects, "-o", bundle], check=True
        )
        undefined = subprocess.check_output(["nm", "-u", registry], text=True)
        if model_only and "tcg_register_arm_helper_model_v1" not in undefined.split():
            raise ValueError("the registry lacks cold CPU admission for its model-only helper")
        if "selected_sites" in catalog:
            if "tcg_register_helper_specialization_sites" not in undefined.split():
                raise ValueError("the QEMU registry generator lacks exact helper-site selection support")
        bundle.replace(output)
    print(f"Linked {variant_count} helper variants and their registry into {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--qemu-source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--cc", default="cc", help="C compiler driver for the QEMU host"
    )
    args = parser.parse_args()
    link_catalog(args.manifest, args.qemu_source, args.output, args.cc)


if __name__ == "__main__":
    main()
