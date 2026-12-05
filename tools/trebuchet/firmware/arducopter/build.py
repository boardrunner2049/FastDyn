"""Build the relocation-bearing ArduCopter 4.6.2 ELF for the Courbet simulator."""
import argparse
from pathlib import Path
import subprocess

from unwind_relocs import repair_unwind_relocations

ARDUPILOT = "1ebd4d996e8b6bbeb1462a9655c00aa861d5beef"
CHIBIOS = "88b84600b59d2f39c9d9137aacdc9f098b374b4a"
MODULES = ("ChibiOS", "CrashDebug", "DroneCAN/DSDL", "DroneCAN/dronecan_dsdlc",
           "DroneCAN/libcanard", "DroneCAN/pydronecan", "mavlink", "waf",
           "gbenchmark", "gtest", "lwip")


def run(directory, *command):
    subprocess.run(command, cwd=directory, check=True)


def replace_once(path, old, new):
    contents = path.read_text()
    if contents.count(new) == 1:
        return
    if contents.count(old) != 1:
        raise ValueError(f"unexpected source in {path}")
    path.write_text(contents.replace(old, new))


def revision(directory):
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=directory, text=True).strip()


def build(args):
    work = args.work.resolve()
    work.mkdir(exist_ok=True, parents=True)
    source = work / "ardupilot-src"
    if not source.exists():
        run(work, "git", "init", source)
        run(source, "git", "remote", "add", "origin", "https://github.com/ArduPilot/ardupilot.git")
        run(source, "git", "fetch", "--depth=1", "origin", ARDUPILOT)
        run(source, "git", "checkout", "--detach", "FETCH_HEAD")
    if revision(source) != ARDUPILOT:
        raise ValueError(f"{source} must contain the pinned ArduPilot revision")
    run(source, "git", "submodule", "update", "--init", "--recursive", "--depth=1", "--",
        *["modules/" + name for name in MODULES])
    if revision(source / "modules/ChibiOS") != CHIBIOS:
        raise ValueError("unexpected ChibiOS revision")

    hal = source / "libraries/AP_HAL_ChibiOS"
    # GCC's C++11 unoptimized references need storage for both constants.
    replace_once(hal / "RCOutput.cpp", "using namespace ChibiOS;\n",
                 "using namespace ChibiOS;\n\nconst uint16_t RCOutput::DSHOT_BUFFER_LENGTH;\n"
                 "const uint16_t RCOutput::GCR_TELEMETRY_BUFFER_LEN;\n")
    vectors = source / "modules/ChibiOS/os/common/startup/ARMCMx/compilers/GCC/vectors.S"
    replace_once(vectors, "\n_vectors:\n", "\n        .type       _vectors, %object\n_vectors:\n")
    replace_once(vectors, "\n        .text\n", "\n        .size       _vectors, . - _vectors\n\n        .text\n")
    common = hal / "hwdef/common/common.ld"
    replace_once(common, "= ORIGIN(ram0);", "= ABSOLUTE(ORIGIN(ram0));")

    # Keep extra range records in the same flash PT_LOAD when BOLT moves
    # code covered by a nontrivial ChibiOS/libgcc unwind program.
    replace_once(common, "    .eh_frame_hdr :", """    .firmbolt.exidx.end ADDR(.ARM.exidx) + SIZEOF(.ARM.exidx) + 256 : {
        BYTE(0)
    } > flash

    .eh_frame_hdr :""")

    flags = "-Wl,--emit-relocs"
    if args.library_dir:
        flags += ",-L," + str(args.library_dir.resolve(strict=True))
    hwdef = work / "copter-o0.hwdef"
    # Waf also regenerates ldscript.ld during the build. Set the linkable
    # capacity at its source and retain the CubeBlack physical-board flags.
    hwdef.write_text(f"env OPTIMIZE -O0\nenv LINKFLAGS {flags}\nFLASH_USE_MAX_KB 4096\n")
    run(source, "./waf", "configure", "--board", "CubeBlack", "--debug-symbols",
        "--no-submodule-update", "--extra-hwdef", str(hwdef))
    board = source / "build/CubeBlack"
    # The simulated board maps ROM across this range. Leave physical-board
    # feature flags, boot address and RAM layout at their upstream values.
    if "org = 0x08004000, len = 4080K" not in (board / "ldscript.ld").read_text():
        raise ValueError("unexpected Courbet simulated flash origin or capacity")
    run(source, "./waf", f"-j{args.jobs}", "--targets=bin/arducopter")
    elf = board / "bin/arducopter"
    verify(elf)
    output = work / "arducopter-courbet-o0.elf"
    repair_unwind_relocations(elf, output)
    print(output)


def verify(elf):
    from elftools.elf.elffile import ELFFile

    with elf.open("rb") as stream:
        image = ELFFile(stream)
        symbols = image.get_section_by_name(".symtab")
        table = image.get_section_by_name("startup")
        vector, = symbols.get_symbol_by_name("_vectors")
        ram, = symbols.get_symbol_by_name("__ram0_start__")
        unwind = image.get_section_by_name(".ARM.exidx")
        bound = image.get_section_by_name(".firmbolt.exidx.end")
        if not unwind or not bound or bound["sh_addr"] != unwind["sh_addr"] + unwind["sh_size"] + 256:
            raise ValueError("missing CubeBlack unwind index growth area")
        pointers = list(image.get_section_by_name(".relstartup").iter_relocations())
        offsets = range(table["sh_addr"], table["sh_addr"] + table["sh_size"], 4)
        if (vector["st_info"]["type"] != "STT_OBJECT" or vector["st_value"] != table["sh_addr"]
                or vector["st_size"] != table["sh_size"] or len(pointers) != len(offsets)
                or {p["r_offset"] for p in pointers if p["r_info_type"] == 2} != set(offsets)
                or ram["st_shndx"] != "SHN_ABS" or ram["st_value"] != 0x20000000
                or not image.get_section_by_name(".rel.text").num_relocations()):
            raise ValueError("unexpected CubeBlack symbols or static relocations")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="private build directory outside the repository")
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--library-dir", type=Path, help="optional cross-toolchain multilib directory")
    build(parser.parse_args())
