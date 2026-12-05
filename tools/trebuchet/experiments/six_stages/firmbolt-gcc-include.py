"""Supply main's missing enum definitions only in FrameRedundancy.cpp's TU."""
from pathlib import Path
import sys
p = Path(sys.argv[1])
lines = p.read_text().splitlines(keepends=True)
n = 0
for i, line in enumerate(lines):
    if line.startswith("build ") and line.split(": ", 1)[0].endswith("/FirmBOLTFrameRedundancy.cpp.o"):
        for j in range(i + 1, i + 12):
            if lines[j].startswith("  FLAGS = "):
                flag = " -include llvm/Support/FileSystem.h"
                if flag not in lines[j]:
                    lines[j] = lines[j].rstrip("\n") + flag + "\n"
                n += 1
                break
if n != 1:
    raise SystemExit(f"expected one matching object, found {n}")
p.write_text("".join(lines))
