"""Check fresh compilation and bare SC7 replay with a model-bound M4 NZCV catalog."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from multi_bl import setup_guest

SYMBOL = "scopt_spec_helper_cpsr_write_a2_i32_f0000000"
PASS = "helper-model-pass"


def check(qemu, root):
    _, _, command, env = setup_guest(root, Path(__file__).with_suffix(".S"), qemu)
    env = {k: v for k, v in env.items() if not k.startswith("QEMU_SC")}
    cache = root / "bare.sc"

    def run(label, cpu, *, enabled=True, cached=False, expect=True, immutable=False, dsp=True):
        args = command(cache)
        args[args.index("-cpu") + 1] = cpu
        if not cached:
            args[-1] = args[-1].partition(",supercache=")[0]
        if not dsp:
            args.extend(["-global", "armv7m.dsp=off"])
        emissions = root / f"{label}-emissions.json"
        restore = root / f"{label}-restore.json"
        settings = env | {"QEMU_TCG_HELPER_SPECIALIZE": "on" if enabled else "off",
                          "QEMU_TCG_HELPER_SPECIALIZE_STATS": str(emissions),
                          "QEMU_SC_RESTORE_STATS": str(restore)}
        if immutable:
            settings["QEMU_SC_IMMUTABLE_FIRMWARE"] = "1"
        result = subprocess.run(args, env=settings, capture_output=True, text=True, timeout=20)
        output = result.stdout + result.stderr
        if not expect:
            assert result.returncode and PASS not in output and "TCG helper catalog requires" in output, output
            return None
        assert result.returncode == 0 and PASS in output, output
        return json.loads(emissions.read_bytes()), restore

    def emitted(stats):
        return sum(v["emitted"] for v in stats["variants"] if v["symbol"] == SYMBOL)

    stats, _ = run("fresh", "cortex-m4")
    assert emitted(stats) > 0, stats
    run("fresh-wrong-features", "cortex-m4", dsp=False, expect=False)
    run("fresh-wrong-type", "cortex-m3", expect=False)
    stats, _ = run("capture", "cortex-m4", cached=True)
    assert emitted(stats) > 0, stats
    stats, receipt = run("restore", "cortex-m4", cached=True)
    assert emitted(stats) == 0, stats
    assert json.loads(receipt.read_bytes())["guest_hash_checks"] > 0
    run("restore-wrong-features", "cortex-m4", dsp=False, cached=True, expect=False)
    run("immutable-wrong-features", "cortex-m4", dsp=False, cached=True,
        immutable=True, expect=False)
    stats, _ = run("ordinary-fallback", "cortex-m4", dsp=False, enabled=False, cached=True)
    assert not stats["enabled"] and emitted(stats) == 0, stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", type=Path, required=True)
    with TemporaryDirectory() as temp:
        check(parser.parse_args().qemu.resolve(strict=True), Path(temp))
    print("Fresh and restored model-bound helper checks passed.")
