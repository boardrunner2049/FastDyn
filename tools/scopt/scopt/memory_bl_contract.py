"""Bind the reviewed Cortex-M4 scalar soft-MMU helper return contract.

See docs/closed-memory-helpers.md before adding a build or a machine. These
functions bind code identity. The caller still has to prove the captured
native call, arguments, can_do_io state and surviving TB transfer.
"""

from .fp_bl_variants import reviewed_fp_variants
from .helper_spec.collect import symbols


_QEMU = "sha256:b90a3615fbb15497d699e964ab5c86b13742f7bdcce39102d63c68592a5a82f0"
_LAYOUT = "sha256:0e14915dbfe05bc89b9e558ea01bafcf2cc250cefe0907f044f9c28c1e0e7ae1"
_DISPATCH_QEMU = "sha256:5829863d744b0219bd1bbbaf1f2c55314c4e3dd9ebeea72d169a8cdaa0c6371f"
_DISPATCH_LAYOUT = "sha256:b1647ed44e85d059575d04c73534791c085361327268211fcca3d1f51fd50a18"
_BUILDS = {_QEMU: _LAYOUT, _DISPATCH_QEMU: _DISPATCH_LAYOUT}
_CONFIG = "sha256:568156826f1cb1e4a85ce28ffc6d198132277ddcc56aa2ea2b849c9b108ee244"
_DISPATCH_CONFIG = "sha256:14921cd2bcdced35d4d3999e4e6cd8b464f92539eae7054ab47a44b1d19c27d3"
_ISOLATED_CONFIG = "sha256:002080ac99cc0e3a63d8a0c330fd5ee2d7fd7298e6dcf11d69b865c3fb6a85b7"
_PLUGIN = "sha256:d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008"
_DEVICES = "sha256:1a12f0777ef43278cb61883678871b08205e82cdf4aaace297e17c5f3b7f4eba"
_MEMORY = "sha256:35278661db8ba1175c7cc6bd44a99212a8f0bec012efac612a77066f0c1331f8"
_INSTRUMENTATION = "sha256:c87bf57a3953e783d7836fd3b7d0ee9f2c72af1bc1367a7f8784b4613603ce1d"
_SCALAR = ("ldub", "lduw", "ldul", "ldq", "ldsb", "ldsw", "ldsl", "stb", "stw", "stl", "stq")


def _reviewed_functions(executable, lookup, names, *, fp_variants=False):
    """Bind names from a reviewed contract to the captured executable and load address."""
    build = lookup.layout.exe_sha256
    if (build not in _BUILDS or lookup.layout.envlayout_id != _BUILDS[build]
            or lookup.cpu_model != "cortex-m4"):
        raise ValueError("--chain-memory-bl requires the reviewed Cortex-M4 executable and layout")
    image = symbols(executable, {"qemu_sha256": build})

    def checked_function(name):
        item = image.symbol(name)
        if item is None or item.type != "STT_FUNC" or item.size <= 0:
            raise ValueError(f"--chain-memory-bl lacks reviewed function {name}")
        seg = image.segment_for(item.value)
        if seg is None or seg.flags & 3 != 1 or image.segment_for(item.value + item.size - 1) != seg:
            raise ValueError(f"--chain-memory-bl function outside read-only executable text: {name}")
        return item.value

    bias = lookup.helper - checked_function("helper_lookup_tb_ptr")
    functions = {}
    for name in names:
        address = checked_function(name) + bias
        if address in functions:
            raise ValueError(f"--chain-memory-bl ambiguous runtime helper: {name}")
        functions[address] = name
    return reviewed_fp_variants(executable, image, bias, functions) if fp_variants else functions


def reviewed_elf_helpers(executable, lookup):
    return _reviewed_functions(executable, lookup, (f"helper_{op}_mmu" for op in _SCALAR))


# Argument indices are zero-based in the x86-64 SysV ABI.
FP_STATUS_ARGUMENTS = {
    **dict.fromkeys(("helper_vfp_adds", "helper_vfp_subs", "helper_vfp_muls", "helper_vfp_divs"), 2),
    **dict.fromkeys(("helper_vfp_sitos", "helper_vfp_uitos", "helper_vfp_tosizs", "helper_vfp_touizs"), 1),
}


def reviewed_fp_helpers(executable, lookup):
    """Bind audited scalar functions and verified tail wrappers on the corrected executable."""
    if lookup.layout.exe_sha256 != _DISPATCH_QEMU:
        raise ValueError("--chain-fp-bl requires the reviewed floating-point helper build")
    return _reviewed_functions(executable, lookup, FP_STATUS_ARGUMENTS, fp_variants=True)


def check_spill_frame(lookup):
    """Authenticate the TCG frame allocator build and the entire live dispatcher prologue."""
    # Save six registers, reserve 0x488, enter the TB, restore 0x488 and return.
    prologue = bytes.fromhex("55534154415541564157488bef4881c478fbffffffe633c0"
                             "4881c488040000c5f877415f415e415d415c5b5dc3")
    info = lookup.source.run_info
    if (lookup.cpu_model != "cortex-m4" or lookup.layout.exe_sha256 != _DISPATCH_QEMU
            or lookup.layout.envlayout_id != _DISPATCH_LAYOUT or info is None
            or info.prologue != prologue or info.prologue_end != len(prologue)
            or lookup.source.header.prologue_end != len(prologue)
            or (info.epilogue_off, info.tb_ret_off) != (22, 24)):
        raise ValueError("--chain-spill-bl requires the reviewed x86-64 TCG temporary frame")


def check_memory_board(runtime, bundle):
    """Admit only the reviewed static board, memory map and plugin configuration."""
    admission = runtime.get("admission") or {}
    target = bundle.get("target") or {}
    if (runtime.get("qemu_sha256") != _DISPATCH_QEMU or runtime.get("plugin_sha256") != _PLUGIN
            or runtime.get("normalized_config_sha256") not in (_CONFIG, _DISPATCH_CONFIG, _ISOLATED_CONFIG)
            or (admission.get("cpu_model"), admission.get("exe_sha256"),
                admission.get("envlayout_id")) != ("cortex-m4", _DISPATCH_QEMU, _DISPATCH_LAYOUT)
            or admission.get("tb_start_cb_possible") is not False
            or (target.get("cpu"), target.get("isa"), target.get("mode"),
                target.get("endianness")) != ("cortex-m4", "armv7-m", "thumb", "little")
            or (bundle.get("device_model_hash"), bundle.get("memory_map_hash"),
                bundle.get("instrumentation_hash")) != (_DEVICES, _MEMORY, _INSTRUMENTATION)):
        raise ValueError("--chain-memory-bl has no reviewed return contract for this runtime and board")


def verified_memory_helpers(executable, lookup):
    check_memory_board(lookup.source.runtime or {}, lookup.source.bundle or {})
    return reviewed_elf_helpers(executable, lookup)
