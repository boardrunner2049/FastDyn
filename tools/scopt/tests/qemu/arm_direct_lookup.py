"""Validate ordinary ARM TB getter routing on a real Cortex-M4 and QOM subclass."""
import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from multi_bl import setup_guest

OVERRIDE = "cortex-m4-getter-override"


def check(binary, direct, custom, root):
    fixture = Path(__file__).with_name("multi_bl.S")
    _, _, command, settings = setup_guest(root, fixture, binary)
    args = command(root / "unused.sc")
    args[-1] = args[-1].partition(",supercache=")[0]
    if custom:
        args[args.index("-cpu") + 1] = OVERRIDE

    settings = {k: v for k, v in settings.items() if not k.startswith("QEMU_SC")}
    result = subprocess.run(args, env=settings | {"QEMU_TCG_ARM_TB_STATE": "original"},
                            capture_output=True, text=True, timeout=30)
    output = result.stdout + result.stderr
    if direct and custom:
        assert result.returncode and "ARM direct TB lookup requires the original CPU class getter" in output, output
        assert "forwarded overridden getter" not in output and "scopt-multi-bl-pass" not in output
    else:
        assert result.returncode == 0 and "scopt-multi-bl-pass" in output, output
        assert ("direct-lookup-test: forwarded overridden getter" in output) == custom, output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for mode in ("off", "on"):
        parser.add_argument("--" + mode, type=Path, required=True)
        parser.add_argument("--" + mode + "-fixture", type=Path, required=True,
                            help="Same build with arm_direct_lookup_override.c linked as a test-only QOM CPU")
    arguments = parser.parse_args()
    with TemporaryDirectory() as temp:
        for mode in ("off", "on"):
            for custom in (False, True):
                root = Path(temp) / f"{mode}-{int(custom)}"
                root.mkdir()
                binary = getattr(arguments, mode + ("_fixture" if custom else "")).resolve(strict=True)
                check(binary, mode == "on", custom, root)
    print("Passed ARM direct lookup selection, including an actual overriding QOM subtype.")
