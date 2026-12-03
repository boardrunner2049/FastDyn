"""Exercise SuperCache placement and scopt's pooled lookup-call contract on x86-64 Linux.

Run with the scopt Python environment, ARM binutils, a C compiler and the
ARM-system QEMU built from the FastDyn submodule.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from compare import lookup_command, lookup_environment
from fixture import assemble_guest
from scopt.formats.enums import Encoding, SiteKind
from scopt.formats.sc_records import read_sc
from scopt.formats.scm_v1 import read_scm


def run(qemu, elf, cache, overrides):
    result = subprocess.run(
        ["setarch", "x86_64", "-R", *lookup_command(qemu, elf, cache)],
        env=lookup_environment("on", overrides), input=b"xxx", timeout=60,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    assert result.returncode == 0 and b"LOOP-DONE" in result.stdout, result.stdout[-2000:]


def capture(qemu, elf, folder, near, extra=None):
    folder.mkdir()
    cache = folder / "guest.sc"
    scm = folder / "guest.scm"
    ranges = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    entries = {line.split()[2]: int(line.split()[0], 16)
               for line in ranges.splitlines() if len(line.split()) == 3}
    opts = dict(extra or {})
    if near:
        opts["QEMU_SC_NEAR_HELPERS"] = "1"
    run(qemu, elf, cache, opts | {
        "QEMU_SC_CAPTURE": str(scm),
        "QEMU_SCOPT_SEALED_RANGES": ",".join(
            f"{entries[name]:x}-{entries[name]+2:x}" for name in ("source", "target")),
        "QEMU_SCOPT_SEALED_TRACE": str(folder / "coverage"),
    })
    image = read_sc(cache)
    metadata = read_scm(scm)
    lookup = {h.helper_id for h in metadata.helpers.values() if h.name == b"lookup_tb_ptr"}
    sites = [site for unit in metadata.tbs.values() for site in unit.sites
             if site.kind == SiteKind.HELPER_CALL and site.aux in lookup]
    assert sites and all(s.enc == Encoding.POOL_INDIRECT for s in sites)
    for setting in ("0", "1"):
        stats = folder / "restore.json"
        run(qemu, elf, cache, dict(extra or {}) | {
            "QEMU_SC_NEAR_HELPERS": setting, "QEMU_SC_SEALED": "icount",
            "QEMU_SC_IMMUTABLE_FIRMWARE": "1", "QEMU_SC_RESTORE_STATS": str(stats),
        })
        restore = json.loads(stats.read_bytes())
        assert restore["guest_hash_checks"] == 0
        assert restore["records_validated"] == len(image.records)
        assert read_sc(cache).header.code_address == image.header.code_address
    return image, metadata.helpers[next(iter(lookup))].func


def check(qemu, root):
    guest = root / "guest.elf"
    assemble_guest(guest, "alternating-2", 4096)
    far, helper = capture(qemu, guest, root / "default", False)
    close, _ = capture(qemu, guest, root / "near", True)
    assert abs(close.header.code_address - helper) < 2**31
    assert close.header.code_address != far.header.code_address
    assert close.record_bytes == far.record_bytes and close.bodies == far.bodies

    # Occupy one page of the preferred interval before QEMU allocates its cache.
    # MAP_FIXED_NOREPLACE preserves every pre-existing mapping.
    library = root / "occupy.so"
    subprocess.run([
        os.environ.get("CC", "cc"), "-shared", "-fPIC", "-O2",
        "-o", library, Path(__file__).with_name("reserve_near_page.c"),
    ], check=True)
    occupied = {"LD_PRELOAD": str(library),
                "TEST_SUPERCACHE_RESERVED_PAGE": hex(close.header.code_address)}
    fallback, _ = capture(qemu, guest, root / "occupied", True, occupied)
    assert fallback.header.code_address != close.header.code_address
    assert len(fallback.records) == len(far.records)
    print(f"Verified default, near and occupied mappings and sealed restores on {qemu}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        check(args.qemu.resolve(strict=True), Path(work))
