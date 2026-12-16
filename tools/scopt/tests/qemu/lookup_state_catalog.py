#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the final ARM lookup catalog, then bind and execute a real warm cache."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from elftools.elf.elffile import ELFFile

from multi_bl import run, setup_guest
from scopt.analysis.envlayout import produce_envlayout
from scopt.formats.bundle_v1 import (
    admission_facts, extend_runtime_identity, run_info_fields, runtime_identity,
)
from scopt.formats.sc_records import read_sc, write_sc
from scopt.formats.scm_v1 import read_scm
from scopt.importer.import_cache import import_snapshot
from scopt.link import LinkResultV2, UnitLink
from scopt.lookup_state_reuse import prepare_bindings, rebind_public


CATALOG = "scopt_arm_lookup_catalog_v1"
FUNCTION = re.compile(r"scopt_lookup_tb_ptr_arm(?:_live_thumb)?_f[0-9a-f]{8}_b[0-9a-f]{16}")


def catalog(qemu):
    """Return the addresses supplied by the linked ELF and validate its relocations."""
    with qemu.open("rb") as stream:
        elf = ELFFile(stream)
        symbols = elf.get_section_by_name(".symtab")
        if symbols is None:
            raise ValueError(f"{qemu} needs an unstripped symbol table")
        manifests = symbols.get_symbol_by_name(CATALOG) or []
        if len(manifests) != 1:
            raise ValueError(f"{qemu} must have one linked {CATALOG}, found {len(manifests)}")
        manifest = manifests[0]
        functions = {s.name: s["st_value"] for s in symbols.iter_symbols()
                     if FUNCTION.fullmatch(s.name) and s["st_info"]["type"] == "STT_FUNC" and s["st_size"]}
        assert elf["e_machine"] == "EM_X86_64" and elf["e_type"] == "ET_DYN", "fixture uses a Linux x86-64 PIE"
        assert len(functions) == 32, f"expected 32 callable lookup functions, found {len(functions)}"
        pairs = len(functions)
        assert manifest["st_size"] == (pairs + 1) * 16
        base = manifest["st_value"]

        def raw(address, n):
            offsets = list(elf.address_offsets(address, n))
            assert len(offsets) == 1
            stream.seek(offsets[0])
            return stream.read(n)

        # In an x86-64 PIE each pointer in the table must resolve after
        # relocation. GNU RELA and compact RELR both preserve the addend here.
        resolved = {}
        for section in elf.iter_sections():
            if section["sh_type"] not in ("SHT_RELA", "SHT_RELR"):
                continue
            for record in section.iter_relocations():
                field = record["r_offset"]
                if base <= field < base + pairs * 16:
                    assert field not in resolved
                    if section["sh_type"] == "SHT_RELA":
                        assert record["r_info_type"] == 8  # R_X86_64_RELATIVE
                        value = record["r_addend"]
                    else:
                        value = int.from_bytes(raw(field, 8), "little")
                    resolved[field] = value
        observed = {}
        for i in range(pairs):
            key = base + i * 16
            name = raw(resolved[key], 96).split(b"\0", 1)[0].decode("ascii")
            assert name not in observed
            observed[name] = resolved[key + 8]
        assert observed == functions
        assert raw(base + pairs * 16, 16) == bytes(16)
        return functions


def captured_bindings(qemu, folder, elf, command, ordinary, metadata):
    layout = produce_envlayout(qemu)
    (folder / (layout.exe_sha256.removeprefix("sha256:") + ".json")).write_text(json.dumps(layout.to_json()))
    os.environ["SCOPT_ENVLAYOUT_PATH"] = os.pathsep.join((str(folder), os.environ.get("SCOPT_ENVLAYOUT_PATH", "")))
    guest_cpu = command(ordinary)[command(ordinary).index("-cpu") + 1]
    config = f'[Machine]\nplatform="cortexm"\n[[CPU.arm]]\ncpu="{guest_cpu}"\n'
    runtime = runtime_identity(qemu=qemu, plugin=None, config_text=config, sc_header=read_sc(ordinary).header,
                               run_info=run_info_fields(read_scm(metadata).run_info))
    facts = admission_facts(manifest={"inputs": {"settings": {"cpus": [{"cpu": guest_cpu}]}}},
                            qemu_sha256=runtime["qemu_sha256"], envlayout=layout, config_text=config,
                            virtuals_text="")
    runtime = extend_runtime_identity(runtime, facts)
    snapshot = import_snapshot(sc=str(ordinary), scms=[str(metadata)], firmware=elf,
                               store=str(folder / "store")).snapshot
    # A directly launched fixture has a known target and no FastDyn plugin.
    # The production binder still checks the ELF hash, observed helper ABI,
    # captured mappings, complete metadata, exact CPU and debugger-derived layout.
    snapshot = replace(snapshot, runtime=runtime, bundle={"target": {"cpu": guest_cpu}})
    return prepare_bindings(snapshot, qemu)


def check(qemu, folder, cpu_model="cortex-m4"):
    funcs = catalog(qemu)
    elf, _, command, env = setup_guest(folder, Path(__file__).with_name("multi_bl.S"), qemu, cpu_model=cpu_model)
    ordinary, metadata = folder / "ordinary.sc", folder / "ordinary.scm"
    run(command(ordinary), env | {"QEMU_SC_CAPTURE": str(metadata)})
    bindings = captured_bindings(qemu, folder, elf, command, ordinary, metadata)
    snapshot = bindings.source
    assert {name for address, name in bindings.wrappers.values()} == funcs.keys()
    link = LinkResultV2(ok=True, header=snapshot.header,
                        units=tuple(UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record,
                                             u.code + u.search) for u in snapshot.units()))
    decision = rebind_public(link, bindings)
    assert decision["public_sites"] and any("live_thumb" in n for n in decision["wrappers"])
    rebound = folder / "rebound.sc"
    write_sc(rebound, link.header, ((u.record, u.body) for u in link.units))
    script = folder / "warm.gdb"
    body = ["set pagination off", "set confirm off", "set disable-randomization on"]
    for i, name in enumerate(decision["wrappers"]):
        body.extend((f"set $observed{i}=0", f"break *{name}", "commands", " silent",
                     f" set $observed{i}=$observed{i}+1", " continue", "end"))
    body.append("run")
    for i, name in enumerate(decision["wrappers"]):
        body.append(f'printf "SCOPT-LOOKUP {name} %u\\n", $observed{i}')
    script.write_text("\n".join(body) + "\n")
    stats = folder / "restore.json"
    args = ["gdb", "-nx", "-q", "-batch", "-x", script, "--args", *command(rebound)[3:]]
    warm = subprocess.run(args, env=env | {"QEMU_SC_RESTORE_STATS": str(stats)}, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45, check=True).stdout
    hits = {k: int(v) for k, v in re.findall(r"^SCOPT-LOOKUP (\S+) (\d+)$", warm, re.M)}
    assert "scopt-multi-bl-pass" in warm and hits.keys() == decision["wrappers"].keys() and all(hits.values()), warm[-2000:]
    restored = json.loads(stats.read_bytes())
    assert restored["records_validated"] >= decision["public_units"] and restored["all"]["attempted"] > 0, restored
    return {"functions": len(funcs), "native_pool_sites": decision["public_sites"], "executed": hits,
            "records_validated": restored["records_validated"], "restore_attempts": restored["all"]["attempted"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--cpu", choices=("cortex-m3", "cortex-m4"), default="cortex-m4")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        print(json.dumps(check(args.qemu.resolve(strict=True), Path(directory), args.cpu), indent=2))
