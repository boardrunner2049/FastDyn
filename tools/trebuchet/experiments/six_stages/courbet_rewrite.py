"""Collect a Courbet profile or rewrite and validate a linked ArduCopter image."""
import argparse
from bisect import bisect_right
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys
import tomllib

from elftools.elf.elffile import ELFFile
import tomli_w

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(REPO / "tools/trebuchet/runner"))
from arducopter_guest import anchors, instructions, owners
from arducopter_mission import flight


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_identity(path):
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        regions = [
            dict(vaddr=segment["p_vaddr"], paddr=segment["p_paddr"], flags=segment["p_flags"],
                 file_bytes=segment["p_filesz"], memory_bytes=segment["p_memsz"],
                 sha256=hashlib.sha256(segment.data()).hexdigest())
            for segment in elf.iter_segments("PT_LOAD")
        ]
        return {"entry": elf.header["e_entry"], "load_segments": regions}


def private_config(template, output):
    cfg = tomllib.loads(template.read_text())
    cpu, = cfg["CPU"]["cpu0"]
    machine = cfg["Machine"]
    if (cpu["cpu"] != "cortex-m4" or machine["platform"] != "STM32F427"
            or "supercache" in machine or machine["enable_gdb"]):
        raise ValueError("expected the uncached Courbet Cortex-M4 mission")
    for bank in cfg["Memory"].values():
        for region in bank if isinstance(bank, list) else [bank]:
            if region.get("backend") == "file":
                region["memory_file"] = str(output / region["id"])
    machine["qmp_socket"] = str(output / "qmp.sock")
    cfg["Run"]["processes"]["mavproxy"]["cwd"] = str(output)
    return cfg, cpu


def profile(args, cfg):
    binary = Path(cfg["Machine"]["qemu_path"]).resolve(strict=True)
    profiler = args.profiler.resolve(strict=True)
    raw = args.output / "guest.tbprof"
    wrapper = args.output / "qemu-with-profile"
    wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(str(binary)) +
                       ' "$@" -plugin ' + shlex.quote(f"{profiler},out={raw}") + "\n")
    wrapper.chmod(0o755)
    cfg["Machine"]["qemu_path"] = str(wrapper)
    target = args.output / "mission.toml"
    target.write_text(tomli_w.dumps(cfg))
    result = flight(target, REPO, args.output / "work", args.output / "mission")
    if not result["valid"] or not raw.is_file() or not raw.stat().st_size:
        raise ValueError("guest training mission or profiler output failed")


def unwind_exclusions(image):
    # These two unwind groups fragmented the compact EHABI index when moved.
    # Bind the campaign policy to the input .text hash, then resolve its symbols.
    retain = {
        0: "__udivmoddi4 Reset_Handler __port_switch __port_thread_start "
           "__port_switch_from_isr __port_exit_from_isr fabsf fminf __ieee754_fmodf "
           "atan2f fmaxf roundf powf finitef __fpclassifyf __ieee754_sqrtf strchr",
        2: "strncasecmp strlen strcasecmp memset __strtok_r strtok_r __errno strrchr "
           "memcpy strncpy strncmp strcmp memcmp strnlen",
    }
    with image.open("rb") as stream:
        elf = ELFFile(stream)
        text = elf.get_section_by_name(".text")
        if (text["sh_addr"] != 0x08004280 or hashlib.sha256(text.data()).hexdigest() !=
                "0eda41d99c29e72c2d9a9e71afa0105516438f72afd57d0af98f39349c1066d7"):
            raise ValueError("input code differs from the firmware used for the unwind exclusions")
        section = elf.get_section_by_name(".ARM.exidx")
        # PREL31 is relative to the byte address of each eight-byte entry.
        bounds = [section["sh_addr"] + 8 * index + ((value ^ 0x40000000) - 0x40000000)
                  for index, (value, _) in enumerate(struct.iter_unpack("<II", section.data()))]
        names = {}
        for sym in elf.get_section_by_name(".symtab").iter_symbols():
            if (sym["st_info"]["type"] in {"STT_FUNC", "STT_NOTYPE"} and sym.name
                    and not sym.name.startswith("$")):
                names.setdefault(sym["st_value"] & ~1, set()).add(sym.name)
    if bounds != sorted(set(bounds)):
        raise ValueError("invalid unwind group order")
    patterns = set()
    for group, symbols in retain.items():
        for symbol in symbols.split():
            sites = [addr for addr, aliases in names.items() if symbol in aliases]
            if len(sites) != 1 or bisect_right(bounds, sites[0]) - 1 != group:
                raise ValueError(f"unexpected unwind owner for {symbol}")
            patterns.update("^" + re.escape(name) + "($|/)" for name in names[sites[0]])
    return patterns


