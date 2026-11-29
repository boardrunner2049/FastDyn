"""Measure a WHOPR study on Linux using a case file with START/DONE and guest output oracles."""

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path


def measure(case, cache, stage, warm, diagnostic, timeout):
    shutil.copyfile(cache, stage)
    env = os.environ.copy()
    env.update(QEMU_SC_SEALED="1", QEMU_SC_TRUSTED="1")
    stats = stage.with_suffix(".stats.json")
    profile = stage.with_suffix(".qprof")
    for key in ("QEMU_SC_PROFILE", "QEMU_SC_V6_STATS", "QEMU_SC_V7_STATS"):
        env.pop(key, None)
    if warm:
        stats.unlink(missing_ok=True)
        env["QEMU_SC_V7_STATS"] = str(stats)
    if diagnostic:
        profile.unlink(missing_ok=True)
        env["QEMU_SC_PROFILE"] = str(profile)
    command = [word.replace("{cache}", str(stage)) for word in case["argv"]]
    if command == case["argv"]:
        raise ValueError("case needs a {cache} placeholder")
    argv = [
        "timeout",
        "--kill-after=2s",
        str(timeout),
        "setarch",
        "x86_64",
        "-R",
        *command,
    ]
    marks = []
    words = []
    messages = []
    with subprocess.Popen(
        argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as p:
        for line in p.stdout:
            now = time.monotonic_ns()
            s = line.decode(errors="replace").strip()
            if s in ("START", "DONE"):
                marks.append((s, now))
            elif re.fullmatch("[a-fA-F0-9]{128}", s):
                words.append(s)
            else:
                messages.append(s)
        status = p.wait()
    if status or [m for m, _ in marks] != ["START", "DONE"] or words != [case["words"]]:
        raise ValueError(
            f"guest validation failed ({status}, {words}, {marks}, {messages[-3:]})"
        )
    if warm:
        receipt = json.loads(stats.read_text())
        if not (
            receipt["loaded"]
            and receipt["mode"] == "trusted"
            and receipt["sc6_composed"]
        ):
            raise ValueError("QEMU failed to load the composed trusted cache")
        if not diagnostic and not receipt["trusted_region_activations"]:
            raise ValueError("WHOPR regions did not activate")
    return marks[1][1] - marks[0][1]


def summarize(rows, names, cases, blocks):
    times = {(r["case"], r["arm"], r["block"]): r["ns"] for r in rows}
    result = {}
    for name in names:
        samples = [
            [times[i, "O4", b] / times[i, name, b] for b in range(1, blocks + 1)]
            for i in cases
        ]
        rng = random.Random(2049)
        med = statistics.median
        gm = statistics.geometric_mean
        dist = sorted(
            gm(med(rng.choices(s, k=blocks)) for s in samples) for _ in range(16000)
        )
        result[name] = {
            "speedup": gm(map(med, samples)),
            "lo": dist[399],
            "hi": dist[15599],
            "per_input": list(map(med, samples)),
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--blocks", type=int, default=20)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--seed", default="confirm1")
    parser.add_argument(
        "--inliner",
        type=Path,
        help="independently rebuilt O4 cache with min_site_calls=1",
    )
    parser.add_argument(
        "names", nargs="+", help="study arm names, Inliner or Instrumentation"
    )
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text())
    if (
        len(set(args.names)) != len(args.names)
        or "O4" in args.names
        or not cases
        or args.blocks < 1
    ):
        parser.error("supply distinct candidates and at least one case and block")
    os.sched_setaffinity(
        0, {min(os.sched_getaffinity(0)) if args.cpu is None else args.cpu}
    )
    arms = {"O4": args.study / "identity" / "cache.sc"}
    for name in args.names:
        if name == "Inliner" and args.inliner is None:
            parser.error("Inliner needs --inliner")
        arms[name] = (
            args.inliner
            if name == "Inliner"
            else arms["O4"]
            if name == "Instrumentation"
            else args.study / name / "cache.sc"
        )
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    rng = random.Random(
        int.from_bytes(hashlib.sha256(args.seed.encode()).digest()[:4], "little")
    )
    rows = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp) / "staged.sc"
        for block in range(args.blocks + 1):
            indices = list(range(len(cases)))
            rng.shuffle(indices)
            for i in indices:
                order = list(arms)
                rng.shuffle(order)
                for name in order:
                    ns = measure(
                        cases[i],
                        arms[name],
                        stage,
                        block == 0,
                        name == "Instrumentation",
                        args.timeout,
                    )
                    rows.append(dict(block=block, case=i, arm=name, ns=ns))
            (out / "timings.json").write_text(json.dumps(rows))
    summary = summarize(rows, args.names, range(len(cases)), args.blocks)
    (out / "result.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
