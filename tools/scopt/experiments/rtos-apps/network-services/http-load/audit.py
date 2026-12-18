"""Count guest polls, packet activity, idle task instructions and WFI/WFE in marker windows."""
import argparse
from pathlib import Path
import re
import subprocess
import tempfile
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("workload", choices=("lwip-first", "mongoose-first", "lwip-load", "mongoose-load"))
parser.add_argument("--qemu", required=True, type=Path)
parser.add_argument("--firmware", required=True, type=Path)
parser.add_argument("--plugin", required=True, type=Path)
parser.add_argument("--core", required=True, type=int)
parser.add_argument("--runs", type=int, default=5)
args = parser.parse_args()
is_lwip = args.workload.startswith("lwip")
is_first = args.workload.endswith("first")
table = subprocess.check_output(["arm-none-eabi-nm", "-S", args.firmware], text=True)
symbols = {name: (int(addr,16), int(size,16)) for addr,size,name in
           re.findall(r"^([0-9a-f]+) ([0-9a-f]+) \w (\S+)$", table, re.M)}
poll = ("netif_poll_all" if is_first else "netif_poll") if is_lwip else "mg_mgr_poll"
points = ["gate", poll, "tcp_input" if is_lwip else "mg_tcpip_rx",
          "netif_loop_output" if is_lwip else ("transmit" if is_first else "tx"), "prvIdleTask"]
pcs = [symbols[s][0] for s in points] + [sum(symbols["prvIdleTask"])]
plugin = ",".join([str(args.plugin.resolve()), *(hex(addr) for addr in pcs)])
for n in range(args.runs):
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory)/"console.log"
        with log.open("wb", buffering=0) as stream:
            command = ["taskset","-c",str(args.core),"setarch","x86_64","-R",str(args.qemu.resolve()),
                       "-M","mps2-an385","-cpu","cortex-m3","-kernel",str(args.firmware.resolve()),
                       "-icount","shift=4,sleep=off","-accel","tcg,thread=single,tb-size=96",
                       "-display","none","-monitor","none","-serial","stdio","-semihosting-config",
                       "enable=on,target=native","-plugin",plugin]
            proc = subprocess.Popen(command, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic()+60
                while b"ALLDONE\n" not in log.read_bytes().replace(b"\r",b""):
                    if proc.poll() is not None or time.monotonic()>deadline:
                        raise RuntimeError(log.read_text(errors="replace"))
                    time.sleep(.02)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.wait(timeout=10)
        lines=log.read_text().splitlines()
        expected=(["RESULT h 0" if is_lwip else "RESULT service 0"] if is_first
                  else ["RESULT first 1","RESULT sequential 64","RESULT server 16"])
        events=[s for s in lines if s.startswith("POLL_AUDIT")]
        if not all(s in lines for s in expected) or len(events)!=len(expected):
            raise ValueError(lines)
        for s in events:print(args.workload,n,s,flush=True)
