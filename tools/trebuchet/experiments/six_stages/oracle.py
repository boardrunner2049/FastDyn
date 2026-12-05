"""Collect result words on distro QEMU and verify each case on the clean FastDyn pin."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "o4_fixed_point"))
from stages import dump, fastdyn, prepare
from stock_oracle import collect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("corpus", "launch", "qemu", "fastdyn", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--split", choices=("train", "final"), required=True)
    parser.add_argument("--workload", action="append")
    args = parser.parse_args()
    oracle = collect(args)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("QEMU_SC", "QEMU_TB_", "QEMU_TCG_"))}
    verified = 0
    with tempfile.TemporaryDirectory() as tmp:
        for name, records in oracle["workloads"].items():
            spec = prepare(args.launch, name, [], False, records, "", reference_qemu=args.fastdyn)
            for number, row in records["inputs"].items():
                path = args.corpus / "inputs" / args.split / name / f"{args.split}-{number}.bin"
                fastdyn(spec, "fastdyn", name, path, row["words"], Path(tmp), env, False)
                verified += 1
    oracle.update(matches_fastdyn=True, verified_cases=verified,
                  verification="Uncached clean-pin FastDyn, identical executable, input and result words.")
    dump(args.out, oracle)


if __name__ == "__main__":
    main()
