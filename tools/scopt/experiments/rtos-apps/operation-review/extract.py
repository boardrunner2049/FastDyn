"""Rebuild samples.csv from the raw trial directories in the evidence archive."""
import argparse
import csv
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from operation_review import windows


def extract(trial_root, out):
    csv_out = csv.writer(out, lineterminator="\n")
    csv_out.writerow("campaign firmware core block position order arm window vcpu_ns".split())
    for campaign, boards in [("campaign", ("zephyr", "bearssl", "wolfssl", "nuttx", "nuttx-size")),
                             ("replication", ("bearssl", "wolfssl"))]:
        for app in boards:
            directory = trial_root/campaign/(app+"-review")/"timing"
            trials = sorted(directory.glob("*/result.json"))
            if len(trials) != 72:
                raise ValueError(f"{directory}: expected 72 completed trials, found {len(trials)}")
            for result in trials:
                trial = result.parent
                core, block, pos, arm = trial.name.split("-")
                console = (trial/"console.log").read_text(errors="replace")
                if "supercache: discarding" in console:
                    raise ValueError(f"Rejected cache in {trial}")
                spans = windows(app+"-review", console)
                order = ("reverse" if "ORDER reverse" in console else "forward") if app == "nuttx" else "fixed"
                times = json.loads(result.read_text())
                events = list(struct.iter_unpack("=QQQ", (trial/"clock.bin").read_bytes()))
                markers = list(struct.iter_unpack("<IIII", (trial/"markers.bin").read_bytes()))
                ids = list(range(1, 2 + max(hi for _, hi in spans.values())))
                if [e[0] for e in events] != ids or len({e[1] for e in events}) != 1:
                    raise ValueError(f"Invalid vCPU event sequence in {trial}")
                if markers != [(0x54505041, 0x31454D49, i, 0xA713B99E) for i in ids]:
                    raise ValueError(f"Invalid guest markers in {trial}")
                ns = {name: events[hi][2] - events[lo][2] for name, (lo, hi) in spans.items()}
                if times != ns or min(ns.values()) <= 0:
                    raise ValueError(f"Duration mismatch in {trial}")
                for name, value in ns.items():
                    csv_out.writerow([campaign, app, core, block, pos, order, arm, name, value])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial_root", type=Path)
    extract(parser.parse_args().trial_root, sys.stdout)
