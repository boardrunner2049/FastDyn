"""Replay the same Cortex-M4 shift test before and after SCOPT links its helper."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from scopt.formats.bundle_v1 import runtime_identity
from scopt.formats.sc_records import read_sc, write_sc
from scopt.helper_spec import captured_helper_spec
from scopt.helper_spec.offline import prepare_offline_helpers, specialize_helper_calls
from scopt.importer.import_cache import import_snapshot, open_compiler_snapshot
from scopt.link import LinkResultV2, UnitLink


def exercise(qemu, work):
    obj, elf = work / "shl.o", work / "shl.elf"
    subprocess.run(["arm-none-eabi-as", Path(__file__).with_name("helper-specialized-shl.S"), "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", obj, "-o", elf], check=True)
    cache, capture = work / "control.sc", work / "cold.scm"
    argv = ["setarch", "x86_64", "-R", qemu, "-M", "cortexm,memory-backend=ram0",
            "-cpu", "cortex-m4", "-m", "32M", "-object", "memory-backend-ram,id=ram0,size=32M",
            "-global", "cortexm-soc.ram_baseaddr0=0x20000000", "-global", "armv7m.init-nsvtor=0x08004000",
            "-display", "none", "-icount", "shift=4,sleep=off,align=off", "-semihosting-config",
            "enable=on,target=native", "-kernel", elf]
    def run(path, env):
        proc = subprocess.run([*argv, "-accel", f"tcg,thread=single,tb-size=32,supercache={path}"],
                              env=os.environ | env, capture_output=True, text=True, check=True, timeout=30)
        assert "PASS shl x=1 48 calls" in proc.stderr + proc.stdout, proc.stderr

    # Even explicitly setting the retired options must yield generic machine code.
    run(cache, {"QEMU_TB_DIRECT_BL": "on", "QEMU_TCG_HELPER_SPECIALIZE": "on", "QEMU_SC_CAPTURE": str(capture)})
    runtime = runtime_identity(qemu=qemu, plugin=None, config_text="", sc_header=read_sc(cache).header)
    identity = work / "runtime.json"
    identity.write_text(json.dumps(runtime))
    imported = import_snapshot(sc=str(cache), scms=[str(capture)], firmware=elf, runtime_identity=identity,
                               store=work / "store")
    snap = open_compiler_snapshot(imported.store_dir)
    assert not captured_helper_spec(snap.run_info)
    assert all(not (h.symbol or "").startswith("scopt_spec_") for u in snap.units() for h in u.bindings.helpers)
    link = LinkResultV2(ok=True, header=snap.header, units=tuple(
        UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in snap.units()))
    stats = specialize_helper_calls(link, prepare_offline_helpers(snap, qemu))
    assert stats["wrappers"].get("helper_shl_cc", 0) > 0, stats
    candidate = work / "optimized.sc"
    write_sc(candidate, snap.header, [(u.record, u.body) for u in link.units])
    restore = work / "restore.json"
    run(candidate, {"QEMU_SC_RESTORE_STATS": str(restore)})
    restored = json.loads(restore.read_bytes())
    assert restored["records_validated"] == len(link.units), restored
    symbol = "scopt_spec_helper_shl_cc_a1_i32_1"
    script = work / "hits.gdb"
    script.write_text(f"set pagination off\nset $hits=0\nbreak *{symbol}\n"
                      "commands\nsilent\nset $hits=$hits+1\ncontinue\nend\nrun\n"
                      'printf "specialized calls=%d\\n", $hits\n')
    for path, expected in ((cache, 0), (candidate, 48)):
        result = subprocess.run(["gdb", "-nx", "-batch", "-x", script, "--args", *argv[3:],
                                 "-accel", f"tcg,thread=single,tb-size=32,supercache={path}"],
                                capture_output=True, text=True, check=True, timeout=45)
        assert f"specialized calls={expected}\n" in result.stdout, result.stdout
        assert "PASS shl x=1 48 calls" in result.stderr + result.stdout

    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, help="Executable with a passive shl_cc(x=1) helper catalog")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(args.qemu.resolve(strict=True), Path(tmp))
