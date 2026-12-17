"""Check an artifact's explicit x86 target requirement on the launching Linux host."""
import os
from pathlib import Path


def host_feature_problem(required):
    if required != ["bmi2"]:
        return "unsupported_host_feature_requirement"
    try:
        processors = os.sched_getaffinity(0)
        records = Path("/proc/cpuinfo").read_text().split("\n\n")
        available = set()
        for record in records:
            fields = dict(line.split(":", 1) for line in record.splitlines() if ":" in line)
            fields = {k.strip(): v.strip() for k, v in fields.items()}
            if "bmi2" in fields.get("flags", "").split():
                available.add(int(fields["processor"]))
        if processors and processors <= available:
            return None
    except (AttributeError, OSError, KeyError, ValueError):
        pass
    return "runtime_mismatch:host_feature:bmi2"
