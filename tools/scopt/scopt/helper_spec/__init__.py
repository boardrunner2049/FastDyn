"""Offline TCG helper specialization and capture-time catalog selection."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ..formats.enums import RunInfoFlag

HELPER_SPEC_ENV = "QEMU_TCG_HELPER_SPECIALIZE"
M3_REBUILD = "helper_rebuild_hflags_m32_newel"
CATALOG_SYMBOL = "tcg_helper_specialization_catalog"


@dataclass(frozen=True)
class HelperSpec:
    enabled: bool
    reason: str

    @property
    def env(self) -> dict[str, str]:
        return {HELPER_SPEC_ENV: "on" if self.enabled else "off"}

    def to_json(self) -> dict:
        return {"enabled": self.enabled, "reason": self.reason}


def resolve_helper_spec(requested: bool | str | None, *, is_o4: bool,
                        qemu: str | os.PathLike | None) -> HelperSpec:
    """Resolve the requested mode against the actual executable's linked catalog.

    None requests the O4 default. A binary without the catalog remains usable
    for legacy pipelines. An explicit request for specialization requires it.
    """
    if requested is False or requested == "off":
        return HelperSpec(False, "explicit_off")
    if requested is not None and requested is not True and requested != "on":
        raise ValueError(f"unknown helper specialization setting {requested!r}")
    if requested is None and not is_o4:
        return HelperSpec(False, "non_o4_default")

    reason = "qemu_path_unavailable"
    if qemu is not None:
        from elftools.common.exceptions import ELFError
        from elftools.elf.elffile import ELFFile

        try:
            with Path(qemu).open("rb") as stream:
                table = ELFFile(stream).get_section_by_name(".symtab")
                symbols = table.get_symbol_by_name(CATALOG_SYMBOL) if table is not None else ()
                if any(s["st_info"]["type"] == "STT_OBJECT" and s["st_info"]["bind"] == "STB_GLOBAL"
                       and isinstance(s["st_shndx"], int) and s["st_size"] > 0
                       for s in symbols or ()):
                    return HelperSpec(True, "o4_linked_catalog" if requested is None else "explicit_on")
                reason = "qemu_has_no_linked_helper_catalog"
        except (OSError, ELFError) as exc:
            raise ValueError(f"cannot inspect helper specialization capability in {qemu}: {exc}") from exc
    if requested is not None:
        raise ValueError(f"--helper-spec requires a QEMU with the linked {CATALOG_SYMBOL} object "
                         f"({reason}, executable {qemu!s})")
    return HelperSpec(False, reason)


def captured_helper_spec(run_info) -> bool:
    """Bit 2 is absent from pre-specialization SCM captures."""
    return bool(run_info and run_info.flags & RunInfoFlag.HELPER_SPECIALIZATION)


def check_capture_mode(decision: HelperSpec, run_info) -> None:
    captured = captured_helper_spec(run_info)
    if captured != decision.enabled:
        requested = decision.env[HELPER_SPEC_ENV]
        actual = "on" if captured else "off"
        raise ValueError(f"requested helper specialization {requested}, but the snapshot was "
                         f"translated with it {actual}. Recapture using the requested mode, "
                         f"or optimize this snapshot with "
                         f"{'--helper-spec' if captured else '--no-helper-spec'}.")
