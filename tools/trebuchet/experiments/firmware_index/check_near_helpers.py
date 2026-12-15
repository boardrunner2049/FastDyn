"""Exercise SuperCache arena placement, exact replay and pooled lookup calls on x86-64 Linux.

Run with the scopt Python environment, ARM binutils, a C compiler and the
ARM-system QEMU built from the FastDyn submodule.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from compare import lookup_command
from fixture import assemble_guest
from scopt.formats.enums import Encoding, SiteKind
from scopt.formats.sc_records import read_sc, sha256_sparse
from scopt.formats.scm_v1 import read_scm


def run(qemu, elf, cache, overrides, *, expect_conflict=False, tracer=()):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("QEMU_SC", "QEMU_TB", "QEMU_TCG_HELPER"))}
    result = subprocess.run(
        ["setarch", "x86_64", "-R", *tracer, *lookup_command(qemu, elf, cache)],
        env=env | overrides, input=b"xxx", timeout=60,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    if expect_conflict:
        assert result.returncode != 0, result.stdout
        assert b"supercache code buffer: File exists" in result.stdout, result.stdout
    else:
        assert result.returncode == 0 and b"LOOP-DONE" in result.stdout, result.stdout[-2000:]


def capture(qemu, elf, folder, env):
    folder.mkdir()
    cache = folder / "guest.sc"
    scm = folder / "guest.scm"
    ranges = subprocess.check_output(["arm-none-eabi-nm", elf], text=True)
    entries = {line.split()[2]: int(line.split()[0], 16)
               for line in ranges.splitlines() if len(line.split()) == 3}
    run(qemu, elf, cache, env | {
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
    return image


def replay(qemu, elf, folder, env, tracer=()):
    cache = folder / "guest.sc"
    image = read_sc(cache)
    stats = folder / "restore.json"
    stats.unlink(missing_ok=True)
    run(qemu, elf, cache, env | {
        "QEMU_SC_SEALED": "icount",
        "QEMU_SC_IMMUTABLE_FIRMWARE": "1",
        "QEMU_SC_RESTORE_STATS": str(stats),
    }, tracer=tracer)
    restore = json.loads(stats.read_bytes())
    assert restore["guest_hash_checks"] == 0
    assert restore["records_validated"] == len(image.records) and restore["all"]["attempted"] > 0
    assert read_sc(cache).header == image.header


def check(qemu, root, strace):
    guest = root / "guest.elf"
    assemble_guest(guest, "alternating-2", 4096)
    library = root / "occupy.so"
    subprocess.run([
        os.environ.get("CC", "cc"), "-shared", "-fPIC", "-O2",
        "-o", library, Path(__file__).with_name("reserve_near_page.c"),
    ], check=True)
    # Load the same library in every run to preserve executable mapping identity.
    env = {"LD_PRELOAD": str(library), "QEMU_SC_STABLE_PLUGIN_LAYOUT": "1"}
    default = root / "default"
    preferred = capture(qemu, guest, default, env)
    cache = default / "guest.sc"
    original_digest = sha256_sparse(cache)
    replay(qemu, guest, default, env)
    if strace:
        # Keep the RCU worker inside its glibc arena allocation while the
        # main thread reaches monitor startup. Replay must still restore TBs.
        replay(qemu, guest, default, env, tracer=(
            strace, "-f", "-qq", "-o", str(root / "mappings.log"),
            "-e", "trace=mmap,munmap", "-e", "inject=munmap:delay_enter=30ms:when=2",
        ))
    occupied = env | {"TEST_SUPERCACHE_RESERVED_PAGE": hex(preferred.header.code_address)}
    cache = default / "guest.sc"
    run(qemu, guest, cache, occupied | {"QEMU_SC_SEALED": "icount"}, expect_conflict=True)
    assert sha256_sparse(cache) == original_digest

    fallback = root / "fallback"
    alternate = capture(qemu, guest, fallback, occupied)
    assert alternate.header.code_address != preferred.header.code_address
    replay(qemu, guest, fallback, occupied)
    replay(qemu, guest, fallback, env)
    print(f"Verified capture placement, occupied-address rejection and sealed replay on {qemu}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--strace", help="Linux strace with syscall delay injection for the startup race")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        check(args.qemu.resolve(strict=True), Path(work), args.strace)
