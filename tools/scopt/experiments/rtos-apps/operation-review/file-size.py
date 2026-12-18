"""Generate the NuttX two-input command harness in a prepared realutils directory."""
import gzip
import hashlib
import io
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

dst, tzfile = map(Path, sys.argv[1:])
large = tzfile.read_bytes()
assert hashlib.sha256(large).hexdigest() == "49d01476c12dacecef55c4b02dc7080c743325880081f332701f682ca840262c"
archive = io.BytesIO()
with ZipFile(archive, "w") as z:
    z.writestr(ZipInfo("zonedata"), large, compress_type=ZIP_DEFLATED)
with (dst/"size-data.h").open("w") as f:
    for name, data in [("plain", large), ("gz", gzip.compress(large, mtime=0)), ("zip", archive.getvalue())]:
        print(f"static const unsigned char {name}[] = {{", file=f)
        for i in range(0, len(data), 24):
            print(",".join(map(str, data[i:i+24])) + ",", file=f)
        print("};", file=f)
(dst/"appbench.c").write_text((Path(__file__).parent/"file-size.c").read_text())
