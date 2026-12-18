# RTOS application benchmarks

Across 19 workloads, SCOPT O4 delivered **23.23% more throughput than ordinary warm cache** and **84.11% more than stock QEMU**. Each workload contributes once to the geometric mean. The results use the existing matched vCPU-thread measurements on one Intel Xeon w5-3435X host.

| RTOS | Application | Workload measured | SCOPT vs ordinary warm | SCOPT vs stock |
|---|---|---|---:|---:|
| FreeRTOS | lwIP HTTP | Serve the index page to 16 backlogged HTTP clients | +97.32% | +105.77% |
| FreeRTOS | Mongoose | Serve the device dashboard to 16 backlogged HTTP clients | +58.94% | +79.44% |
| FreeRTOS | BearSSL | Exchange 32 HTTP requests and replies over an established TLS 1.2 session | +11.21% | +38.76% |
| FreeRTOS | wolfSSL | Exchange 32 HTTP requests and replies over an established TLS 1.3 session | +8.16% | +46.78% |
| Zephyr | mbedTLS | Verify the pre-parsed E5 certificate chain twice against ISRG Root X2 | +71.86% | +69.71% |
| Zephyr | FatFs | Write and read back an 18,809-byte file on a mounted RAM volume | +88.01% | +103.07% |
| NuttX | grep | Filter IANA timezone names containing Europe/ | +11.76% | +30.22% |
| NuttX | sed | Rewrite the Europe/ prefix to EU: in IANA timezone names | +21.62% | +99.33% |
| NuttX | sha256sum | Hash the 31,860-byte code section of the HTTP-server firmware | +11.12% | +18.85% |
| NuttX | tsort | Topologically order the package dependency list | +4.05% | +33.07% |
| NuttX | strings | Extract printable runs of at least 10 characters from the firmware code | +7.13% | +9.28% |
| NuttX | Hoedown | Render the Hoedown Markdown README as HTML | +11.94% | +328.32% |
| NuttX | Lua | Decode country data with dkjson and write a sorted country report | +4.14% | +96.79% |
| NuttX | gzip | Decompress the 18,809-byte IANA zone table from gzip | +20.85% | +293.35% |
| NuttX | MiniUnz | Extract the 18,809-byte IANA zone table from a ZIP archive | +8.62% | +89.10% |
| NuttX | LZF | Decompress the 18,809-byte IANA zone table from LZF | +21.79% | +195.79% |
| NuttX | cut | Extract field three from the IANA zone table | +14.36% | +23.72% |
| NuttX | fold | Wrap the Hoedown Markdown README at 72 columns | +14.87% | +43.02% |
| NuttX | qoiconv | Convert a 32×32 media-play icon from PNG to QOI | +5.37% | +185.20% |
|  | Suite average | Equal-workload geometric mean | +23.23% | +84.11% |

The HTTP server timers run from the start of server processing through queuing the replies. The TLS timers include both endpoints. Each NuttX timer covers execution of the named utility, including its input and output. The suite verifies the results against expected responses, bytes or digests. [Commands and expected outputs](nuttx-jobs.json) · [HTTP server measurements](network-services/http-load/README.md) · [Other application measurements](operation-review/README.md)

## Replay

Each trial starts a fresh VM. Guest markers bracket the operation listed in the table. The host observer reads the executing vCPU thread’s CPU clock and checks its thread ID against QMP. Boot, cache loading and VM shutdown fall outside the markers. Translation and dispatch during the named operation count.

Stock uses upstream QEMU 10.0.50. The two cached arms use the same cache-enabled executable. Ordinary warm loads the recorded translation cache. SCOPT loads the offline O4 IRQ artifact compiled from that cache. The host runs the three arms in counterbalanced order. For each workload, the reported percentage is 100 times its geometric mean of paired baseline time divided by SCOPT time, minus 100. The suite average uses the unrounded workload ratios. [Scored results as CSV](audited-speedups.csv) · [SCOPT workflow](../../docs/workflow.md)

From this directory, reproduce the scored CSV from the recorded samples and check it byte for byte.

```sh
python3 summarize.py > recovered.csv
cmp recovered.csv audited-speedups.csv
```

For guest replay, use the suite's Linux x86-64 host observer, ARM QEMU, trusted firmware and semihosting. Use the `lwip-load` and `mongoose-load` images for the HTTP rows, `bearssl-review` and `wolfssl-review` for TLS, and `zephyr-review` and `nuttx-review` for the other rows. Keep the observer and runtime identities stable between recording and cached replay. The recorded measurements used the firmware and caches identified in the audit manifests. [HTTP build and replay](network-services/http-load/README.md#reproduce) · [TLS service builds](network-services/README.md) · [Zephyr and NuttX replay](operation-review/README.md#measurement-and-replay) · [Third-party notices](images/third-party-notices.tar.gz)

For example, record and replay an ordinary cache for the Zephyr benchmark image using the same observer throughout.

```sh
cc -O2 -fPIC -shared vcpu-clock.c -ldl -o vcpu-clock.so
python3 replay.py zephyr-review --observer "$PWD/vcpu-clock.so" --qemu /path/to/stock/qemu-system-arm --out stock-zephyr
python3 replay.py zephyr-review --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --record raw.sc --capture --out train-cold
python3 replay.py zephyr-review --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --record raw.sc --capture --out train-warm
python3 replay.py zephyr-review --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --cache raw.sc --out warm-zephyr
python3 replay.py zephyr-review --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --cache /path/to/published/cache.sc --out scopt-zephyr
```
