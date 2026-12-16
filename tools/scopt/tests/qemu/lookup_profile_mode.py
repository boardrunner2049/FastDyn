#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check no-file lookup selection and profile a real cache on SC-enabled QEMU."""
import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from multi_bl import run, setup_guest
from scopt.formats.qprof_v1 import read_qprof


def check(executable, root):
    _, _, command, env = setup_guest(root, Path(__file__).with_name("multi_bl.S"), executable)
    del env["QEMU_SCOPT_SEALED_RANGES"], env["QEMU_SCOPT_SEALED_TRACE"]
    cache = root / "raw.sc"
    with_cache = command(cache)
    no_file = with_cache.copy()
    accel = no_file.index("-accel") + 1
    no_file[accel] = no_file[accel].split(",supercache=")[0]

    # Break at the first generated call to the ordinary helper. The guest must
    # reach it with the loader's selected binding and then finish normally.
    script = root / "no-file.gdb"
    script.write_text("""set pagination off
set disable-randomization on
tbreak *tcg_lookup_no_file
run
if $pc != (void *)tcg_lookup_no_file || helper_info_lookup_tb_ptr.func != (void *)tcg_lookup_no_file
  quit 1
end
continue
""")
    run(["gdb", "-nx", "-q", "-batch", "-x", script, "--args", *no_file[3:]], env)

    profile = root / "lookup.qprof"
    rejected = subprocess.run(no_file, env=env | {"QEMU_SC_PROFILE": str(profile)},
                              capture_output=True, text=True, timeout=20)
    assert rejected.returncode and "no supercache is configured" in rejected.stderr
    run(with_cache, env)
    run(with_cache, env | {"QEMU_SC_PROFILE": str(profile)})
    result = read_qprof(profile)
    assert result.header.clean_exit and result.header.loaded_record_count > 0
    hits = sum(phase.lookup_hits for tb in result.tbs for phase in tb.phases)
    assert hits > 0
    return hits


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        hits = check(args.qemu.resolve(strict=True), Path(directory))
        print(f"No-file helper executed. Cache replay recorded {hits} indirect lookup hits.")
