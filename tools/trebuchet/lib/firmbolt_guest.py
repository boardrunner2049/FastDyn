"""Verify FirmBOLT's emulator profile and the ELF identities in its O4 receipt."""
import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_emu_guest(source, output):
    receipt = json.loads(Path(f"{output}.rtos.json").read_bytes())
    if receipt.get("o4_profile") != "emu":
        raise ValueError(f"{output}: expected a FirmBOLT -O4-emu receipt")
    if receipt.get("stage", {}).get("input_sha256") != digest(source):
        raise ValueError(f"{source}: original firmware differs from the FirmBOLT receipt")
    if receipt.get("native_stage", {}).get("output_sha256") != digest(output):
        raise ValueError(f"{output}: optimized firmware differs from the FirmBOLT receipt")
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    verify_emu_guest(args.source, args.output)
