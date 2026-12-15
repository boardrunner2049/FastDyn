"""Catch accidental inclusion of SuperCache or its optimizer hooks in normal builds."""
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def check(binary):
    symbols = subprocess.check_output(["nm", "--defined-only", binary], text=True)
    forbidden = re.compile(r"(?:sc[cp67]_|scopt_|tcg_sc|tcg_supercache|tb_supercache|"
                           r"fastdyn_(?:const_pc|fragment_|mmio_)|qemu_plugin_supercache_rehydrate)")
    linked = [line for line in symbols.splitlines() if forbidden.match(line.split()[-1])]
    if linked:
        raise RuntimeError(f"{binary} links cache/optimizer code:\n" + "\n".join(linked))
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "plain.sc"
        probe = subprocess.run([binary, "-M", "none", "-display", "none", "-accel",
                                f"tcg,supercache={cache}"], capture_output=True, text=True, timeout=10)
        if not (probe.returncode and "supercache" in probe.stderr and
                "not found" in probe.stderr and not cache.exists()):
            raise RuntimeError(f"expected {binary} to reject the cache property: {probe.stderr}")
    print(f"{binary}: cache modules absent, cache property rejected")


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        check(Path(arg).resolve(strict=True))
