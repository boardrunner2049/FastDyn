"""Bind the native hostsym instruction checks and scopt mutation suite to this verifier build."""

from __future__ import annotations

import hashlib
import json
import os
import platform
from pathlib import Path
from typing import Any

import capstone
import z3
from hostsym import native_check as native_oracle
from hostsym.native_check import forms, native_check

__all__ = ["forms", "native_check", "run_selftest", "SELFTEST_SCHEMA", "kernel_id",
           "load_or_run"]

SELFTEST_SCHEMA = "scopt.hostsym_selftest/1"


def kernel_id() -> str:
    """Bind V18 results to both installed kernels and the Z3 runtime."""
    here = Path(__file__).resolve().parent
    core = Path(native_oracle.__file__).resolve().parent
    adapter_files = sorted(here.glob("*.py")) + [
        here.parent / "analysis" / name
        for name in ("effects.py", "obs_contract.py", "helper_effects.py")
    ] + [here.parent / "decode" / "logreg.py", here.parent / "passes" / "fold_tlb_index.py"]
    h = hashlib.sha256()
    h.update(z3.get_full_version().encode() + b"\0")
    for root, files in ((core, sorted(core.glob("*.py"))), (here.parent, adapter_files)):
        for f in files:
            h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
    return "sha256:" + h.hexdigest()


def load_or_run(path: str | os.PathLike | None = None, **kw: Any) -> dict[str, Any]:
    """The cached V18 document at ``path`` if it is for the current kernel and
    capstone, else a fresh :func:`run_selftest` (written to ``path``)."""
    if path is not None and os.path.isfile(path):
        try:
            doc = json.loads(open(path).read())
        except (OSError, ValueError):
            doc = None
        if doc and doc.get("kernel_id") == kernel_id() and \
                doc.get("capstone_version") == capstone.__version__:
            return doc
    doc = run_selftest(**kw)
    if path is not None:
        tmp = f"{path}.tmp{os.getpid()}"
        with open(tmp, "w") as f:
            f.write(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, path)
    return doc


def run_selftest(*, trials: int = 48, mutants: bool = True) -> dict[str, Any]:
    """The V18 document: native semantics check + synthetic mutation suite."""
    from .. import __version__
    from .mutants import synthetic_suite

    nat = native_check(trials)
    doc: dict[str, Any] = {"schema": SELFTEST_SCHEMA, "scopt_version": __version__,
                           "kernel_id": kernel_id(),
                           "capstone_version": capstone.__version__,
                           "z3_version": z3.get_full_version(),
                           "host": platform.machine(), "native": nat}
    if mutants:
        doc["mutants"] = synthetic_suite().to_json()
    ok = nat.get("status") == "pass" and (not mutants or doc["mutants"]["all_rejected"])
    doc["status"] = "pass" if ok else "fail"
    return doc
