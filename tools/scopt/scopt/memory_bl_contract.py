"""Bind the reviewed Cortex-M scalar soft-MMU helper return contract.

See docs/closed-memory-helpers.md before adding a build or a machine. These
functions bind code identity. The caller still has to prove the captured
native call, arguments, can_do_io state and surviving TB transfer.
"""

from __future__ import annotations

from pathlib import Path

from .fp_bl_variants import reviewed_fp_variants
from .helper_spec.collect import symbols
from .memory_specialization import CAPABILITY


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


def has_memory_contract(executable, lookup) -> bool:
    """Authenticate the producer's versioned contract against its captured ELF."""
    image = symbols(executable, {"qemu_sha256": lookup.layout.exe_sha256})
    item = image.symbol("qemu_sc_memory_contract_v1")
    if item is None or item.type != "STT_OBJECT" or item.size != len(CAPABILITY):
        return False
    seg = image.segment_for(item.value)
    if (seg is None or seg.flags != 4 or item.value + item.size > seg.vaddr + seg.filesz):
        return False
    with Path(executable).open("rb") as stream:
        stream.seek(seg.offset + item.value - seg.vaddr)
        return stream.read(item.size) == CAPABILITY


def _reviewed_functions(executable, lookup, names, *, fp_variants=False):
    """Bind names from a reviewed contract to the captured executable and load address."""
    build = lookup.layout.exe_sha256
    if (lookup.cpu_model not in ("cortex-m3", "cortex-m4") or not (
            _BUILDS.get(build) == lookup.layout.envlayout_id or has_memory_contract(executable, lookup))):
        raise ValueError("--chain-memory-bl requires the reviewed Cortex-M executable and layout")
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


# The release plugin compiles out the device logger. Both reviewed binaries use
# the same benchmark callbacks, empty device configuration and private RAM banks.
_FREERTOS_PLUGINS = frozenset({
    "sha256:faf843f039389c77b2a27c1d19f649a6ecff0ead0e2ba075d9d35899d877532b",
    "sha256:b7e5ce59b0bb286ef6cfbaf7969c50b22a21f7987e83d12e9d80be127c0cbe89",
})
_FREERTOS_PLATFORM = (
    "sha256:5d02d2d3b0bd5cca316b71fc0beb8754b57a7c4ed4ccb921a6f3ae279cc75902",
    "sha256:3e326c77e2a675ed5602eb46c8721d03c26d6600d7ba1e6ab6e21a2e5e4fd6e8",
)
# Configuration, original image, rewritten image, developer and release hook hashes.
# The two guests have identical hook PCs. Only the release plugin was qualified
# on the rewritten image. Keep each permitted combination bound to its board.
_FREERTOS_IMAGES = set()
for _config, _original, _rewritten, _development_hooks, _release_hooks in (
    # compute
    (
        "sha256:7bc9a9b5ce58b1dbebdbb31f609e04883120df680649c6806e263f3440f11c87",
        "sha256:0ece0a4941a34e01ef3c441da9f87f2d2e3d5167fb124e8e97ed2b5082b8d62c",
        "sha256:2320a47527388777ffbf112dd94b0f16ef767bb951310d045625e00b6a0e83c4",
        "sha256:dea053242266196c3e308fc148568cf34b8ff78d6e93fa29161563b8dcafa727",
        "sha256:557615e7aa1e927f51063e5dcd434bfd2213eafaa8c09cb2d93a8384fc1d08b5",
    ),
    # kernbench
    (
        "sha256:484c1d4231fd5224f8a2fb89d3341fa7695d9e0c74aaf2264baa4f89eba46762",
        "sha256:bb3018606f25c785e25aecfb07a7da08cd27eb54bc6c15b83d0504a60eaddf83",
        "sha256:16dae9978b84f11e1508759b17fe2cf8e98aa216701b5d2409530226b91eeb08",
        "sha256:4a5b26e974107d0e126284b8c901a3bbd009045b8b86321787002221d60115c8",
        "sha256:1f4ab7bcbf0e61801541391d744d0025735c772d0ab62372d09103bdd76c7536",
    ),
    # fwbench
    (
        "sha256:7d7f11c47cac055cc67294f01b8f474e74a58cc48c7acb1e0e25c4a92de6f323",
        "sha256:a51a2f5e3d4e6e624172d353c0e04d27a7962bb2edc651b46bb0791517781792",
        "sha256:2aaf246a2c6fa02f46681a55f0dd26d6775eda905390b7d6a210ed133a544e47",
        "sha256:04567e3e3d9bf0715ed7395c25229a5d7877eadf0c4efe48b563013c7e32536c",
        "sha256:09062c8c95359ef8aed257e4cc18fc4d36862152da7e821ace89cf1c83294f55",
    ),
    # libbench
    (
        "sha256:0ec850682f5baf7ed455749c63aa52935eca7575c0673281042e480e6d851df5",
        "sha256:642a4242676968885a4bf2aeeb76c368ef2d8a0e2c0f3e057bdd01a868e2ae98",
        "sha256:bf4e077359e38832c9b55a5b1e5bbf608f9ea9856ebdc986d76a676dbb7fe7d1",
        "sha256:41e02c3712593fe173efc32a73b84143bb48d07af552124a066bb7351ec60509",
        "sha256:3e8390c6a3fd17b2bad5525b8ae17413d88062517bce6135d12a1c02963577d2",
    ),
    # algobench
    (
        "sha256:979cdbb35b5bff513b66b326e89fdbc8cb6566ea86eccc70c9765cff1f7c4b8f",
        "sha256:59d04056a8ea78e899cf4848163f59061455c8486b4c4d7f406433714f2c8169",
        "sha256:f51472a8f61d474e65be1d433e16e2558e737e3e62a3d015ab2e491e55eb3eac",
        "sha256:1ffa138df0a56be0c7a47430c4605836c4c43fcd0017e9c0fc090f0dffb50a0d",
        "sha256:029cb854cbf063f33564e9375c2b69e3c377fb6246b5c908416715da177e2b62",
    ),
):
    _FREERTOS_IMAGES.update((
        (_config, _original, _development_hooks),
        (_config, _original, _release_hooks),
        (_config, _rewritten, _release_hooks),
    ))

