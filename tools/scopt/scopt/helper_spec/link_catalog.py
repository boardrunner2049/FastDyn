"""Link passive native helper implementations and their offline selection metadata."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile


SECTION = ".scopt.helpers"
SHF_GNU_RETAIN = 0x200000


def _retains_catalog(obj):
    with obj.open("rb") as stream:
        section = ELFFile(stream).get_section_by_name(SECTION)
        return section is not None and bool(section["sh_flags"] & SHF_GNU_RETAIN)


def link_catalog(manifest, qemu, output, cc):
    """Build a relocatable object linkable with ordinary linker flags."""
    manifest = Path(manifest).resolve(strict=True)
    catalog = json.loads(manifest.read_bytes())
    if "tb_state_getters" in catalog:
        raise ValueError("runtime CPU getter registration is unsupported by the offline catalog")
    objects = []
    variants = []
    symbols = set()
    for row in catalog["variants"]:
        if "skipped" in row:
            continue
        helper, symbol, filename = row["helper"], row["symbol"], row["object"]
        if (not re.fullmatch(r"helper_\w+", helper, re.ASCII)
                or not re.fullmatch(r"scopt_spec_\w+", symbol, re.ASCII)
                or symbol in symbols or Path(filename).name != filename):
            raise ValueError("invalid helper catalog entry")
        obj = manifest.parent / filename
        if hashlib.sha256(obj.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(f"object digest mismatch: {obj}")
        model = row.get("model_features")
        if model and model.get("admission") != "scopt_feature_guard_v1":
            raise ValueError(f"rebuild {symbol} with an offline feature guard")
        with obj.open("rb") as stream:
            elf = ELFFile(stream)
            if elf["e_type"] != "ET_REL" or elf["e_machine"] != "EM_X86_64":
                raise ValueError(f"unsupported native helper object: {obj}")
            if any(section["sh_size"] and section.name.startswith((".init_array", ".preinit_array",
                   ".fini_array", ".ctors", ".dtors", ".init", ".fini")) for section in elf.iter_sections()):
                raise ValueError(f"helper catalog object has startup or shutdown code: {obj}")
            symtab = elf.get_section_by_name(".symtab")
            entries = symtab.get_symbol_by_name(symbol) if symtab is not None else None
            if (not entries or len(entries) != 1 or not isinstance(entries[0]["st_shndx"], int)
                    or entries[0]["st_info"]["type"] != "STT_FUNC"):
                raise ValueError(f"object does not define helper function {symbol}")
        symbols.add(symbol)
        objects.append(obj)
        variants.append({k: row[k] for k in ("helper", "symbol", "constants", "model_features") if k in row})
    if not variants:
        raise ValueError("empty specialization catalog")
    metadata = {"version": 1, "variants": variants}
    if "selected_sites" in catalog:
        metadata["selected_sites"] = catalog["selected_sites"]
    # Only SCOPT reads this section. Retain the implementations through section GC.
    data = json.dumps(metadata, sort_keys=True, separators=(",", ":"))
    source = [f'__attribute__((used, retain, section("{SECTION}"))) const char scopt_offline_helper_catalog[] = {json.dumps(data)};']
    source.extend(f"extern const char {sym}[];" for sym in sorted(symbols))
    source.append("__attribute__((used, retain)) static const void *const targets[] = {" + ",".join(sorted(symbols)) + "};")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        work = Path(temp)
        src, registry, obj = work / "catalog.c", work / "catalog.o", work / "bundle.o"
        src.write_text("\n".join(source) + "\n")
        subprocess.run([cc, "-fPIC", "-c", src, "-o", registry], check=True)
        partial_link = ["-nostdlib", "-r", registry, *objects, "-o", obj]
        subprocess.run([cc, *partial_link], check=True)
        if not _retains_catalog(obj):
            # GNU gold drops SHF_GNU_RETAIN during a partial link. The final
            # executable can still use gold after BFD has preserved the flag.
            subprocess.run([cc, "-fuse-ld=bfd", *partial_link], check=True)
            if not _retains_catalog(obj):
                raise ValueError("partial linker discarded the helper catalog retention flag")
        obj.replace(output)


def link_executable(build, bundle):
    """Repeat only the system emulator link with the passive SCOPT object."""
    build = Path(build).resolve(strict=True)
    rows = json.loads(subprocess.check_output(
        ["ninja", "-t", "compdb", "-x", "c_LINKER", "c_LINKER_RSP"], cwd=build))
    row, = (entry for entry in rows if entry["output"] == "qemu-system-arm")
    argv = shlex.split(row["command"])
    destination = build / "scopt" / row["output"]
    destination.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        output = Path(temp) / destination.name
        # Compile passive lookup variants with the target's real CPUABI headers.
        database = json.loads((build / "compile_commands.json").read_bytes())
        compile_row, = (r for r in database if r["file"].endswith("/target/arm/tcg/hflags.c")
                        and "CONFIG_SOFTMMU" in r.get("command", " ".join(r.get("arguments", []))))
        cc = compile_row.get("arguments") or shlex.split(compile_row["command"])
        for flag in ("-MF", "-MQ", "-MT"):
            if flag in cc:
                pos = cc.index(flag)
                del cc[pos:pos + 2]
        cc = [arg for arg in cc if arg not in ("-MD", "-MMD")]
        native = []
        for source in ("arm_lookup.c", "arm_apsr.c"):
            obj = Path(temp) / Path(source).with_suffix(".o")
            command = cc.copy()
            command[command.index(compile_row["file"])] = str(Path(__file__).with_name(source).resolve())
            command[command.index("-o") + 1] = str(obj)
            subprocess.run(command, cwd=compile_row["directory"], check=True)
            native.append(str(obj))
        output_index = argv.index("-o") + 1
        argv[output_index] = str(output)
        # Meson puts emulator objects before the libraries that resolve them.
        # Prepending the catalog shifts even the hot, generic dispatch routines.
        insert = next((i for i, arg in enumerate(argv) if arg.endswith((".o", ".obj"))),
                      output_index + 1)
        while insert < len(argv) and argv[insert].endswith((".o", ".obj")):
            insert += 1
        argv[insert:insert] = [*native, str(Path(bundle).resolve(strict=True))]
        subprocess.run(argv, cwd=row["directory"], check=True)
        output.replace(destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--qemu-source", type=Path, help="Accepted for older build scripts.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cc", default="cc")
    parser.add_argument("--link-build", type=Path, help="Also link BUILD/scopt/qemu-system-arm.")
    args = parser.parse_args()
    link_catalog(args.manifest, args.qemu_source, args.output, args.cc)
    if args.link_build:
        print(link_executable(args.link_build, args.output))


if __name__ == "__main__":
    main()
