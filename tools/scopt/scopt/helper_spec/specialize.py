#!/usr/bin/env python3
"""Specialize a same-ABI LLVM helper using proven scalar integer arguments."""

import argparse
import ctypes
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


SIMPLIFY_PASSES = "sroa,early-cse,instcombine,simplifycfg,instcombine,simplifycfg,adce"


class UnsupportedVariant(ValueError):
    """The module is usable, but this candidate cannot be exported safely."""


def load_bridge(llvm_bin, build_dir):
    """Build once per catalog against the same LLVM used by opt and llc."""
    config = Path(llvm_bin) / "llvm-config"
    source = Path(__file__).with_name("llvm_bridge.cpp")

    def flags(*options):
        return shlex.split(subprocess.check_output([config, *options], text=True))

    libdir = subprocess.check_output([config, "--libdir"], text=True).strip()
    with tempfile.TemporaryDirectory(dir=build_dir) as tmp:
        library = Path(tmp) / "llvm_bridge.so"
        subprocess.run([
            *shlex.split(os.environ.get("CXX", "c++")), *flags("--cxxflags"), "-fPIC", "-shared",
            source, *flags("--ldflags", "--link-shared", "--libs",
                           "core", "irreader", "ipo", "passes", "transformutils", "bitwriter"),
            "-Xlinker", "-rpath", "-Xlinker", libdir, "-o", library,
        ], check=True)
        bridge = ctypes.CDLL(str(library))

    handle, string, uint, integer = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint, ctypes.c_int
    signatures = {
        "hs_open": (handle, [string]),
        "hs_close": (None, [handle]),
        "hs_error": (string, [handle]),
        "hs_clone": (integer, [handle, string]),
        "hs_arg_width": (integer, [handle, uint]),
        "hs_bind": (None, [handle, uint, ctypes.c_uint64]),
        "hs_name": (integer, [handle, string]),
        "hs_find_calls": (uint, [handle]),
        "hs_call_has_integer": (integer, [handle, uint]),
        "hs_inline": (None, [handle, uint]),
        "hs_simplify": (integer, [handle, string]),
        "hs_export": (integer, [handle, string, ctypes.c_bool]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(bridge, name)
        function.restype, function.argtypes = result, arguments
    return bridge


class Specializer:
    def __init__(self, llvm_bin, build_dir, *, softfloat=False):
        self.softfloat = softfloat
        self.llvm = load_bridge(llvm_bin, build_dir)

    def _bindings(self, module, bindings):
        checked = {}
        for index, value in bindings:
            if (type(index) is not int or not 0 <= index < 2**32 or index in checked
                    or type(value) is not int or not 0 <= value < 2**64):
                raise UnsupportedVariant(f"invalid or duplicate binding: {index}={value}")
            width = self.llvm.hs_arg_width(module, index)
            if width < 0:
                raise UnsupportedVariant(f"invalid or duplicate binding: {index}={value}")
            if not 1 <= width <= 64 or value.bit_length() > width:
                raise UnsupportedVariant("binding must fit its scalar integer argument")
            checked[index] = (width, value)
        if not checked:
            raise UnsupportedVariant("expected at least one constant binding")
        return sorted(checked.items())

    def specialize(self, input_path, output_path, helper, bindings):
        """Write one LLVM bitcode module. Each candidate starts from the original IR."""
        llvm = self.llvm
        module = llvm.hs_open(os.fsencode(input_path))
        if not module:
            raise RuntimeError("could not allocate LLVM specialization session")
        try:
            error = llvm.hs_error(module)
            if error:
                raise RuntimeError(os.fsdecode(error))
            if not llvm.hs_clone(module, helper.encode()):
                raise UnsupportedVariant(os.fsdecode(llvm.hs_error(module)))
            symbol = f"scopt_spec_{helper}"
            for index, (width, value) in self._bindings(module, bindings):
                llvm.hs_bind(module, index, value)
                symbol += f"_a{index}_i{width}_{value:x}"
            if not llvm.hs_name(module, symbol.encode()):
                raise UnsupportedVariant(os.fsdecode(llvm.hs_error(module)))

            # Snapshot eligible direct calls before inlining. Newly exposed calls
            # belong to a deeper frame and are outside this pass.
            calls = [call for call in range(llvm.hs_find_calls(module))
                     if llvm.hs_call_has_integer(module, call)]
            for call in calls:
                llvm.hs_inline(module, call)
            if not llvm.hs_simplify(module, SIMPLIFY_PASSES.encode()):
                raise RuntimeError(os.fsdecode(llvm.hs_error(module)))

            output_path = Path(output_path)
            with tempfile.TemporaryDirectory(dir=output_path.parent) as tmp:
                bitcode = Path(tmp) / "variant.bc"
                status = llvm.hs_export(module, os.fsencode(bitcode), self.softfloat)
                if status == 0:
                    raise UnsupportedVariant(os.fsdecode(llvm.hs_error(module)))
                if status != 1:
                    raise RuntimeError(os.fsdecode(llvm.hs_error(module)))
                bitcode.replace(output_path)
            return symbol
        finally:
            llvm.hs_close(module)


def parse_binding(text):
    index, _, value = text.partition("=")
    try:
        if not (index.isascii() and index.isdecimal() and value.isascii() and value.isalnum()):
            raise ValueError
        # LLVM's integer syntax also accepts a leading zero for octal.
        base = 8 if value.startswith("0") and value.isdecimal() else 0
        return int(index), int(value, base)
    except ValueError:
        raise UnsupportedVariant(f"invalid or duplicate binding: {text}") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llvm-bin", required=True, type=Path, help="bin directory of the LLVM toolchain")
    parser.add_argument("input", type=Path, help="linked LLVM bitcode or textual IR")
    parser.add_argument("output", type=Path, help="destination bitcode for the variant")
    parser.add_argument("helper", help="symbol of the original helper")
    parser.add_argument("bindings", metavar="INDEX=VALUE", nargs="+", help="zero-based unsigned integer bindings")
    args = parser.parse_args()
    try:
        bindings = [parse_binding(text) for text in args.bindings]
        with tempfile.TemporaryDirectory() as work:
            tool = Specializer(args.llvm_bin, work)
            print(tool.specialize(args.input, args.output, args.helper, bindings))
    except UnsupportedVariant as exc:
        print(f"specialize: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"specialize: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
