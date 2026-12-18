"""Instrument a prepared flat NuttX suite guest. The CLI commands and inputs come from nuttx-jobs.json."""
import json
from pathlib import Path
import sys

suite = Path(__file__).resolve().parents[1]
apps = Path(sys.argv[1])
jobs = json.loads((suite/"nuttx-jobs.json").read_text())
jobs.append({"name":"sha256sum-file","cmd":"sha256sum /etc/http.bin > /data/digest",
             "verify":[["cat /data/digest", next(j["expect"] for j in jobs if j["name"]=="sha256sum")]],
             "setup":[]})
unzip = next(j for j in jobs if j["name"] == "MiniUnz")
jobs.append({"name":"MiniUnz-file", "cmd":unzip["cmd"]+" > /data/unzip.log", "setup":[],
             "verify":[*unzip["verify"],["cat /data/unzip.log","extracting: zonedata"]]})
functions = sorted({j["cmd"].split()[0] for j in jobs})
builtin = apps/"builtin/builtin_list.c"
orig = builtin.read_text()
anchor = "const struct builtin_s g_builtins[]"
if "audit_cli_" in orig:
    raise SystemExit("Use a fresh copy of builtin_list.c")
builtin.write_text(orig.replace(anchor, "\n".join(
    f"extern int audit_cli_{f}(int, char **);\n#define {f}_main audit_cli_{f}" for f in functions
) + "\n" + anchor))
src = ['#include "benchgate.h"', '#include <stdio.h>', '#include <stdlib.h>', '#include <unistd.h>',
       'static volatile unsigned body_mark;',
       'static void run(const char *s){int rc=system(s); if(rc)printf("CMDERR %d %s\\n",rc,s);}',
       'static int reverse_order(void){static const char f[]="reverse.flag"; uintptr_t a[]={(uintptr_t)f,0,sizeof(f)-1}; int fd=semi_call(1,a); if(fd<0)return 0; a[0]=fd;semi_call(2,a);return 1;}']
for f in functions:
    src += [f'extern int {f}_main(int, char **);',
            f'int audit_cli_{f}(int argc,char **argv){{ unsigned n=body_mark;if(n)gate(n);'
            f'int rc={f}_main(argc,argv); if(n)gate(n+1);return rc;}}']
for i,j in enumerate(jobs):
    src += [f'static void job{i}(unsigned marker){{',
            f'puts("APP {i+1}");']
    if j['name'] in ('MiniUnz','MiniUnz-file'):
        src.append('unlink("/data/zonedata");')
    for cmd in j['setup']:
        src += ['unlink("/data/archive");' if cmd=='rm -f /data/archive' else f'run({json.dumps(cmd)});']
    src += ['body_mark=marker+1; gate(marker);', f'run({json.dumps(j["cmd"])});',
            'gate(marker+3);body_mark=0;']
    src += [f'run({json.dumps(cmd)});' for cmd,_ in j.get('verify',[])]
    src += ['}']
src += ['int main(int argc,char **argv){(void)argc;(void)argv;run("mount -t tmpfs /data");',
        'int rev=reverse_order();puts(rev?"ORDER reverse":"ORDER forward");gate(1);gate(2);',
        'void (*jobs[])(unsigned)={'+','.join(f'job{i}' for i in range(len(jobs)))+'};',
        'for(unsigned i=0;i<sizeof(jobs)/sizeof(*jobs);i++){unsigned j=rev?sizeof(jobs)/sizeof(*jobs)-1-i:i;jobs[j](3+i*4);}',
        'puts("ALLDONE"); fflush(stdout);return 0;}']
(apps/"system/realutils/appbench.c").write_text("\n".join(src)+"\n")
# This CLI exits from its success path instead of returning from main.
lzf = apps/"system/lzf/Makefile"
lzf.write_text(lzf.read_text().replace("include $(APPDIR)/Application.mk",
    "CFLAGS += -Dexit=audit_lzf_exit\ninclude $(APPDIR)/Application.mk"))
with (apps/"system/realutils/appbench.c").open("a") as f:
    f.write("void audit_lzf_exit(int rc){if(body_mark)gate(body_mark+1);exit(rc);}\n")
