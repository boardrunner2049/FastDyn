"""Report paired vCPU throughput changes; resample triplets within core and CLI order."""
from collections import defaultdict
import csv
import json
from itertools import permutations
from math import exp, log
from pathlib import Path
from random import Random
from statistics import mean, median

ROOT = Path(__file__).resolve().parent
ARMS = ("stock","warm","scopt")


def load():
    data = defaultdict(lambda: defaultdict(dict))
    orders = defaultdict(dict)
    with (ROOT/"samples.csv").open() as f:
        for row in csv.DictReader(f):
            board, arm = row["firmware"], row["arm"]
            key = int(row["core"]), row["order"], int(row["block"])
            cell = data[board][row["window"]].setdefault(key,{})
            if arm in cell:
                raise ValueError("Duplicate arm")
            cell[arm] = int(row["vcpu_ns"])
            orders[board,key][int(row["position"])] = arm
    for board,windows in data.items():
        keys = set(windows["empty"])
        if len(keys)!=(48 if board in ("bearssl","wolfssl") else 24) or any(set(w)!=keys for w in windows.values()):
            raise ValueError("Incomplete blocks")
        groups = {(cpu,order) for cpu,order,_ in keys}
        for cpu,order in groups:
            seqs = [tuple(orders[board,k][p] for p in range(3)) for k in keys if k[:2]==(cpu,order)]
            if sorted(seqs) != sorted(list(permutations(ARMS))*(1 if board=="nuttx" else 2)):
                raise ValueError("Unbalanced arm order")
        for runs in windows.values():
            if any(set(v)!=set(ARMS) or min(v.values())<=0 for v in runs.values()):
                raise ValueError("Invalid sample")
    return data


def resample(keys,seed):
    rng=Random(seed)
    strata=[[i for i,k in enumerate(keys) if k[:2]==g] for g in sorted({k[:2] for k in keys})]
    return [[i for group in strata for i in rng.choices(group,k=len(group))] for _ in range(10000)]


def effect(logs,draws):
    boot=sorted(sum(logs[i] for i in d)/len(d) for d in draws)
    return [100*(exp(x)-1) for x in (mean(logs),boot[249],boot[9749])]


def ci(values):
    return "%+.1f%% [%+.1f, %+.1f]" % tuple(values)


def report():
    data=load()
    for board in ("bearssl","wolfssl","zephyr","nuttx","nuttx-size"):
        windows=data[board];keys=sorted(windows["empty"]);draws=resample(keys,8153)
        def logs(w,baseline):
            return [log(w[k][baseline]/w[k]["scopt"]) for k in keys]
        print("\n",board)
        if board!="nuttx":
            print("| Window | Operations | Warm ms/op | SCOPT ms/op | SCOPT vs warm (95% CI) | SCOPT vs stock |")
            print("|---|---:|---:|---:|---:|---:|")
            for name in windows:
                if name=="empty":continue
                n={"session32":32,"cert-parse":2,"cert-verify":2,"cert-repeat":2}.get(name,1)
                w=windows[name];warm,opt=(median(v[a] for v in w.values())/(1e6*n) for a in ARMS[1:])
                print(f"| {name} | {n} | {warm:.3f} | {opt:.3f} | {ci(effect(logs(w,'warm'),draws))} | {100*(exp(mean(logs(w,'stock')))-1):+.1f}% |")
        else:
            print("| Application | Warm ms/command | Outside body, warm | Command gain | Body gain (95% CI) | Body gain forward / reverse |")
            print("|---|---:|---:|---:|---:|---:|")
            apps=[j['name'] for j in json.loads((ROOT.parent/'nuttx-jobs.json').read_text())]
            for name in [*apps, 'sha256sum-file', 'MiniUnz-file']:
                outer=windows[name+"/command"];inner=windows[name+"/body"]
                assert all(inner[k][a]<outer[k][a] for k in keys for a in ARMS)
                share=median(100*(1-inner[k]["warm"]/outer[k]["warm"]) for k in keys)
                l=logs(inner,"warm");e=effect(l,draws)
                by=[100*(exp(mean(x for k,x in zip(keys,l) if k[1]==o))-1) for o in ('forward','reverse')]
                print(f"| {name} | {median(v['warm'] for v in outer.values())/1e6:.3f} | {share:.1f}% | {100*(exp(mean(logs(outer,'warm')))-1):+.1f}% | {ci(e)} | {by[0]:+.1f}% / {by[1]:+.1f}% |")
            for phase in ('command','body'):
                ratios=[mean(log(windows[f'{app}/{phase}'][k]['warm']/windows[f'{app}/{phase}'][k]['scopt'])
                             for app in apps) for k in keys]
                print(f"\nAll {len(apps)} NuttX applications, {phase}: {ci(effect(ratios,draws))}")
            for name in ('sha256sum','MiniUnz'):
                tty=windows[name+'/command'];file=windows[name+'-file/command']
                for a in ARMS[1:]:
                    delta=effect([log(file[k][a]/tty[k][a]) for k in keys],draws)
                    print(f"{name}, {a}, redirect vs UART time change: {ci(delta)}")
        if board in ("bearssl","wolfssl"):
            primary = {"bearssl": (3,13), "wolfssl": (4,14)}[board]
            print("\n| TLS window | Original timing blocks | Additional timing blocks |")
            print("|---|---:|---:|")
            for name in ("first","session32","file"):
                values=logs(windows[name],"warm")
                gains=[100*(exp(mean(v for k,v in zip(keys,values) if (k[0] in primary)==first))-1)
                       for first in (True,False)]
                print(f"| {name} | {gains[0]:+.1f}% | {gains[1]:+.1f}% |")
        if board=="nuttx-size":
            print("\n| Program | Change in SCOPT/warm throughput ratio, larger vs smaller file (95% CI) |")
            print("|---|---:|")
            for app in ("sha","gzip","MiniUnz","LZF"):
                big=logs(windows[app+"-large"],"warm")
                small=logs(windows[app+"-small"],"warm")
                print(f"| {app} | {ci(effect([b-s for b,s in zip(big,small)],draws))} |")
        print("Empty window, stock/warm/SCOPT µs:",*[round(median(v[a] for v in windows["empty"].values())/1e3,1) for a in ARMS])

if __name__=="__main__":
    report()
