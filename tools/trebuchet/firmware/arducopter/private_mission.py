"""Create a private RAM, QMP and telemetry workspace for an uncached Courbet flight."""
import argparse
from pathlib import Path
import tomllib

import tomli_w


def make_private(source, qemu, output):
    config = tomllib.loads(source.read_text())
    machine = config["Machine"]
    if machine["platform"] != "STM32F427" or "supercache" in machine:
        raise ValueError("expected an uncached Courbet mission")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    machine.update(qemu_path=str(qemu.resolve(strict=True)), qmp_socket=str(output / "qmp.sock"))
    config["Memory"]["main"]["memory_file"] = str(output / "ram0")
    config["Memory"]["ram1"][0]["memory_file"] = str(output / "ram1")
    config["Run"]["processes"]["mavproxy"]["cwd"] = str(output)
    (output / "mission.toml").write_text(tomli_w.dumps(config))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "qemu", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    make_private(**vars(parser.parse_args()))