def rewrite(args, cfg, cpu):
    raw = args.tbprof.resolve(strict=True)
    preagg = args.output / "mission.preagg"
    image = (REPO / cpu["binary"]).resolve(strict=True)
    original_bindings = (REPO / cpu["existing_config_path"]).resolve(strict=True)
    if (original_bindings / "firmware.sha256").read_text().split()[0] != sha(image):
        raise ValueError("source peripheral bindings do not match the input ELF")
    points = anchors(original_bindings)
    model_owners = owners(image, points)
    patterns = set(model_owners) | unwind_exclusions(image)
    retained = args.output / "retained-functions.txt"
    retained.write_text("".join(line + "\n" for line in sorted(patterns)))
    converter = args.firmbolt / "tool/emulator-profile/tbprof2bolt.py"
    subprocess.run([sys.executable, converter, raw, preagg], check=True)
    elf = args.output / "firmware.elf"
    report = args.output / "firmbolt.json"
    bolt = args.firmbolt / "third_party/preflight/llvm-build/bin/llvm-bolt"
    env = dict(os.environ, PYTHONPATH=str(args.firmbolt / "src"))
    command = [sys.executable, "-m", "firmbolt", "--cpu", "cortex-m4",
               "--emulator-profile", preagg, "--new-code-address", "0x08400000",
               "--bolt", bolt, "--report", report, "-o", elf, "--verbose", image, "--",
               "--firmbolt-arm-target1=abs", f"--skip-funcs-file={retained}",
               "--firmbolt-materialize-literals-min-count=0",
               "--firmbolt-materialize-literals-max-function-size=0"]
    with (args.output / "firmbolt.log").open("w") as log:
        subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)
    if instructions(elf, points) != instructions(image, points):
        raise ValueError("one or more bound instructions changed")
    original_profile = tomllib.loads(args.board_profile.read_text())
    labels = (args.board_profile.parent / original_profile["labeled_conf"]).resolve(strict=True)
    descriptor = args.output / "profile.toml"
    descriptor.write_text(tomli_w.dumps(dict(schema_version=1, firmware="ardupilot",
                            elf=str(elf), labeled_conf=str(labels), output_dir="resolved",
                            validation={"elf_sha256": sha(elf)})))
    builder = REPO / "virtuals/physics/flight_controllers/courbet/prepare_execution_configuration.py"
    subprocess.run([sys.executable, builder, "--profile", descriptor], check=True)
    bindings = args.output / "resolved"
    for table in ("virtuals.txt", "modifiers.txt"):
        if (bindings / table).read_bytes() != (original_bindings / table).read_bytes():
            raise ValueError(f"{table} changed its addresses or arguments")
    cpu.update(binary=str(elf), existing_config_path=str(bindings))
    (args.output / "mission.toml").write_text(tomli_w.dumps(cfg))
    actual_loads = load_identity(elf)
    (args.output / "receipt.json").write_text(json.dumps({
        "input_elf_sha256": sha(image), "output_elf_sha256": sha(elf), "load_identity": actual_loads,
        "backend_sha256": sha(bolt), "tb_profile_sha256": sha(raw),
        "preagg_sha256": sha(preagg), "binding_sites": len(points),
        "binding_function_names": model_owners, "retained_patterns_sha256": sha(retained),
    }, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    opts = p.add_subparsers(dest="stage", required=True)
    capture = opts.add_parser("profile")
    emit = opts.add_parser("rewrite")
    for parser in (capture, emit):
        parser.add_argument("--config", type=Path, required=True)
        parser.add_argument("--output", type=Path, required=True)
    capture.add_argument("--profiler", type=Path, required=True)
    emit.add_argument("--tbprof", type=Path, required=True)
    emit.add_argument("--board-profile", type=Path, required=True)
    emit.add_argument("--firmbolt", type=Path, required=True)
    args = p.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    cfg, cpu = private_config(args.config, args.output)
    if args.stage == "profile":
        profile(args, cfg)
    else:
        args.firmbolt = args.firmbolt.resolve(strict=True)
        rewrite(args, cfg, cpu)
