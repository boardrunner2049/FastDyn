"""SuperCache restore settings and evidence for immutable guest instructions."""

from pathlib import Path


def restore_environment(receipt: Path, *, immutable_firmware: bool) -> dict[str, str]:
    env = {"QEMU_SC_RESTORE_STATS": str(receipt)}
    if immutable_firmware:
        env["QEMU_SC_IMMUTABLE_FIRMWARE"] = "1"
    return env


def check_immutable_firmware(stats: dict) -> None:
    if (not isinstance(stats, dict) or stats.get("schema") != "fastdyn.supercache_restore_stats/1"
            or stats.get("immutable_firmware") is not True
            or type(stats.get("guest_hash_checks")) is not int or stats["guest_hash_checks"] != 0):
        raise ValueError("QEMU did not confirm immutable firmware with zero guest-code checks")
