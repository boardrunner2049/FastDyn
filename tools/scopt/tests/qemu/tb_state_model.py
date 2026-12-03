"""Exercise cold Cortex-M TB getter selection on a getter-only catalog and bare SC7."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from multi_bl import setup_guest

GETTERS = ("arm_get_tb_cpu_state", "scopt_arm_tb_state_live", "scopt_arm_tb_state_model")


def check_disabled(qemu, root):
    _, _, command, env = setup_guest(root, Path(__file__).with_name("multi_bl.S"), qemu)
    args = command(root / "none.sc")
    args[-1] = args[-1].partition(",supercache=")[0]
    settings = {k: v for k, v in env.items() if not k.startswith("QEMU_SC")}
    # A binary with the routing capability disabled can still use a normal helper catalog.
    for mode in ("original", "llvm-o3", "model"):
        result = subprocess.run(args, env=settings | {"QEMU_TCG_ARM_TB_STATE": mode},
                                capture_output=True, text=True, timeout=20)
        output = result.stdout + result.stderr
        if mode == "original":
            assert result.returncode == 0 and "scopt-multi-bl-pass" in output, output
        else:
            assert result.returncode and "requires a QEMU built with --enable-tcg-arm-tb-state" in output, output


def check(qemu, root):
    # This guest completes a real MPU/IRQ sequence and can also run on a Cortex-M3.
    _, _, command, env = setup_guest(root, Path(__file__).with_name("multi_bl.S"), qemu)
    env = {k: v for k, v in env.items() if not k.startswith("QEMU_SC")}
    cache = root / "bare.sc"

    def run(name, mode, expected, *, cpu="cortex-m4", helper=True, replay=False, dsp=True):
        args = command(cache)[3:]
        args[args.index("-cpu") + 1] = cpu
        if not replay:
            args[-1] = args[-1].partition(",supercache=")[0]
        if not dsp:
            args.extend(["-global", "armv7m.dsp=off"])
        receipt = root / f"{name}-restore.json"
        settings = env | {"QEMU_TCG_ARM_TB_STATE": mode,
                          "QEMU_TCG_HELPER_SPECIALIZE": "on" if helper else "off",
                          "QEMU_SC_RESTORE_STATS": str(receipt)}
        script = root / f"{name}.gdb"
        commands = ["set pagination off", "set confirm off", "set disable-randomization on",
                    "set print thread-events off", "set $used = 0"]
        for i, symbol in enumerate(GETTERS):
            commands.extend([f"break *{symbol}", "commands", "silent",
                             f"set $used = $used | {1 << i}", "disable $_hit_bpnum", "continue", "end"])
        commands += ["run " + shlex.join(list(map(str, args[1:]))), 'printf "GETTER_MASK=%d\\n", $used']
        script.write_text("\n".join(commands) + "\n")
        result = subprocess.run(["gdb", "-nx", "-batch", "-x", script, "--args", *args],
                                env=settings, capture_output=True, text=True, timeout=35)
        out = result.stdout + result.stderr
        assert result.returncode == 0 and "scopt-multi-bl-pass" in out, out
        expected_mask = 1 << GETTERS.index(expected)
        assert f"GETTER_MASK={expected_mask}\n" in out, out
        return json.loads(receipt.read_bytes()) if receipt.exists() else {}

    run("default", "original", GETTERS[0])
    run("emit", "model", GETTERS[2], replay=True)
    assert run("restore-live", "llvm-o3", GETTERS[1], replay=True)["guest_hash_checks"] > 0
    assert run("restore-model", "model", GETTERS[2], replay=True)["guest_hash_checks"] > 0
    assert run("restore-original", "original", GETTERS[0], replay=True)["guest_hash_checks"] > 0
    run("different-mask", "model", GETTERS[0], dsp=False, replay=True)
    run("different-type", "model", GETTERS[0], cpu="cortex-m3")
    run("disabled", "model", GETTERS[0], helper=False)
    args = command(cache)
    invalid = subprocess.run(args, env=env | {"QEMU_TCG_HELPER_SPECIALIZE": "on",
                                              "QEMU_TCG_ARM_TB_STATE": "invalid"}, capture_output=True)
    assert invalid.returncode and b"QEMU_TCG_ARM_TB_STATE" in invalid.stderr


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True,
                        help="QEMU with --tb-state-model cortex-m4 and portable helper variants")
    parser.add_argument("--disabled-qemu", type=Path, help="A build without --enable-tcg-arm-tb-state")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        check(args.qemu.resolve(strict=True), Path(temp))
        if args.disabled_qemu:
            check_disabled(args.disabled_qemu.resolve(strict=True), Path(temp))
    print("Passed all ARM getter selection and bare SC7 replay checks.")
