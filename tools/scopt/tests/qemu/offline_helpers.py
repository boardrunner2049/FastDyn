"""Capture and replay Cortex-M4 helper calls through SCOPT's public linker."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import tempfile

from scopt.formats.bundle_v1 import runtime_identity
from scopt.canon import sha256_id
from scopt.formats.sc_records import read_sc
from scopt.helper_tail import prepare_helper_tails
from scopt.helper_spec import captured_helper_spec
from scopt.helper_spec.offline import prepare_offline_helpers
from scopt.importer.import_cache import import_snapshot, open_compiler_snapshot
from scopt.link import B3Plan
from scopt.model.snapshot import WorkingSet
from scopt.validate import package_b3


def check_link(snap, result, qemu, runtime, solver, stats):
    from scopt.formats.envlayout_v1 import find_envlayout
    from scopt.importer.import_cache import open_snapshot
    from scopt.validate_sym.link_check import certify_link

    options = dict(helper_capture=open_snapshot(snap.path), layout=find_envlayout(runtime["qemu_sha256"]),
                   helper_proof_python=solver, qemu=qemu)
    checked = certify_link(snap, result.link, **options)
    assert not checked.rejected, checked.failures()
    calls = sum(len(v.to_json().get("data", {}).get("helper_calls", ())) for _, v in checked.equiv)
    assert calls == stats["stats"]["public_sites"] > 0
    return options


def check_mixed_link(snap, result, qemu, runtime, work, options):
    from scopt.validate_sym.link_check import certify_link

    automatic = package_b3(snap, B3Plan(), work / "automatic", runtime=runtime,
                           candidate_id=sha256_id(b"mixed-control"),
                           offline_helpers=prepare_offline_helpers(snap, qemu))
    assert automatic.status == "published", automatic.reason
    controls = {u.uid: u for u in automatic.link.units}
    mixed = [u for u in result.link.units if u.rebound_helper_slots and
             set(u.rebound_helper_slots) < set(controls[u.uid].rebound_helper_slots)]
    assert mixed, "fixture has no caller containing both accepted and unverified helper slots"
    for caller in mixed:
        units = tuple(controls[u.uid] if u.uid == caller.uid else u for u in result.link.units)
        report = certify_link(snap, replace(result.link, units=units), **options)
        assert report.rejected and any("helper_v7m_mrs" in message for message in report.failures())


def exercise(qemu, work, case="shift", solver=None):
    forwarding = case in ("forwarding", "mixed", "placed")
    source = "helper-tail-arguments.S" if forwarding else "helper-specialized-shl.S"
    marker = "LOOP-DONE" if forwarding else "PASS shl x=1 48 calls"
    obj, elf = work / "guest.o", work / "guest.elf"
    asm_options = ["--defsym", "MIXED_HELPERS=1"] if case in ("mixed", "placed") else []
    subprocess.run(["arm-none-eabi-as", *asm_options, Path(__file__).with_name(source), "-o", obj], check=True)
    subprocess.run(["arm-none-eabi-ld", "-Ttext=0x08004000", "-e", "reset", obj, "-o", elf], check=True)
    cache, capture = work / "control.sc", work / "cold.scm"
    argv = ["setarch", "x86_64", "-R", qemu, "-M", "cortexm,memory-backend=ram0",
            "-cpu", "cortex-m4", "-m", "32M", "-object", "memory-backend-ram,id=ram0,size=32M",
            "-global", "cortexm-soc.ram_baseaddr0=0x20000000", "-global", "armv7m.init-nsvtor=0x08004000",
            "-display", "none", "-icount", "shift=4,sleep=off,align=off", "-semihosting-config",
            "enable=on,target=native", "-kernel", elf]
    def run(path, env):
        proc = subprocess.run([*argv, "-accel", f"tcg,thread=single,tb-size=32,supercache={path}"],
                              env=os.environ | env, input="xxx" if forwarding else None,
                              capture_output=True, text=True, check=True, timeout=30)
        assert marker in proc.stderr + proc.stdout, proc.stderr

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
    if case == "placed":
        layout = WorkingSet(snap, sections={"hot": tuple(u.uid for u in reversed(snap.units()))})
        options = dict(placement=layout, helper_tails=prepare_helper_tails(snap, qemu))
    else:
        options = dict(offline_helpers=prepare_offline_helpers(snap, qemu, proof_python=solver))
    result = package_b3(snap, B3Plan(), work / "package",
                        candidate_id=sha256_id(f"offline-{case}-fixture".encode()), runtime=runtime,
                        **options)
    assert result.status == "published", result.reason
    stats = result.fold_helper_tails if case == "placed" else result.specialize_helper_calls
    assert stats["stats"]["public_sites"] > 0, stats
    if case == "placed":
        assert all(unit.moved for unit in result.link.units)
        if solver:
            check_link(snap, result, qemu, runtime, solver, stats)
    candidate = Path(result.artifact_dir) / "cache.sc"
    restore = work / "restore.json"
    run(candidate, {"QEMU_SC_RESTORE_STATS": str(restore)})
    restored = json.loads(restore.read_bytes())
    assert restored["records_validated"] == len(snap.units()), restored
    if forwarding:
        targets = stats["stats"]["destinations"]
        assert targets.get("float32_mul") == stats["stats"]["wrappers"]["helper_vfp_muls"] > 0
        assert targets.get("float32_div") == stats["stats"]["wrappers"]["helper_vfp_divs"] > 0
        if case == "mixed" and solver:
            assert any("helper_v7m_mrs" in key for key in stats["stats"]["refusals"])
            assert "helper_v7m_mrs" not in stats["stats"]["wrappers"]
            options = check_link(snap, result, qemu, runtime, solver, stats)
            check_mixed_link(snap, result, qemu, runtime, work, options)
        print(targets)
        return
    assert stats["stats"]["wrappers"]["helper_shl_cc"] > 0, stats
    symbol = "scopt_spec_helper_shl_cc_a1_i32_1"
    script = work / "hits.gdb"
    script.write_text(f"set pagination off\nset $hits=0\nset $syncs=0\nbreak *{symbol}\n"
                      "commands\nsilent\nset $hits=$hits+1\ncontinue\nend\n"
                      "break fdatasync\ncommands\nsilent\nset $syncs=$syncs+1\ncontinue\nend\nrun\n"
                      'printf "specialized calls=%d syncs=%d\\n", $hits, $syncs\n')
    for path, expected, syncs in ((work / "fresh.sc", 0, 1), (cache, 0, 0), (candidate, 48, 0)):
        result = subprocess.run(["gdb", "-nx", "-batch", "-x", script, "--args", *argv[3:],
                                 "-accel", f"tcg,thread=single,tb-size=32,supercache={path}"],
                                capture_output=True, text=True, check=True, timeout=45)
        assert f"specialized calls={expected} syncs={syncs}\n" in result.stdout, result.stdout
        assert "PASS shl x=1 48 calls" in result.stderr + result.stdout

    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path, help="Capturing executable with a passive catalog for the fixture")
    parser.add_argument("--case", choices=("shift", "forwarding", "mixed", "placed"), default="shift")
    parser.add_argument("--prove-helper-calls", type=Path, metavar="SOLVER_PYTHON")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        exercise(args.qemu.resolve(strict=True), Path(tmp), args.case, args.prove_helper_calls)
