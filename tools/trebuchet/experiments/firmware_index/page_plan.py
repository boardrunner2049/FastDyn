"""Rank 2 MiB regions of the Cortex-M firmware PC index using an scopt training profile."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scopt.formats.profile_v1 import read_profile
from scopt.formats.sc_records import read_sc
from scopt.formats.sealed_firmware import sha256_file


BASE_PAGE = 4096
HUGE_PAGE = 2 * 1024 * 1024


def plan(optimization, profile_path, base, span, budget, retained_pages, excluded_passes):
    if base % 2 or not 0 < span <= 16 * 1024 * 1024:
        raise ValueError("expected an even Thumb firmware base and a span of at most 16 MiB")
    if budget < 0 or not 0 <= retained_pages <= HUGE_PAGE // BASE_PAGE:
        raise ValueError("invalid region budget or per-region base-page allowance")

    receipt = json.loads(optimization.read_bytes())
    if receipt.get("status") != "published" or receipt.get("downgraded"):
        raise ValueError("use a published optimization receipt")
    folder = Path(receipt["artifact_dir"])
    cache_file = folder / "cache.sc"
    expected = dict(line.split(maxsplit=1)[::-1] for line in
                    (folder / "MANIFEST.sha256").read_text().splitlines())
    for name in ("cache.sc", "bundle.json", "profiles.json"):
        if sha256_file(folder / name) != "sha256:" + expected[name]:
            raise ValueError(f"published artifact digest mismatch for {name}")
    profile = read_profile(profile_path).doc
    bundle = json.loads((folder / "bundle.json").read_bytes())
    used = json.loads((folder / "profiles.json").read_bytes())["profiles"]
    if bundle["bundle_id"] != profile["bundle_id"] or not any(
            p["verdict"] == "used" and p["profile_id"] == profile["profile_id"] for p in used):
        raise ValueError("training profile does not match the selected artifact")

    cache = read_sc(cache_file, strict=True)
    pcs = dict(zip(cache.unit_ids(), (cache.records[s].pc for s in cache.valid_slots), strict=True))
    excluded = set()
    for name in excluded_passes:
        excluded.update(receipt[name]["affected"])
    hits = Counter()
    for edge in profile["edges"]:
        src, dst = edge["src"], edge["dst"]
        if (edge["phase"] == 1 and edge["kind"] == "lookup_hit" and edge["status"] == "exact"
                and not edge["flags"] and src in pcs and src not in excluded and dst in pcs):
            pc = pcs[dst]
            if base <= pc < base + span and pc % 2 == 0:
                hits[pc] += edge["count"]

    pages = defaultdict(Counter)
    for pc, count in hits.items():
        byte_offset = ((pc - base) // 2) * 8  # Eight-byte TB pointers on the measured x86-64 host.
        region, offset = divmod(byte_offset, HUGE_PAGE)
        pages[region][offset // BASE_PAGE] += count
    rows = []
    for region, base_pages in pages.items():
        counts = sorted(base_pages.values(), reverse=True)
        rows.append({"region": region, "base_pages": len(counts), "visits": sum(counts),
                     "remaining_visits": sum(counts[retained_pages:])})
    rows.sort(key=lambda r: (-r["remaining_visits"], r["region"]))
    chosen = [r["region"] for r in rows if r["remaining_visits"]][:budget]
    return {"setting": f"mask:{sum(1 << i for i in chosen):#x}", "profile": profile["profile_id"],
            "residual_training_hits": hits.total(), "distinct_target_pcs": len(hits),
            "distinct_base_pages": sum(map(len, pages.values())), "regions": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("optimization", type=Path)
    parser.add_argument("profile", type=Path)
    parser.add_argument("--firmware-base", required=True, type=lambda s: int(s, 0))
    parser.add_argument("--firmware-span", required=True, type=lambda s: int(s, 0))
    parser.add_argument("--region-budget", default=2, type=int)
    parser.add_argument("--retained-base-pages", default=64, type=int)
    parser.add_argument("--exclude-pass", action="append", default=[],
                        help="Optimization receipt key for a pass that chains complete lookup sources")
    args = parser.parse_args()
    result = plan(args.optimization, args.profile, args.firmware_base, args.firmware_span,
                  args.region_budget, args.retained_base_pages, args.exclude_pass)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
