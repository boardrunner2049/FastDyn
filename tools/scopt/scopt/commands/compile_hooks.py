"""Compile registered FastDyn hook descriptions outside the emulator."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

import click


def integer(value, limit):
    if type(value) is not int or not 0 <= value < limit:
        raise ValueError(f"expected an unsigned integer smaller than {limit}")
    return value


def mmio(row):
    size = integer(row["state_size"], 1 << 32)
    expr = row["expr"]
    if not isinstance(expr, list) or not 1 <= len(expr) <= 16:
        raise ValueError("invalid MMIO expression length")
    # Opcodes have the FastDyn SDK's postfix expression ABI.
    binary = {5: "+", 6: "-", 7: "&", 8: "|", 9: "^", 10: "<<", 11: ">>"}
    stack = []
    lines = []
    for i, (opcode, offset, value) in enumerate(expr):
        integer(opcode, 12)
        integer(offset, 1 << 32)
        integer(value, 1 << 64)
        name = f"v{i}"
        if opcode == 1:
            lines.append(f"uint32_t {name} = UINT32_C({value & 0xffffffff});")
        elif opcode in (2, 3, 4):
            width = 1 << (opcode - 2)
            if offset + width > size:
                raise ValueError("MMIO load exceeds the bound device state")
            lines.append(f"uint{8 * width}_t raw{i};")
            lines.append(f"memcpy(&raw{i}, state + {offset}u, sizeof(raw{i}));")
            lines.append(f"uint32_t {name} = raw{i};")
        elif opcode in binary and len(stack) >= 2:
            right, left = stack.pop(), stack.pop()
            if opcode in (10, 11):
                right = f"({right} & 31u)"
            lines.append(f"uint32_t {name} = {left} {binary[opcode]} {right};")
        else:
            raise ValueError("invalid MMIO postfix operation")
        stack.append(name)
    if len(stack) != 1:
        raise ValueError("MMIO expression must produce one result")
    return {"kind": "mmio", "state_size": size, "expr": expr}, "const uint8_t *state", lines + [f"return {stack[0]};"], None


def fragment(row):
    from scopt.hook_fragments import lower_fragment
    code = bytes.fromhex(row["code"])
    mode = row["mode"]
    lines, masks = lower_fragment(mode, code)
    return {"kind": "fragment", "mode": mode, "code": code.hex()}, "uint64_t *regs", lines, masks


def arm_recovery_symbols(qemu):
    """Bind the read-only ARM insn_start query in this unstripped executable."""
    from elftools.elf.elffile import ELFFile
    with Path(qemu).open("rb") as stream:
        elf = ELFFile(stream)
        table = elf.get_section_by_name(".symtab")
        if elf["e_machine"] != "EM_X86_64" or table is None:
            raise ValueError("ARM hook recovery requires the unstripped x86-64 QEMU")
        def address(name):
            symbols = table.get_symbol_by_name(name) or ()
            funcs = [s["st_value"] for s in symbols if s["st_info"]["type"] == "STT_FUNC" and s["st_size"]]
            if len(funcs) != 1:
                raise ValueError(f"missing unique QEMU function {name}")
            return funcs[0]
        anchor = address("qemu_plugin_get_registers")
        address("arm_cpu_gdb_read_register")
        offsets = [address(name) - anchor for name in ("qemu_get_cpu", "cpu_unwind_state_data")]
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return [f'const char scopt_arm_qemu_sha256[] = "{digest}";',
            f'const intptr_t scopt_arm_recovery_offsets[] = {{{offsets[0]}, {offsets[1]}}};']


def compile_hooks(requests, output, cc="cc", qemu=None):
    source = ["#include <stdint.h>", "#include <string.h>"]
    seen = set()
    has_fragment = False
    for number, line in enumerate(Path(requests).read_text().splitlines(), 1):
        try:
            row = json.loads(line)
            if row["kind"] not in ("fragment", "mmio"):
                raise ValueError("unknown hook kind")
            key, params, lines, masks = (mmio if row["kind"] == "mmio" else fragment)(row)
            digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
            if digest not in seen:
                seen.add(digest)
                if masks is not None:
                    has_fragment = True
                    source.append(f"const uint32_t scopt_masks_{digest}[] = {{{masks[0]}, {masks[1]}, {masks[2]}}};")
                source += [f"uint32_t scopt_hook_{digest}({params}) {{", *lines, "}"]
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError(f"request {number}: {exc}") from exc
    if not seen:
        raise ValueError("empty hook catalog")
    if has_fragment:
        if qemu is None:
            raise ValueError("fragment catalogs require --qemu for the exact ARM instruction recovery ABI")
        source.extend(arm_recovery_symbols(qemu))
    output = Path(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        obj = Path(tmp) / "hooks.so"
        subprocess.run([cc, "-O3", "-fPIC", "-shared", "-x", "c", "-", "-o", obj],
                       input="\n".join(source), text=True, check=True)
        obj.replace(output)
    return len(seen)


def register(group):
    @group.command("compile-hooks")
    @click.argument("requests", type=click.Path(exists=True, dir_okay=False))
    @click.option("--output", required=True, type=click.Path(dir_okay=False))
    @click.option("--qemu", type=click.Path(exists=True, dir_okay=False), help="Exact ARM runtime for fragment catalogs.")
    @click.option("--cc", default="cc")
    def command(requests, output, cc, qemu):
        """Build native fragment and MMIO functions from FastDyn hook request JSONL."""
        try:
            n = compile_hooks(requests, output, cc, qemu)
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(f"Compiled {n} distinct hooks into {output}")
