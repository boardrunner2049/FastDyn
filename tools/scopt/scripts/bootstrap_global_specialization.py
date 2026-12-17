"""Capture and qualify the Cortex-M3 ordinary-edge specialization fixture."""

from __future__ import annotations

import argparse
from pathlib import Path

import bootstrap_host_inline as bootstrap


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--qemu", type=Path, required=True)
    parser.add_argument("--plugin", type=Path, required=True)
    parser.add_argument("--fixture", choices=("global-specialization", "global-transitive", "global-transitive-linked",
                                              "global-transitive-predicates", "global-transitive-predicates-local",
                                              "global-transitive-register", "global-transitive-mixed", "global-transitive-optional",
                                              "global-transitive-immediate", "state-forward", "region-dse"),
                        default="global-specialization")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True)
    mixed = args.fixture == "global-transitive-mixed"
    optional = args.fixture == "global-transitive-optional"
    immediate = args.fixture == "global-transitive-immediate"
    local_exit = immediate or optional or mixed or args.fixture in ("global-transitive-predicates-local", "global-transitive-register")
    predicates = local_exit or args.fixture == "global-transitive-predicates"
    linked = predicates or args.fixture == "global-transitive-linked"
    bootstrap.FIXTURE = bootstrap.ROOT / "tools/scopt/fixtures" / ("global-transitive" if linked else args.fixture)
    asflags = ("--defsym", "repeated_predicate=1") if predicates else ()
    if local_exit:
        asflags += ("--defsym", "local_consumer_exit=1")
    if immediate:
        asflags += ("--defsym", "immediate_consumer=1")
    if optional:
        asflags += ("--defsym", "optional_work=1")
    if mixed:
        asflags += ("--defsym", "mixed_facts=1")
    if mixed or args.fixture == "global-transitive-register":
        asflags += ("--defsym", "register_predicate=1")
    bootstrap.qualify_images(work, args.qemu.resolve(strict=True), args.plugin.resolve(strict=True),
                             work / "bootstrap.log",
                             asflags=asflags,
                             ldflags=("--defsym=preserve_origin=0x08001100",) if linked else ())


if __name__ == "__main__":
    main()
