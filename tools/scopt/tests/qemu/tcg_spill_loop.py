#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Measure call chaining for a six-instruction VFP caller with a genuine TCG spill."""
import argparse
from dataclasses import replace
import json
import math
from pathlib import Path
import subprocess
import statistics
import sys
import tempfile

from scopt.canon import sha256_file
from scopt.formats.sc_records import write_sc
from scopt.link import LinkResultV2, UnitLink, lookup_tails
from scopt.memory_bl import _bind_memory_layout, _refusal, chain_spill_public
from scopt.memory_bl_contract import reviewed_elf_helpers, reviewed_fp_helpers
from scopt.multi_bl import _guest_transfer

from multi_bl import captured_fixture, setup_guest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "trebuchet/experiments/firmware_index"))
from compare import sample  # Same semihosting gates and vCPU running-time clock as the lookup loop.


def compare(executable, iterations):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        elf, syms, _, _ = setup_guest(root, Path(__file__).with_suffix(".S"), executable,
                                      assembler_options=("--defsym", f"iter={iterations}"))
        capture, scm = root / "capture.sc", root / "capture.scm"
        replay = {"QEMU_SCOPT_SEALED_RANGES": "8004400-8004402,8004800-8004802",
                  "QEMU_SCOPT_SEALED_TRACE": str(root / "coverage")}
        sample(executable, elf, "on", cache=capture, replay=replay | {"QEMU_SC_CAPTURE": str(scm)})
        source, units, multi = captured_fixture(capture, scm, syms, elf, executable, source_icount=6)
        binding = _bind_memory_layout(multi, executable, reviewed_elf_helpers(executable, multi.lookup),
                                      fp_helpers=reviewed_fp_helpers(executable, multi.lookup))
        guest = _guest_transfer(source, binding.image, binding.source.header.target_page_bits,
                                single=False, kind="fp_call")
        tail, = lookup_tails(source)
        assert guest is not None and _refusal(source, tail, binding, guest, fp=True) == "unproved_native_effect"
        link = LinkResultV2(ok=True, header=binding.source.header, units=tuple(
            UnitLink(u.uid, u.slot, u.tb_offset, u.tb_offset, u.record, u.code + u.search) for u in units))
        write_sc(root / "off.sc", link.header, [(u.record, u.body) for u in link.units])
        edits = chain_spill_public(link, replace(binding, chain_spills=True))
        assert edits["affected"] == [source.uid] and edits["relocated_public_sites"] == 0, edits
        write_sc(root / "on.sc", link.header, [(u.record, u.body) for u in link.units])

        cases = []
        stats = root / "restore.json"
        order = ["off/on", "on/off", "on/off", "off/on"] * 4
        for arms in order:
            obs = {}
            for arm in arms.split("/"):
                work = root / "replay.sc"
                subprocess.run(["cp", "--reflink=auto", "--sparse=always", root / f"{arm}.sc", work], check=True)
                stats.unlink(missing_ok=True)
                elapsed = sample(executable, elf, "on", cache=work,
                                 replay=replay | {"QEMU_SC_RESTORE_STATS": str(stats)})
                restore = json.loads(stats.read_bytes())
                assert restore["records_validated"] == len(units)
                obs[arm] = {"vcpu_ns": elapsed, "installed_links": restore["direct_bl_links_installed"]}
            assert obs["on"]["installed_links"] == obs["off"]["installed_links"] + 1
            cases.append(obs)
        ratios = [math.log(row["off"]["vcpu_ns"] / row["on"]["vcpu_ns"]) for row in cases]
        mu = statistics.mean(ratios)
        margin = 2.131449546 * statistics.stdev(ratios) / math.sqrt(len(cases))
        return {"guest_sha256": sha256_file(elf), "qemu_sha256": sha256_file(executable), "iterations": iterations,
                "source": source.uid, "edit_digest": edits["edit_digest"], "order": order, "pairs": cases,
                "gain_pct": [100 * math.expm1(v) for v in (mu, mu - margin, mu + margin)]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("qemu", type=Path)
    parser.add_argument("--iterations", type=int, default=4_000_000)
    args = parser.parse_args()
    if not 1 <= args.iterations <= 0x7fffffff:
        parser.error("--iterations must be in [1, 2147483647]")
    print(json.dumps(compare(args.qemu.resolve(strict=True), args.iterations), indent=2))
