"""Build a service firmware from pinned dependency checkouts (see README)."""
import argparse
import concurrent.futures
import hashlib
from pathlib import Path
import re
import subprocess as sp

HERE = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("app", choices=["mongoose", "bearssl", "wolfssl", "bearssl-review", "wolfssl-review", "mongoose-load", "lwip-load"])
parser.add_argument("--freertos", required=True, type=Path)
parser.add_argument("--source", required=True, type=Path)
parser.add_argument("--out", required=True, type=Path)
a = parser.parse_args()
src, fr, out = (p.resolve() for p in (a.source, a.freertos, a.out))
out.mkdir(parents=True, exist_ok=True)
demo = fr / "FreeRTOS/Demo/CORTEX_MPS2_QEMU_IAR_GCC"
kernel = fr / "FreeRTOS/Source"
port = kernel / "portable/GCC/ARM_CM3"
# Use the upstream board entry point, including when the workspace has a modified demo.
for name in ["main.c", "FreeRTOSConfig.h"]:
    path = (demo/name).relative_to(fr)
    content = sp.check_output(["git", "-C", fr, "show", "HEAD:" + str(path)], text=True)
    if name.endswith(".h"):
        content, count = re.subn(r"(#define configUSE_TRACE_FACILITY\s+)1", r"\g<1>0", content)
        assert count == 1
        if a.app == "mongoose-load":
            # Storage for the sixteen established clients, servers and their frame queues.
            content, count = re.subn(r"(#define configTOTAL_HEAP_SIZE\s+.*)100 \* 1024", r"\g<1>768 * 1024", content)
            assert count == 1
        # MPS2 implements high priority bits. The port consumes an encoded BASEPRI.
        content, count = re.subn(r"(#define configMAX_SYSCALL_INTERRUPT_PRIORITY\s+)\( 4 \)",
                                 r"\g<1>( 0x80 )", content)
        assert count == 1
    (out/name).write_text(content)
for name in ("startup_gcc.c","mps2_m3.ld"):
    path = (demo/"build/gcc"/name).relative_to(fr)
    (out/name).write_bytes(sp.check_output(["git","-C",fr,"show","HEAD:"+str(path)]))
sp.run(["patch","--quiet","-p6","-i",HERE/"mps2.patch"],cwd=out,check=True)
flags = ["-g", "-Os", "-std=gnu11", "-mcpu=cortex-m3", "-mthumb", "-ffunction-sections", "-fdata-sections"]
includes = [out, HERE, HERE.parent/"guest", kernel/"include", port, demo, demo/"CMSIS"]
trace = fr / "FreeRTOS-Plus/Source/FreeRTOS-Plus-Trace"
includes += [demo/"TraceRecorderConfig", trace/"include", trace/"kernelports/FreeRTOS/include", trace/"streamports/RingBuffer/include"]
sources = [kernel/(n+".c") for n in ("tasks","list","queue","timers","event_groups","stream_buffer")]
sources += [port/"port.c", kernel/"portable/MemMang/heap_4.c", out/"main.c",
            out/"startup_gcc.c", demo/"build/gcc/printf-stdarg.c", HERE/"board.c"]
if a.app.endswith("-load"):
    sources[-1] = HERE/"http-load/load.c"
if a.app in ("mongoose", "mongoose-load"):
    dashboard = src/"tutorials/http/device-dashboard"
    includes += [src, dashboard]
    flags += ["-DMG_ARCH=MG_ARCH_ARMGCC", "-DMG_ENABLE_FREERTOS=1", "-DMG_ENABLE_TCPIP=1",
              "-DMG_ENABLE_PACKED_FS=1", "-DMG_ENABLE_POSIX_FS=0", "-DMG_ENABLE_LOG=0"]
    sources += [src/"mongoose.c", dashboard/"packed_fs.c", dashboard/"net.c", (HERE/"dashboard.c" if a.app == "mongoose" else HERE/"http-load/mongoose-load.c")]
elif a.app == "lwip-load":
    includes += [HERE/"http-load", src/"src/include"]
    core = "altcp tcp dns init netif inet_chksum timeouts def ip stats sys memp mem tcp_in tcp_out altcp_tcp altcp_alloc udp raw pbuf"
    ipv4 = "dhcp igmp ip4 ip4_addr autoip icmp ip4_frag acd etharp"
    sources += [src/"src/core"/(name+".c") for name in core.split()]
    sources += [src/"src/core/ipv4"/(name+".c") for name in ipv4.split()]
    sources += [src/"src/apps/http/httpd.c", src/"src/apps/http/fs.c", HERE/"http-load/lwip-load.c"]
elif a.app in ("bearssl", "bearssl-review"):
    includes += [src/"inc", src/"src", src/"samples"]
    sample = (src/"samples/client_basic.c").read_text()
    start = sample.index("static const unsigned char TA0_DN")
    end = sample.index("#define TAs_NUM")
    (out/"anchors.h").write_text(sample[start:end])
    sources += sorted((src/"src").rglob("*.c")) + [HERE/"bear.c"]
else:
    includes += [src]
    flags += ["-DWOLFSSL_USER_SETTINGS"]
    crypt = "aes asn cpuid coding ecc error hash hmac kdf logging memory misc pwdbased random sha sha256 sha512 sp_int sp_c32 signature wc_encrypt wc_port wolfmath"
    impl = "ssl tls tls13 internal keys wolfio"
    sources += [src/"wolfcrypt/src"/(s+".c") for s in crypt.split()]
    sources += [src/"src"/(s+".c") for s in impl.split()]
    sources += [HERE/"wolf.c"]
    certs = {"root": "ca-ecc-cert.der", "leaf": "server-ecc.der", "key": "ecc-key.der"}
    (out/"credentials.h").write_text("\n".join(
        "static const unsigned char " + name + "[] = {" +
        ",".join(map(str, (src/"certs"/file).read_bytes())) + "};" for name,file in certs.items()))

if a.app.endswith("-review"):
    flags += ["-DRTOS_OPERATION_REVIEW"]
    sources += [HERE.parent/"operation-review/tls.c"]
cc = "arm-none-eabi-gcc"
def compile_source(source):
    key = hashlib.sha256(str(source).encode()).hexdigest()[:16]
    obj = out/(source.stem+"-"+key+".o")
    # The stock blinky demo traps libc malloc. Network libraries use newlib's heap.
    board_flags = ["-Dmalloc=blinky_unused_malloc_trap"] if source == out/"main.c" and a.app not in ("bearssl", "bearssl-review") else []
    sp.run([cc, *flags, *board_flags, *["-I"+str(p) for p in includes], "-c", source, "-o", obj], check=True)
    return obj

with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
    objs = list(pool.map(compile_source, sources))
link_flags = ["-Wl,--wrap=netif_loop_output"] if a.app == "lwip-load" else []
sp.run([cc,*flags, *link_flags, "-T"+str(out/"mps2_m3.ld"), "-nostartfiles", "--specs=nano.specs",
        "--specs=nosys.specs", "-Wl,--gc-sections", *objs, "-lm", "-o", out/"service.elf"], check=True)
