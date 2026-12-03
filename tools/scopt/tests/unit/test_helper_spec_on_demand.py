from concurrent.futures import ThreadPoolExecutor
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock

import pytest

from scopt.helper_spec import on_demand


@pytest.fixture
def inputs(tmp_path):
    llvm = tmp_path / "llvm"
    llvm.mkdir()
    config = llvm / "llvm-config"
    config.write_text('#!/bin/sh\ncase "$1" in\n--libdir) dirname "$0";;\n'
                      '--link-shared) echo libLLVM.so;;\n*) exit 1;;\nesac\n')
    config.chmod(0o755)
    for name in ("opt", "llc", "llvm-nm", "libLLVM.so"):
        (llvm / name).write_text(name)
    bitcode = tmp_path / "helpers.bc"
    bitcode.write_bytes(b"test module")
    return bitcode, llvm, tmp_path / "cache"


@pytest.fixture
def builds(monkeypatch):
    builds = []
    lock = Lock()

    def generate(helper, bindings, work, *, output, **kwargs):
        with lock:
            builds.append((helper, bindings))
        row = {"helper": helper, "constants": dict(bindings)}
        if helper == "helper_private":
            return {**row, "skipped": "specialize: variant needs a non-exportable reference: state"}
        data = repr((helper, bindings)).encode()
        digest = hashlib.sha256(data).hexdigest()
        symbol = f"scopt_spec_{helper}_a0_i32_{bindings[0][1]:x}"
        name = f"{symbol}-{digest[:16]}.o"
        (output / name).write_bytes(data)
        return {**row, "object": name, "symbol": symbol, "sha256": digest}

    monkeypatch.setattr(on_demand.generate, "generate_variant", generate)
    return builds


def test_shared_entries_compile_once_and_repair_corruption(tmp_path, inputs, builds, monkeypatch):
    instances = []

    class Builder:
        def __init__(self, *args, softfloat=False):
            assert not softfloat
            instances.append(self)

        def specialize(self):
            raise AssertionError("stub generator does not emit LLVM")

    monkeypatch.setattr(on_demand, "Specializer", Builder)
    first = on_demand.OnDemandCatalog(*inputs)
    second = on_demand.OnDemandCatalog(*inputs)
    assert not instances
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(lambda cat: cat.get("helper_math", {0: 7}), (first, second, second, first)))
    assert len(instances) == len(builds) == 1
    assert first.cache_misses + second.cache_misses == 1
    assert first.cache_hits + second.cache_hits == 3
    assert all(row == rows[0] for row in rows)
    row = rows[0]
    assert row["constants"] == {"0": 7}

    obj = first.materialize(row, tmp_path / "link")
    assert hashlib.sha256(obj.read_bytes()).hexdigest() == row["sha256"]
    obj.write_bytes(b"overwritten output")
    cached_object = next(first.directory.rglob(row["object"]))
    assert cached_object.read_bytes() != obj.read_bytes()
    cached_object.write_bytes(b"damaged object")
    with pytest.raises(ValueError, match="digest mismatch"):
        second.materialize(row, tmp_path / "link")
    assert second.get("helper_math", [("0", 7)]) == row
    assert len(builds) == 2
    receipt = cached_object.with_name("row.json")
    receipt.write_bytes(b"interrupted")
    assert second.get("helper_math", [(0, 7)]) == row
    assert len(builds) == 3
    assert json.loads(receipt.read_bytes()) == row

    skipped = second.get("helper_private", [(0, 1)])
    assert "non-exportable reference: state" in skipped["skipped"]
    assert second.materialize(skipped, tmp_path / "link") is None
    assert first.get("helper_private", [(0, 1)]) == skipped
    assert len(builds) == 4


def test_cache_namespace_tracks_inputs_and_external_compiler(inputs, builds, tmp_path):
    bitcode, llvm, _ = inputs
    tool = tmp_path / "external-specializer"
    tool.write_bytes(b"original external specializer")

    def catalog(**opts):
        return on_demand.OnDemandCatalog(*inputs, specializer=tool, **opts)

    original = catalog()
    row = original.get("helper_math", {0: 7})
    assert catalog().get("helper_math", {"0": 7}) == row
    assert len(builds) == 1
    with pytest.raises(ValueError, match="duplicate"):
        original.get("helper_math", [(0, 7), ("0", 9)])
    with pytest.raises(ValueError, match="invalid unsigned"):
        original.get("helper_math", {"0": True})
    keys = [original.key, catalog(opt_level=2).key]
    for path in (bitcode, llvm / "llc", llvm / "libLLVM.so", tool):
        path.write_bytes(b"changed " + path.read_bytes())
        keys.append(catalog().key)
    assert len(set(keys)) == len(keys)
    with pytest.raises(ValueError, match="input changed"):
        original.get("helper_math", {"0": 7})


def test_failed_generation_retries_without_publishing(inputs, monkeypatch, tmp_path):
    tool = tmp_path / "external-specializer"
    tool.touch()
    catalog = on_demand.OnDemandCatalog(*inputs, specializer=tool)

    def fail(*args, **kwargs):
        (kwargs["output"] / "variant.o").write_bytes(b"incomplete")
        raise RuntimeError("toolchain failure")

    monkeypatch.setattr(on_demand.generate, "generate_variant", fail)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="toolchain failure"):
            catalog.get("helper_math", [(0, 1)])
    assert catalog.cache_misses == 2
    assert not list(catalog.directory.rglob("row.json"))
    assert not list(catalog.directory.rglob("*.o"))


def test_real_o3_object_executes_and_second_request_skips_bridge(tmp_path, monkeypatch):
    config = shutil.which("llvm-config-20") or shutil.which("llvm-config")
    bindir = os.environ.get("SCOPT_TEST_LLVM_BIN") or (Path(config).resolve().parent if config else None)
    if not bindir or not shutil.which("cc"):
        pytest.skip("requires LLVM 20 development tools and a host C compiler")
    llvm = Path(bindir)
    if subprocess.check_output([llvm / "llvm-config", "--version"], text=True).split(".")[0] != "20":
        pytest.skip("requires LLVM 20")
    bitcode = tmp_path / "helpers.ll"
    bitcode.write_text('define i32 @helper_math(i32 %x, i32 %factor) {\n'
                       '  %r = mul i32 %x, %factor\n  ret i32 %r\n}\n')
    cache = tmp_path / "cache"
    first = on_demand.OnDemandCatalog(bitcode, llvm, cache)
    row = first.get("helper_math", [(1, 3)])
    obj = first.materialize(row, tmp_path / "link")
    names = subprocess.check_output([llvm / "llvm-nm", "--extern-only", "--defined-only",
                                     "--format=just-symbols", obj], text=True).splitlines()
    assert names == [row["symbol"]]
    shared = tmp_path / "helper.so"
    subprocess.run(["cc", "-shared", obj, "-o", shared], check=True)
    function = getattr(ctypes.CDLL(str(shared)), row["symbol"])
    function.argtypes = [ctypes.c_int, ctypes.c_int]
    function.restype = ctypes.c_int
    assert function(5, 9) == 15

    def no_rebuild(*args):
        raise AssertionError("compiled the LLVM bridge on a cache hit")

    monkeypatch.setattr(on_demand, "Specializer", no_rebuild)
    second = on_demand.OnDemandCatalog(bitcode, llvm, cache)
    assert second.get("helper_math", {"1": 3}) == row
    assert (second.cache_hits, second.cache_misses) == (1, 0)
