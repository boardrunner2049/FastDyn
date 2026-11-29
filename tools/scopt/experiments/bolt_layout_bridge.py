#!/usr/bin/env python3
"""Use BOLT CDSort as the function-order provider for scopt's layout experiment."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import subprocess
import sys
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
        print(".text", file=asm)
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
                    print(f".fill {start - offset},1,0x98", file=asm)
                target = f"node_{edge['dst']}"
                print(f"call {target}", file=asm)
                print(f"1 {name} {start:x} 1 {target} 0 0 {edge['count']}", file=profile)
                offset = start + 5
            # A one-byte non-control instruction keeps the modeled footprint
            # through BOLT's removal of padding NOPs.
            print(f".fill {node['size'] - offset - 1},1,0x98\nret", file=asm)
            print(f".size {name},.-{name}", file=asm)

    with (work / "bolt.log").open("w") as log:
        for command in (
            ["as", "-o", "nodes.o", "nodes.s"],
            ["ld", "-e", "node_0", "--emit-relocs", "-o", "nodes.elf", "nodes.o"],
            [bolt, "nodes.elf", "-o", "order.elf", "-data=graph.fdata",
             "--reorder-functions=cdsort", "--reorder-blocks=none",
             "--split-functions=0", "--icf=none"],
        ):
            subprocess.run(command, cwd=work, stdout=log, stderr=subprocess.STDOUT, check=True)
    symbols = subprocess.check_output(["nm", "-S", "-n", "--defined-only", work / "order.elf"],
                                      text=True)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bolt", default="llvm-bolt")
    parser.add_argument("--work", type=Path, help="retain model ELF, profile and order in a new directory")
    args = parser.parse_args()
    graph = json.load(sys.stdin)
    if args.work:
        args.work.mkdir(parents=True, exist_ok=False)
        (args.work / "graph.json").write_text(json.dumps(graph))
        order = function_order(graph, args.work, args.bolt)
        (args.work / "order.json").write_text(json.dumps(order))
    else:
        with TemporaryDirectory() as temp:
            order = function_order(graph, Path(temp), args.bolt)
    print(json.dumps(dict(version=1, status="ok", operation=graph["operation"], order=order)))


if __name__ == "__main__":
    main()
