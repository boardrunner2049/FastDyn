"""Run the same register-provider tests against one or more built FastDyn plugins."""

from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python check.py PATH_TO_LIBFASTDYN.so [...]")
    with tempfile.TemporaryDirectory() as tmp:
        checker = Path(tmp) / "check"
        glib = subprocess.check_output(["pkg-config", "--cflags", "--libs", "glib-2.0"], text=True).split()
        subprocess.run(["cc", "-O2", "-rdynamic", str(Path(__file__).with_suffix(".c")),
                        "-o", checker, "-pthread", "-ldl", "-Wl,--no-as-needed", "-lm", *glib], check=True)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        for name in sys.argv[1:]:
            plugin = Path(name).resolve()
            subprocess.run([checker, plugin, "ok"], check=True)
            for failure in ("error", "empty", "short-low", "short-high"):
                result = subprocess.run([checker, plugin, failure], capture_output=True, text=True)
                assert result.returncode == -signal.SIGABRT, (result.returncode, result.stderr)
                assert "count > offset + 3" in result.stdout + result.stderr


if __name__ == "__main__":
    main()
