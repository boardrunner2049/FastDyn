"""Write one throughput comparison per RTOS workload to stdout as CSV."""
import csv
import json
from math import expm1, log
from pathlib import Path
from runpy import run_path
from statistics import mean
import sys

HERE = Path(__file__).resolve().parent
HTTP = HERE / "network-services" / "http-load"


def workloads():
    # Reuse both timing audits' triplet and counterbalancing checks.
    load_http = run_path(str(HTTP / "compare.py"))["load"]
    campaigns = [load_http(HTTP / name) for name in ("vcpu.csv", "vcpu-retrained.csv")]
    for app, name, page in (("lwip", "lwIP HTTP", "index page"),
                            ("mongoose", "Mongoose", "device dashboard")):
        samples = [{arm: windows["server"] for arm, windows in block.items()}
                   for campaign in campaigns for block in campaign[app].values()]
        yield "FreeRTOS", name, f"Serve the {page} to 16 backlogged HTTP clients", samples

    data = run_path(str(HERE / "operation-review" / "compare.py"))["load"]()
    for name, version in (("BearSSL", "1.2"), ("wolfSSL", "1.3")):
        yield ("FreeRTOS", name, f"Exchange 32 HTTP requests and replies over an established TLS {version} session",
               data[name.lower()]["session32"].values())
    yield ("Zephyr", "mbedTLS", "Verify the pre-parsed E5 certificate chain twice against ISRG Root X2",
           data["zephyr"]["cert-verify"].values())
    yield ("Zephyr", "FatFs", "Write and read back an 18,809-byte file on a mounted RAM volume",
           data["zephyr"]["fs-mounted"].values())
    for job in json.loads((HERE / "nuttx-jobs.json").read_text()):
        yield "NuttX", job["name"], job["workload"], data["nuttx"][job["name"] + "/body"].values()


def report():
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("rtos", "application", "workload", "scopt_vs_warm_pct", "scopt_vs_stock_pct"))
    results = []
    for rtos, application, workload, samples in workloads():
        gains = [mean(log(row[baseline] / row["scopt"]) for row in samples)
                 for baseline in ("warm", "stock")]
        results.append(gains)
        writer.writerow([rtos, application, workload, *[round(100 * expm1(g), 3) for g in gains]])
    writer.writerow(["", "Suite average", "Equal-workload geometric mean",
                     *[round(100 * expm1(mean(column)), 3) for column in zip(*results)]])


if __name__ == "__main__":
    report()
