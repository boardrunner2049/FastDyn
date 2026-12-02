"""Build pinned NuttX applications and declare reproducible NSH workloads."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

from fastdyn import paths
from build_corpus import SOURCES


EXERCISES = {
    "json": (["json"] * 10, [r'"City":\s+"SUNNYVALE"'] * 20),
    "lua": (["lua -e 'local t={};for i=1,100 do t[i]={i} end;print(#t)'"] * 10, ["^100$"] * 10),
    "pipe": (["pipe"], ["pipe_main: PIPE redirection test PASSED", "pipe_main: PIPE test PASSED"]),
    "popen": (["popen"], ['Calling popen', "End of data", "Calling pclose"]),
    "system": (["system"], ['Calling system', "system returned: 0"]),
    "helloxx": (["helloxx"], ["dynamically constructed instance", "Hello, World!!", "Destructor"]),
    "shm": (["shm_test"], ["Producer Wrote to SHM: HelloWorld!", "Consumer Read from SHM: HelloWorld!"]),
    "tiff": (["tiff", "ls -l /tmp"], [r"198904 result\.tif"]),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=lambda p: Path(p).resolve(), help="parent of pinned nuttx/ and apps/")
    parser.add_argument("output", type=lambda p: Path(p).resolve())
    parser.add_argument("--reuse-build", action="store_true", help="inventory an already built recipe configuration")
    args = parser.parse_args()
    source = args.sources / "nuttx"
    args.output.mkdir(parents=True, exist_ok=False)
    revisions = {}
    for name in ("nuttx", "apps"):
        revisions[name] = subprocess.check_output(
            ["git", "-C", str(args.sources / name), "rev-parse", "HEAD"], text=True).strip()
        if revisions[name] != SOURCES[name][1]:
            raise ValueError(f"{name}: expected pinned revision {SOURCES[name][1]}")
    fragment = paths.repo_root() / "benchmarks/heap_profile/nuttx_apps.config"
    commands = []

    def run(command):
        commands.append([str(arg) for arg in command])
        subprocess.run(commands[-1], cwd=source, check=True)

    if not args.reuse_build:
        run(["make", "distclean"])
        run(["bash", "tools/configure.sh", "-l", "qemu-armv7a:nsh"])
        # Let NuttX's make target supply its Kconfig environment and resolve dependencies.
        keys = {line.split("=", 1)[0] for line in fragment.read_text().splitlines()}
        config = source / ".config"
        lines = [line for line in config.read_text().splitlines()
                 if not ((match := re.match(r"(?:# )?(CONFIG_\w+)(?:=| is not set)", line))
                         and match[1] in keys)]
        config.write_text("\n".join(lines) + "\n" + fragment.read_text())
        run(["make", "olddefconfig"])
        configured = set((source / ".config").read_text().splitlines())
        missing = [line for line in fragment.read_text().splitlines()
                   if line.startswith("CONFIG_") and line not in configured]
        if missing:
            raise ValueError(f"required application configuration did not take effect: {missing}")
        run(["make", "-j4"])
    binary = args.output / "nuttx.elf"
    shutil.copy2(source / "nuttx", binary)
    shutil.copy2(source / ".config", args.output / ".config")
    sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    cases = [dict(application=f"apps/{name}", configuration="qemu-armv7a:nsh+applications",
                  family="NuttX", cohort="upstream_application", board="qemu-armv7a",
                  build_status="built", binary=str(binary), binary_sha256=sha(binary),
                  config_sha256=sha(args.output / ".config"), commands=cmd, prompt="nsh> ",
                  harness="console", harness_config=dict(type="multi_line", ordered=True, regex=regex))
             for name, (cmd, regex) in EXERCISES.items()]
    data = dict(schema="fastdyn.heap_application_inventory/1", source_revisions=revisions,
                sources=str(args.sources), commands=commands, config_fragment_sha256=sha(fragment),
                compiler=subprocess.check_output(["arm-none-eabi-gcc", "--version"], text=True),
                applications=cases, firmware_builds=1,
                selection="eight named upstream workloads in one firmware; includes boot in every run",
                excluded=["userfs: missing supported configuration", "ustream/udgram: colliding builtin names",
                          "poll/stat/minibasic: built but not exercised"])
    (args.output / "inventory.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
