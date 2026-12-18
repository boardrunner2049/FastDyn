"""Map guest markers to vCPU windows and validate each operation's result."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
SERVICES = {
    "bearssl-review": ("first", "session32", "file"),
    "wolfssl-review": ("first", "session32", "file"),
    "zephyr-review": ("cert-first", "cert-repeat", "cert-parse", "cert-verify", "fs-first", "fs-remount", "fs-mounted"),
}
SIZE_JOBS = ("sha-small", "sha-large", "gzip-large", "gzip-small", "MiniUnz-small", "MiniUnz-large", "LZF-large", "LZF-small")
SIZE_DIGESTS = {"small": "e2e8e31c4e10f44576c79345e76060591dbb3eef6ce14e006afc8a373caa9593",
                "large": "49d01476c12dacecef55c4b02dc7080c743325880081f332701f682ca840262c"}
BOARDS = {*SERVICES, "nuttx-review", "nuttx-size-review"}


def windows(board, console):
    lines = console.splitlines()
    if "ALLDONE" not in lines or any("CMDERR" in line or line.startswith("FAIL ") for line in lines):
        raise ValueError("Incomplete run or failed guest command")
    result = {"empty": (0, 1)}
    if board == "nuttx-size-review":
        parts = re.split(r"(?m)^(PRIME|SIZE) ([\w-]+)\n", "\n".join(lines))
        expected = [("PRIME", f"{app}-small") for app in ("sha", "gzip", "MiniUnz", "LZF")]
        expected += [("SIZE", name) for name in SIZE_JOBS]
        if list(zip(parts[1::3], parts[2::3])) != expected:
            raise ValueError("Missing or reordered size control")
        for (_, name), output in zip(expected, parts[3::3], strict=True):
            if SIZE_DIGESTS[name.split("-")[1]] not in output:
                raise ValueError(f"File digest mismatch for {name}: {output}")
        for i, name in enumerate(SIZE_JOBS, 1):
            result[name] = (2*i, 2*i+1)
        return result
    if board in SERVICES:
        for i, name in enumerate(SERVICES[board], 1):
            if lines.count("PASS " + name) != 1:
                raise ValueError(f"Guest check failed for {name}")
            result[name] = (2*i, 2*i+1)
        return result
    jobs = json.loads((ROOT/"nuttx-jobs.json").read_text())
    digest = next(j["expect"] for j in jobs if j["name"] == "sha256sum")
    jobs.append({"name":"sha256sum-file", "expect":digest})
    unzip = next(j for j in jobs if j["name"] == "MiniUnz")
    jobs.append({"name":"MiniUnz-file", "verify":[*unzip["verify"], ["cat /data/unzip.log","extracting: zonedata"]]})
    ids = list(range(1, len(jobs)+1))
    if "ORDER reverse" in lines:
        ids.reverse()
    elif "ORDER forward" not in lines:
        raise ValueError("Missing execution order")
    parts = re.split(r"(?m)^APP (\d+)\n", "\n".join(lines))
    if list(map(int, parts[1::2])) != ids:
        raise ValueError("Missing or reordered command")
    for i, (index, output) in enumerate(zip(ids, parts[2::2], strict=True)):
        job = jobs[index-1]
        checks = [v for _,v in job.get("verify", [])]
        if "expect" in job:
            checks.append(job["expect"])
        if not checks or not all(c in output for c in checks):
            raise ValueError(f"Output check failed for {job['name']}")
        begin = 2+4*i
        result[job["name"]+"/command"] = (begin, begin+3)
        result[job["name"]+"/body"] = (begin+1, begin+2)
    return result
