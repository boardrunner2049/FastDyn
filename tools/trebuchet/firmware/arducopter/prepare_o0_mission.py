"""Bind the regenerated CubeBlack O0 ELF to the Courbet AUTO mission."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from elftools.elf.elffile import ELFFile
import tomli_w


# Both source and destination PCs were identified in the two ARM disassemblies.
# The original profile includes nine absolute sites and four branch destinations.
O0_PCS = {
    "0x80eb2d6": "0x817c7c8", "0x80eb2d8": "0x817c7de",
    "0x80389fe": "0x8058af2", "0x8039cba": "0x805a9d2",
    "0x80537a4": "0x808afd8", "0x8053948": "0x808b404",
    "0x81722bc": "0x8257976", "0x81722c0": "0x8257978",
    "0x8039cd4": "0x805a9f4", "0x80eb0f0": "0x817d932",
    "0x803db02": "0x80630c2", "0x81721d2": "0x82577ce",
    "0x80427fe": "0x806c3aa",
}
TEXT = "0eda41d99c29e72c2d9a9e71afa0105516438f72afd57d0af98f39349c1066d7"
LABELS = {
    "virtuals.txt": "3fc20b44bd56ff26ac4fbe83f6b8376ab00f746d06bb9fc6db52ecc448db500e",
    "modifiers.txt": "cf874d315129acebefdca44d0cd03a3a3f53f2f2e159502aeca0595f512ef22a",
}


def prepare(elf, plugin, qemu, output):
    repo = Path(__file__).resolve().parents[4]
    courbet = repo / "virtuals/physics/flight_controllers/courbet"
    elf, plugin, qemu = [p.resolve(strict=True) for p in (elf, plugin, qemu)]
    output = output.resolve()
    with elf.open("rb") as stream:
        section = ELFFile(stream).get_section_by_name(".text")
        if section["sh_addr"] != 0x08004280 or hashlib.sha256(section.data()).hexdigest() != TEXT:
            raise ValueError("the O0 code or its load address differs from the reviewed peripheral bindings")
        stream.seek(0)
        identity = hashlib.file_digest(stream, "sha256").hexdigest()

    labels = output / "labeled"
    labels.mkdir(parents=True, exist_ok=False)
    for name, digest in LABELS.items():
        raw = (courbet / "ardupilot/copter462/labeled_conf" / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"unreviewed source bindings in {name}")
        source = re.sub(r'\b0x[0-9a-f]+\b', lambda m: O0_PCS[m[0]], raw.decode())
        # In the release ELF the GPS type lives in r6. O0 reads it from
        # the enum conversion's return in r0. Starting the stream is common.
        if name == "virtuals.txt":
            source = source.replace("gps_get_type_mavlink copter", "gps_start_mavlink copter")
        else:
            source += "\n0x806c3aa r0 14\n"
        (labels / name).write_text(source)

    profile = output / "profile.toml"
    profile.write_text(tomli_w.dumps(dict(schema_version=1, firmware="ardupilot", elf=str(elf),
                                         labeled_conf="labeled", output_dir="resolved",
                                         validation={"elf_sha256": identity})))
    subprocess.run([sys.executable, courbet / "prepare_execution_configuration.py",
                    "--profile", profile], check=True)
    config = tomllib.loads((repo / "configs/copter462.toml").read_text())
    cpu, = config["CPU"]["cpu0"]
    cpu.update(binary=str(elf), existing_config_path=str(output / "resolved"), plugin_library=str(plugin))
    machine = config["Machine"]
    machine.update(qemu_path=str(qemu), monitor_port=0, qmp_socket=str(output / "qmp.sock"))
    machine["icount"]["shift"] = 4
    config["Memory"]["main"]["memory_file"] = str(output / "ram0")
    config["Memory"]["ram1"][0]["memory_file"] = str(output / "ram1")
    config["FMU"]["auto_build"] = False
    config["FMU"]["models"]["quadrotor"]["build"] = False
    helpers = config["Run"]["processes"]
    helpers["mavproxy"]["cwd"] = str(output)
    helpers["mavproxy"]["env"]["PYTHONPATH"] = str(courbet / "mavlink")
    helpers["mission"]["terminate_run_on_exit"] = False
    (output / "mission.toml").write_text(tomli_w.dumps(config))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("elf", "plugin", "qemu", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    prepare(**vars(parser.parse_args()))