_FREERTOS_LEGACY_CONFIGS = {
    ("sha256:85d37dc0b8b44987522e2bf26447f88265dbb80445aa2d36c1078c8abc8b026e",
     "sha256:dea053242266196c3e308fc148568cf34b8ff78d6e93fa29161563b8dcafa727"),
    ("sha256:f3297e5f2baac637a8929cf36159fcb72515f25be6763ec74cdf0e9b5c64632c",
     "sha256:4a5b26e974107d0e126284b8c901a3bbd009045b8b86321787002221d60115c8"),
}


def _reviewed_freertos(runtime, bundle, prep):
    from .canon import canonical_json, sha256_id
    from .run.toml_rewrite import normalized_config, normalized_config_sha256

    if (runtime.get("plugin_sha256") not in _FREERTOS_PLUGINS or
            (bundle.get("device_model_hash"), bundle.get("memory_map_hash")) != _FREERTOS_PLATFORM):
        return False
    instrumentation = bundle.get("instrumentation_hash")
    config_id = runtime.get("normalized_config_sha256")
    if (config_id, instrumentation) in _FREERTOS_LEGACY_CONFIGS:
        return True
    if prep is None:
        return False
    path = Path(prep) / "run.toml"
    if not path.is_file():
        return False
    config = normalized_config(path.read_text())
    if normalized_config_sha256(config) != config_id:
        return False
    # Artifacts bind the bytes of QEMU, the runtime plugin and the firmware.
    # Keep all other CPU, device, RAM, and hook settings in the board identity.
    cpus = config.get("CPU")
    machine = config.get("Machine")
    if not isinstance(cpus, dict) or not isinstance(machine, dict):
        return False
    rows = cpus.get("cpu0")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    cpu = rows[0]
    if not all(isinstance(path, str) and path for path in
               (machine.get("qemu_path"), cpu.get("binary"), cpu.get("plugin_library"))):
        return False
    machine["qemu_path"] = "@qemu"
    cpu["binary"] = "@binary"
    cpu["plugin_library"] = "@plugin_library"
    return (sha256_id(canonical_json(config)), bundle.get("image_hash"),
            instrumentation) in _FREERTOS_IMAGES


def check_memory_board(runtime, bundle, *, contract_layout=None, prep=None):
    """Admit only the reviewed static board, memory map and plugin configuration."""
    admission = runtime.get("admission") or {}
    target = bundle.get("target") or {}
    exe, layout = ((_DISPATCH_QEMU, _DISPATCH_LAYOUT) if contract_layout is None else
                   (contract_layout.exe_sha256, contract_layout.envlayout_id))
    freertos = (contract_layout is not None and target.get("cpu") == "cortex-m3"
                and _reviewed_freertos(runtime, bundle, prep))
    cpu = "cortex-m3" if freertos else "cortex-m4"
    if (runtime.get("qemu_sha256") != exe or (not freertos and runtime.get("plugin_sha256") != _PLUGIN)
            or (not freertos and runtime.get("normalized_config_sha256") not in (_CONFIG, _DISPATCH_CONFIG, _ISOLATED_CONFIG))
            or (admission.get("cpu_model"), admission.get("exe_sha256"),
                admission.get("envlayout_id")) != (cpu, exe, layout)
            or admission.get("tb_start_cb_possible") is not False
            or (target.get("cpu"), target.get("isa"), target.get("mode"),
                target.get("endianness")) != (cpu, "armv7-m", "thumb", "little")
            or (not freertos and (bundle.get("device_model_hash"), bundle.get("memory_map_hash"),
                bundle.get("instrumentation_hash")) != (_DEVICES, _MEMORY, _INSTRUMENTATION))):
        raise ValueError("--chain-memory-bl has no reviewed return contract for this runtime and board")


def verified_memory_helpers(executable, lookup, *, prep=None):
    if not has_memory_contract(executable, lookup):
        raise ValueError("--chain-memory-bl requires runtime enforcement of the SuperCache memory contract")
    check_memory_board(lookup.source.runtime or {}, lookup.source.bundle or {}, contract_layout=lookup.layout, prep=prep)
    return reviewed_elf_helpers(executable, lookup)
