"""Check BOLT's model ELFs against the placement and control flow of two O4 caches."""

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

from elftools.elf.elffile import ELFFile
from scopt.formats.sc_records import read_sc
from scopt.formats.sc_semantic import read_semantic_payload
from scopt.formats.supercache import decode_directory, read_region_directory


def placements(cache):
    sc = read_sc(cache, strict=True)
    # The reader verifies the stored displacement of each internal branch.
    directory = decode_directory(read_region_directory(cache))
    semantic = read_semantic_payload(sc)
    if semantic.problem or semantic.ext is None:
        raise ValueError(f"invalid semantic payload: {semantic.problem}")
    slots = {unit.record.tb_offset: unit.slot for unit in sc.units()}
    loc = {("public", slot): off for off, slot in slots.items()}
    for i, variant in enumerate(semantic.ext.variants):
        loc["variant", i] = variant.tb_offset
    labels, identities, activation = [], {}, []
    for r in directory["regions"]:
        start = r["first_member"]
        region = r["callsite_id8"]
        activation.append((region, slots[r["source_tb_offset"]], r["flags"]))
        for i, m in enumerate(directory["members"][start : start + r["n_members"]]):
            key = (region, slots[m["source_tb_offset"]], m["context_id8"])
            if key in loc:
                raise ValueError("ambiguous private member identity")
            loc[key] = m["tc_offset"]
            labels.append(key)
            identities[("member", region, i)] = key
    edges = Counter(
        (
            labels[e["source_member"]],
            e["field_offset"],
            labels[e["target_member"]],
            e["flags"],
            e["exit_id_fnv64"],
        )
        for e in directory["edges"]
    )
    return loc, identities, activation, edges


def verify_fdata(directory, group, graph, expected):
    """Independently resolve each weighted call in the input ELF BOLT read."""
    with (directory / "nodes.elf").open("rb") as source:
        elf = ELFFile(source)
        text = elf.get_section_by_name(".text")
        base = text["sh_addr"]
        code = text.data()
        symbols = {
            s.name: (s["st_value"], s["st_size"])
            for s in elf.get_section_by_name(".symtab").iter_symbols()
            if s.name.startswith("node_")
        }
    flows = Counter()
    entries = Counter()
    for line in (directory / "graph.fdata").read_text().splitlines():
        kind, src, off, _, dst, _, _, value = line.split()
        dst_local = int(dst.removeprefix("node_"))
        count = int(value)
        if kind == "0":
            entries[group[dst_local]] += count
            continue
        src_local = int(src.removeprefix("node_"))
        addr, size = symbols[src]
        offset = int(off, 16)
        pc = addr + offset
        i = pc - base
        if not (
            0 <= offset <= size - 5
            and code[i] == 0xE8
            and pc + 5 + int.from_bytes(code[i + 1 : i + 5], "little", signed=True)
            == symbols[dst][0]
        ):
            raise ValueError("BOLT input profile names the wrong native transfer")
        flows[group[src_local], group[dst_local], count] += 1
        entries[group[dst_local]] += count
    if flows != Counter((e["src"], e["dst"], e["count"]) for e in expected):
        raise ValueError("BOLT input profile lost or misassigned a transfer count")
    inbound = Counter()
    for e in expected:
        inbound[e["dst"]] += e["count"]
    if any(entries[n] != max(graph["nodes"][n]["count"], inbound[n]) for n in group):
        raise ValueError("BOLT input profile changed a function entry count")
    return sum(flows.values())


def verify(reference, candidate, work):
    before, identities, roots, edges = placements(reference)
    after, _, new_roots, new_edges = placements(candidate)
    if before.keys() != after.keys() or roots != new_roots or edges != new_edges:
        raise ValueError(
            "candidate changed the member identities, activation priority or private edges"
        )
    graph = json.loads((work / "graph.json").read_text())
    keys = []
    for node in graph["nodes"]:
        tag, *value = node["id"]
        if tag == "member":
            site, index = value
            keys.append(identities[tag, site.removeprefix("sha256:")[:16], index])
        else:
            keys.append((tag, *value))
    if len(set(keys)) != len(keys) or set(keys) != before.keys():
        raise ValueError("synthetic graph does not describe every emitted native body exactly once")
    modeled = {
        (keys[e["src"]], e["offset"] + 1, keys[e["dst"]]) for e in graph["edges"] if e["count"] > 0
    }
    missing = [edge for edge in edges if edge[:3] not in modeled]
    if missing:
        raise ValueError(f"synthetic profile omitted {len(missing)} linked private branches")
    saved = json.loads((work / "order.json").read_text())
    if sorted(saved) != list(range(len(keys))):
        raise ValueError("incomplete bridge order")
    rank = {n: i for i, n in enumerate(saved)}
    changed = Counter()
    verified_calls = 0
    groups = graph["placement_groups"]
    owner = {n: i for i, group in enumerate(groups) for n in group}
    internal = [[] for _ in groups]
    for e in graph["edges"]:
        gi = owner.get(e["src"])
        if gi is not None and owner.get(e["dst"]) == gi:
            internal[gi].append(e)
    for gi, group in enumerate(graph["placement_groups"]):
        if len(group) < 2:
            continue
        verified_calls += verify_fdata(work / f"group-{gi}", group, graph, internal[gi])
        symbols = subprocess.check_output(
            ["nm", "-n", "--defined-only", work / f"group-{gi}" / "order.elf"], text=True
        )
        emitted = [
            group[int(s[5:])]
            for line in symbols.splitlines()
            if (s := line.split()[-1]).startswith("node_")
        ]
        physical = sorted(group, key=lambda n: after[keys[n]])
        if emitted != sorted(group, key=rank.__getitem__) or physical != emitted:
            raise ValueError(
                f"group {gi}: optimized ELF, bridge order and cache address order differ"
            )
        original = sorted(group, key=lambda n: before[keys[n]])
        changed["groups"] += original != emitted
        changed["member_positions" if gi else "public_positions"] += sum(
            a != b for a, b in zip(original, emitted)
        )

    def locality(offsets):
        weight = distance = within = 0
        for e in graph["edges"]:
            src = offsets[keys[e["src"]]] + e["offset"]
            dst = offsets[keys[e["dst"]]]
            count = e["count"]
            weight += count
            distance += count * abs(dst - src)
            within += count * (src // 4096 == dst // 4096)
        return {"mean_distance_bytes": distance / weight, "same_page_fraction": within / weight}

    return {
        "native_bodies": len(keys),
        "checked_profiled_elf_transfers": verified_calls,
        "private_members": len(identities),
        "checked_internal_jumps": sum(edges.values()),
        "changed": dict(changed),
        "reference_synthetic_locality": locality(before),
        "candidate_synthetic_locality": locality(after),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "candidate", "work"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    print(json.dumps(verify(args.reference, args.candidate, args.work), indent=2))


if __name__ == "__main__":
    main()
