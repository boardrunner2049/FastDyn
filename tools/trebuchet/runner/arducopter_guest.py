"""Build the whole-image FirmBOLT O4 guest for a prepared Courbet O0 mission."""
import argparse
from bisect import bisect_right
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from elftools.elf.elffile import ELFFile


def anchors(binding):
    points = set()
    for table in ("modifiers", "virtuals"):
        for line in (binding / f"{table}.txt").read_text().splitlines():
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            points.add(int(fields[0], 0) & ~1)
            if table == "modifiers" and fields[1] == "r15" and fields[2].startswith("0x"):
                points.add(int(fields[2], 0) & ~1)
    if not points:
        raise ValueError("Courbet peripheral binding has no instruction anchors")
    return points


def owners(image, points):
    functions, aliases = defaultdict(list), defaultdict(set)
    with image.open("rb") as stream:
        for sym in ELFFile(stream).get_section_by_name(".symtab").iter_symbols():
            typ, base = sym["st_info"]["type"], sym["st_value"] & ~1
            if typ == "STT_FUNC" and sym["st_size"]:
                functions[base].append((sym.name, sym["st_size"]))
            if typ in {"STT_FUNC", "STT_NOTYPE"} and sym.name and not sym.name.startswith("$"):
                aliases[base].add(sym.name)
    bases, names = sorted(functions), set()
    for address in points:
        i = bisect_right(bases, address) - 1
        matches = [name for name, size in functions[bases[i]] if address < bases[i] + size] if i >= 0 else []
        matches = matches or aliases[address]
        if not matches:
            raise ValueError(f"no function owns peripheral anchor {address:#x}")
        names.update(matches)
    return sorted(names)


def instructions(image, points):
    with image.open("rb") as stream:
        segments = list(ELFFile(stream).iter_segments("PT_LOAD"))
        result = {}
        for addr in points:
            for segment in segments:
                delta = addr - segment["p_vaddr"]
                if 0 <= delta <= segment["p_filesz"] - 4:
                    stream.seek(segment["p_offset"] + delta)
                    result[addr] = stream.read(4)
                    break
            else:
                raise ValueError(f"unmapped peripheral anchor {addr:#x}")
        return result


def build(config, repo, profile, bolt, output):
    config, repo, profile, bolt, output = (p.resolve() for p in (config, repo, profile, bolt, output))
    source = config.read_text()
    doc = tomllib.loads(source)
    cpu, = doc["CPU"]["cpu0"]
    if cpu["cpu"] != "cortex-m4" or doc["Machine"]["platform"] != "STM32F427" or "supercache" in doc["Machine"]:
        raise ValueError("expected the uncached Courbet Cortex-M4 O0 configuration")
    image = (repo / cpu["binary"]).resolve(strict=True)
    binding = (repo / cpu["existing_config_path"]).resolve(strict=True)
    with image.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if (binding / "firmware.sha256").read_text().split()[0] != digest:
        raise ValueError("the peripheral bindings and O0 image have different identities")
    output.mkdir(parents=True, exist_ok=False)
    listing = output / "peripheral-functions.txt"
    points = anchors(binding)
    listing.write_text("".join(n + "\n" for n in owners(image, points)))
    release = output / "release"
    subprocess.run([sys.executable, "-m", "firmbolt", "-O4", "--cpu", "cortex-m4", "--bolt", bolt,
                    "--flash", "0x08400000:0x400000", "--release-dir", release, image, "--",
                    "--firmbolt-arm-target1=abs", "--skip-funcs-file=" + str(listing)], check=True)
    guest = release / "firmware.elf"
    if instructions(guest, points) != instructions(image, points):
        raise ValueError("FirmBOLT changed instructions bound to Courbet peripherals")

    # Resolve the original labeled peripheral model against the released ELF.
    settings = tomllib.loads(profile.read_text())
    labels = (profile.parent / settings["labeled_conf"]).resolve(strict=True)
    bound = output / "resolved"
    descriptor = output / "profile.toml"
    with guest.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    descriptor.write_text('schema_version=1\nfirmware="ardupilot"\n' +
                          'elf=' + json.dumps(str(guest)) + '\nlabeled_conf=' + json.dumps(str(labels)) +
                          '\noutput_dir="resolved"\n[validation]\nelf_sha256=' + json.dumps(checksum) + '\n')
    script = repo / "virtuals/physics/flight_controllers/courbet/prepare_execution_configuration.py"
    subprocess.run([sys.executable, script, "--profile", descriptor], check=True)
    for key, value in (("binary", guest), ("existing_config_path", bound)):
        source, count = re.subn(rf"(?m)^(\s*{key}\s*=\s*)[^#\n]+", lambda m: m[1] + json.dumps(str(value)) + " ", source)
        if count != 1:
            raise ValueError(f"expected one {key} setting")
    target = output / "uncached.toml"
    target.write_text(source)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "repo", "profile", "bolt", "output"):
        parser.add_argument("--" + name, required=True, type=Path)
    print(build(**vars(parser.parse_args())))
