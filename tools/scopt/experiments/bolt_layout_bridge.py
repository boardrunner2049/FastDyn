#!/usr/bin/env python3
"""Use BOLT CDSort as the function-order provider for scopt's layout experiment."""

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory


def function_order(graph, work, bolt):
    if graph["operation"] != "cache-directed-layout" or graph["version"] != 1:
        raise ValueError("unsupported scopt layout request")
    nodes = graph["nodes"]
    outgoing = defaultdict(list)
    incoming = defaultdict(int)
    for edge in graph["edges"]:
        outgoing[edge["src"]].append(edge)
        incoming[edge["dst"]] += edge["count"]

    # Each function models the aligned footprint of a TB. BOLT sees the
    # profiled transfers as calls. Only the resulting order leaves the model.
    with (work / "nodes.s").open("w") as asm, (work / "graph.fdata").open("w") as profile:
        # Ten-byte instructions keep a multi-megabyte cache model tractable.
        # BOLT removes NOP padding. These instructions retain their exact size.
        print(
            r""".text
.macro footprint n
.rept (\n / 10)
movabs $0x123456789abcdef0, %rax
.endr
.fill (\n % 10),1,0x98
.endm""",
            file=asm,
        )
        for index, node in enumerate(nodes):
            name = f"node_{index}"
            print(f".globl {name}\n.type {name},@function\n{name}:", file=asm)
            external = max(0, node["count"] - incoming[index])
            if external:
                print(f"0 [unknown] 0 1 {name} 0 0 {external}", file=profile)

            offset = 0
            edges = sorted(outgoing[index], key=lambda e: (e["offset"], e["dst"]))
            if 5 * len(edges) + 1 > node["size"]:
                raise ValueError(f"transfer model exceeds footprint for {name}")
            for pos, edge in enumerate(edges):
                # Several profiled destinations can share one transfer site.
                last = node["size"] - 5 * (len(edges) - pos) - 1
                start = max(offset, min(edge["offset"], last))
                if start > offset:
                    print(f"footprint {start - offset}", file=asm)
                target = f"node_{edge['dst']}"
                print(f"call {target}", file=asm)
                print(f"1 {name} {start:x} 1 {target} 0 0 {edge['count']}", file=profile)
                offset = start + 5
            # A one-byte non-control instruction keeps the modeled footprint
            # through BOLT's removal of padding NOPs.
            print(f"footprint {node['size'] - offset - 1}\nret", file=asm)
            print(f".size {name},.-{name}", file=asm)

        # Some regions have only transfers to their fixed entry or other groups.
        # A non-profiled PC-relative reference keeps ELF relocation mode enabled.
        print(
            ".globl profile_anchor\n.type profile_anchor,@function\nprofile_anchor:"
            "\nleaq node_0(%rip), %rax\nret\n.size profile_anchor,.-profile_anchor",
            file=asm,
        )

    with (work / "bolt.log").open("w") as log:
        for command in (
            ["as", "-o", "nodes.o", "nodes.s"],
            ["ld", "-e", "node_0", "--emit-relocs", "-o", "nodes.elf", "nodes.o"],
            [
                bolt,
                "nodes.elf",
                "-o",
                "order.elf",
                "-data=graph.fdata",
                "--reorder-functions=cdsort",
                "--reorder-blocks=none",
                "--split-functions=0",
                "--icf=none",
            ],
        ):
            subprocess.run(command, cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True)
    symbols = subprocess.check_output(
        ["nm", "-S", "-n", "--defined-only", work / "order.elf"], text=True
    )
    order = []
    for line in symbols.splitlines():
        fields = line.split()
        if len(fields) == 4 and fields[3].startswith("node_"):
            index = int(fields[3][5:])
            if int(fields[1], 16) != nodes[index]["size"]:
                raise ValueError(f"BOLT changed the modeled footprint of {fields[3]}")
            order.append(index)
    if sorted(order) != list(range(len(nodes))):
        raise ValueError("BOLT output does not contain the requested functions exactly once")
    return order


def placement_order(graph, work, bolt):
    groups = graph.get("placement_groups")
    if groups is None:
        return function_order(graph, work, bolt)
    nodes = graph["nodes"]
    owner = {}
    for group_id, group in enumerate(groups):
        for node in group:
            if type(node) is not int or not 0 <= node < len(nodes) or node in owner:
                raise ValueError("overlapping or invalid placement group")
            owner[node] = group_id
    edges = defaultdict(list)
    for edge in graph["edges"]:
        src = edge["src"]
        if src in owner and owner[src] == owner.get(edge["dst"]):
            edges[owner[src]].append(edge)
    order = []
    for group_id, group in enumerate(groups):
        if len(group) < 2:
            order.extend(group)
            continue
        local = {node: i for i, node in enumerate(group)}
        request = {
            "version": 1,
            "operation": graph["operation"],
            "nodes": [nodes[n] for n in group],
            "edges": [
                dict(edge, src=local[edge["src"]], dst=local[edge["dst"]])
                for edge in edges[group_id]
            ],
        }
        directory = work / f"group-{group_id}"
        directory.mkdir()
        order.extend(group[i] for i in function_order(request, directory, bolt))
    order.extend(i for i in range(len(nodes)) if i not in owner)
    return order


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bolt", default="llvm-bolt")
    parser.add_argument(
        "--work", type=Path, help="retain model ELF, profile and order in a new directory"
    )
    args = parser.parse_args()
    graph = json.load(sys.stdin)
    if args.work:
        args.work.mkdir(parents=True, exist_ok=False)
        (args.work / "graph.json").write_text(json.dumps(graph))
        order = placement_order(graph, args.work, args.bolt)
        (args.work / "order.json").write_text(json.dumps(order))
    else:
        with TemporaryDirectory() as temp:
            order = placement_order(graph, Path(temp), args.bolt)
    print(
        json.dumps({"version": 1, "status": "ok", "operation": graph["operation"], "order": order})
    )


if __name__ == "__main__":
    main()
