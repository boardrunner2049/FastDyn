"""Build pinned upstream RTOS examples outside the checkout; never vendor firmware."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from fastdyn import paths


SOURCES = {
    "freertos": ("https://github.com/FreeRTOS/FreeRTOS-Kernel.git", "dbf70559b27d39c1fdb68dfb9a32140b6a6777a0"),
    "threadx": ("https://github.com/eclipse-threadx/threadx.git", "b2868c3d2849aab95d04cedcf8885d3f81798c86"),
    "chibios": ("https://github.com/ChibiOS/ChibiOS.git", "fd2e59c34878b1ef93ef5358f11fb5cc830027ff"),
    "zephyr": ("https://github.com/zephyrproject-rtos/zephyr.git", "413b789deb391d3a37d06b463288a5fe765ee57e"),
    "rtthread": ("https://github.com/RT-Thread/rt-thread.git", "4f7940167d172858e37373bc330c7093e8765d5b"),
    "nuttx": ("https://github.com/apache/nuttx.git", "7c95e3c613820adf9802ba2fea0806333c02a553"),
    "apps": ("https://github.com/apache/nuttx-apps.git", "036fe7668d81a02a9dc32cc18c31a8d74ee6fa4a"),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=lambda p: Path(p).resolve())
    parser.add_argument("--targets", nargs="+", default=[k for k in SOURCES if k != "apps"])
    args = parser.parse_args()
    root = paths.repo_root()
    args.output.mkdir(parents=True, exist_ok=True)
    binaries, records = {}, {}
    commands = []

    def run(command, cwd, **kwargs):
        command = [str(value) for value in command]
        commands.append(dict(argv=command, cwd=str(cwd)))
        subprocess.run(command, cwd=cwd, check=True, **kwargs)

    def checkout(name):
        url, pin = SOURCES[name]
        directory = args.output / name
        if not directory.exists():
            directory.mkdir()
            run(["git", "init", "-q"], directory)
            run(["git", "remote", "add", "origin", url], directory)
            run(["git", "fetch", "--depth", "1", "origin", pin], directory)
            run(["git", "checkout", "--detach", "FETCH_HEAD"], directory)
        actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=directory, text=True).strip()
        if actual != pin:
            raise RuntimeError(f"{directory}: expected {pin}, found {actual}; choose a fresh output directory")
        records[name] = dict(repository=url, revision=pin)
        return directory

    for target in args.targets:
        source = checkout(target)
        if target == "freertos":
            binary = args.output / "freertos-queues.elf"
            run(["bash", root / "tests/integration/heap_sanitizer/build-queue.sh", source, binary], root)
            led = args.output / "freertos-led"
            run(["bash", root / "tests/firmwares/freertos_stm32f429i_discovery/build.sh"], root,
                env=dict(os.environ, FREERTOS_KERNEL=str(source), OUT_DIR=str(led)))
            binaries["freertos-led"] = str(led / "freertos_stm32f429i_discovery.elf")
        elif target == "threadx":
            sample = source / "ports/cortex_m4/gnu/example_build"
            run(["bash", "build_threadx.sh"], sample)
            run(["bash", "build_threadx_sample.sh"], sample)
            binary = sample / "sample_threadx.out"
        elif target == "chibios":
            sample = source / "demos/various/RT-ARMCM4-GENERIC"
            run(["make", "-j4"], sample)
            binary = sample / "build/ch.elf"
        elif target == "zephyr":
            if not (args.output / ".west").exists():
                run([sys.executable, "-m", "west", "init", "-l", source], args.output)
            run([sys.executable, "-m", "west", "update", "cmsis", "cmsis_6"], source)
            for suffix, sample in [("", "samples/synchronization"),
                                   ("-zbus", "samples/subsys/zbus/dyn_channel")]:
                build = args.output / f"zephyr{suffix}-build"
                run(["cmake", "-S", source / sample, "-B", build, "-GNinja",
                     "-DBOARD=qemu_cortex_m3", "-DZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb",
                     "-DGNUARMEMB_TOOLCHAIN_PATH=/usr", f"-DPython3_EXECUTABLE={sys.executable}"],
                    source, env=dict(os.environ, ZEPHYR_BASE=str(source)))
                run(["ninja", "-C", build], source)
                binaries[f"zephyr{suffix}"] = str(build / "zephyr/zephyr.elf")
            binary = Path(binaries["zephyr"])
        elif target == "rtthread":
            sample = source / "bsp/qemu-vexpress-a9"
            run([sys.executable, "-m", "SCons", "-j4"], sample,
                env=dict(os.environ, RTT_ROOT=str(source), RTT_CC="gcc", RTT_EXEC_PATH="/usr/bin"))
            records[target]["generated_mac_header"] = (sample / "drivers/automac.h").read_text()
            binary = sample / "rtthread.elf"
        elif target == "nuttx":
            checkout("apps")
            run(["bash", "tools/configure.sh", "-l", "qemu-armv7a:nsh"], source)
            run(["make", "olddefconfig"], source)
            run(["make", "-j4"], source)
            binary = source / "nuttx"
        else:
            raise ValueError(f"unknown target {target}")
        binaries[target] = str(binary)
    records["binaries"] = {name: dict(path=path, sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest())
                           for name, path in binaries.items()}
    records["compiler"] = subprocess.check_output(["arm-none-eabi-gcc", "--version"], text=True)
    records["commands"] = commands
    (args.output / "binaries.json").write_text(json.dumps(binaries, indent=2) + "\n")
    (args.output / "build.json").write_text(json.dumps(records, indent=2) + "\n")


if __name__ == "__main__":
    main()
