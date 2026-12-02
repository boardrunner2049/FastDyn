"""MPS2-AN385 geometry shared by the stock and sealed FreeRTOS fixtures."""

import json
import tomllib
from pathlib import Path

MACHINE = "mps2-an385"
FASTDYN_MACHINE = "cortexm"
CPU = "cortex-m3"
INPUT_ADDRESS = 0x21000000
SYSCLK_HZ = 25_000_000
EXTERNAL_IRQS = 32
PROPERTIES = {"num-irq": EXTERNAL_IRQS, "sysclk-hz": SYSCLK_HZ}


def artifact_with_board_identity(artifact):
    """Deploy the artifact directory so scopt checks its execution bundle."""
    source = Path(artifact)
    if source.name == "cache.sc" and source.is_file():
        source = source.parent
    if not (source / "bundle.json").is_file():
        raise ValueError(f"{artifact} has no execution bundle to verify the captured board")
    return source


def check_prepared_board(config, manifest):
    """Catch old board defaults before selection or timing resumes from disk."""
    config = Path(config)
    with config.open("rb") as stream:
        current = tomllib.load(stream)
    settings = json.loads(Path(manifest).read_text())["inputs"]["settings"]
    for source, cpus, properties in (
        (config, current["CPU"]["cpu0"], current["Machine"].get("properties")),
        (manifest, settings["cpus"], settings.get("machine_properties")),
    ):
        if (len(cpus) != 1 or cpus[0].get("machine") != FASTDYN_MACHINE
                or cpus[0].get("cpu") != CPU or properties != PROPERTIES):
            raise ValueError(f"{source} requires a {CPU} with {EXTERNAL_IRQS} external IRQs "
                             f"and a {SYSCLK_HZ} Hz clock; regenerate the fixture capture "
                             "and selection in a fresh work directory")


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=check_prepared_board.__doc__)
    cli.add_argument("config")
    cli.add_argument("manifest")
    args = cli.parse_args()
    check_prepared_board(args.config, args.manifest)
