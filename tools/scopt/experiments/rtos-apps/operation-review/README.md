# Timing audit of the other 21 RTOS workloads

The active audit covers 17 NuttX, two Zephyr and two FreeRTOS cases alongside the separate two-server HTTP investigation. The tables use the retained observations from the original timing campaign. FatFs is the clearest case where quoting a single percentage hides a large first-use cost. TLS shows smaller gains once a session is established. For the NuttX utilities, timing just the application body shifts the equal-program gain from 12.7% to 11.4%. Each figure compares SCOPT O4 against an ordinary warm cache on the same guest firmware. [Original suite](../README.md) · [HTTP server investigation](../network-services/http-load/README.md)

## What the controls found

- **FatFs.** The first write/read gained 37.2%. Repeating the full operation on another new file gained 85.6%, even though that operation still mounted, unmounted and remounted. With the volume already mounted, the gain was 88.0%. The large change follows first use. Removing the mount calls accounts for little of the difference between the two repeated cases. Each operation wrote and read all 18,809 bytes on the same 64 KiB RAM volume, checked EOF and compared the recovered file.
- **mbedTLS.** Parsing and validating the chain gained 71.0% on first use and 69.3% on repetition with fresh certificate contexts. Verification with the same DER inputs already parsed gained 71.9%. On ordinary warm cache, parsing took 0.90 ms per chain and verification took 739.75 ms. The original workload primarily measures certificate verification.
- **BearSSL and wolfSSL.** Both showed larger point estimates on handshake plus first HTTP exchange than on established-session traffic. The 48-triplet results give BearSSL +17.7% on the first exchange, +11.2% for 32 subsequent exchanges, and +11.4% for an 18,809-byte file. For wolfSSL the figures are +12.9%, +8.2% and +8.5%. The BearSSL short-exchange and wolfSSL file intervals include zero. Both endpoints run on one vCPU over each library's existing in-memory transport. Each exchange validates the request before answering and the recovered reply after timing. The file control checks every recovered byte.
- **NuttX.** The warm-cache share outside the application body ranged from 0.3% for hex2bin to 20.5% for LZF. This includes shell launch, task completion, any deferred I/O and boundary instrumentation. The body-only estimates for sort, tsort and qoiconv include zero. The reverse-order point estimates for tsort and qoiconv were negative, and the data are too noisy to establish an order-dependent regression in either. Each utility ran once per VM in each command order, apart from the two explicit redirection controls. Output verification followed each complete command.
- **Serial output.** Only sha256sum and MiniUnz called the instrumented UART routine during their original NuttX windows, with 81 and 172 calls respectively on each trace. Redirecting to tmpfs changed whole-command warm-cache vCPU time by −1.1% for sha256sum (95% interval −6.2% to +4.3%) and +4.6% for MiniUnz (+1.0% to +8.8%). Redirection adds file and shell work of its own. Neither case showed a clear SCOPT gain from removing console output.
- **Input size.** Four utilities processed two actual IANA data files, the 18,809-byte zone table and the 113,851-byte timezone database source. All four showed a gain over ordinary warm on both. For each utility the interval for the change in relative gain between the inputs spans zero. The files differ in contents and compressibility as well as size. These two inputs bound what the experiment establishes.
- **Idle time.** Separate stock-QEMU traces of the original images found zero instructions in the selected guest idle routines and zero WFI/WFE instructions in all 21 retained operations across three repeats. This checks guest idle execution. Host time spent descheduled is already excluded by the thread CPU clock. [Per-operation activity counts](activity.csv)

## Timings

Gains are percentages of throughput, calculated as the geometric mean of paired baseline vCPU time divided by SCOPT vCPU time, minus one. Per-arm times are medians. Intervals are 95% bootstrap intervals from 10,000 draws of complete triplets within each pinned CPU and, for the command harness, each guest command order. The NuttX aggregate weights each of the 17 retained programs equally and resamples their shared boots together. Unadjusted intervals describe individual endpoints. The extra windows are controls on the same applications, so combining them into a new 23-application average would give some applications extra weight.


### BearSSL on FreeRTOS

| Window | Operations | Warm ms/op | SCOPT ms/op | SCOPT vs warm (95% CI) | SCOPT vs stock |
|---|---:|---:|---:|---:|---:|
| first | 1 | 60.286 | 51.221 | +17.7% [+11.5, +24.3] | +79.6% |
| session32 | 32 | 0.043 | 0.037 | +11.2% [-1.0, +24.6] | +38.8% |
| file | 1 | 1.670 | 1.481 | +11.4% [+1.4, +22.7] | +30.8% |

| TLS window | Original timing blocks | Additional timing blocks |
|---|---:|---:|
| first | +20.1% | +15.3% |
| session32 | +17.5% | +5.3% |
| file | +13.8% | +9.1% |

Empty window, stock/warm/SCOPT µs, respectively — 36.1 19.4 20.7.

### wolfSSL on FreeRTOS

| Window | Operations | Warm ms/op | SCOPT ms/op | SCOPT vs warm (95% CI) | SCOPT vs stock |
|---|---:|---:|---:|---:|---:|
| first | 1 | 90.160 | 82.650 | +12.9% [+9.3, +17.6] | +51.4% |
| session32 | 32 | 0.080 | 0.075 | +8.2% [+1.5, +15.3] | +46.8% |
| file | 1 | 7.120 | 6.635 | +8.5% [-1.2, +19.3] | +33.2% |

| TLS window | Original timing blocks | Additional timing blocks |
|---|---:|---:|
| first | +16.0% | +9.9% |
| session32 | +8.9% | +7.4% |
| file | +5.5% | +11.5% |

Empty window, stock/warm/SCOPT µs, respectively — 36.4 19.6 20.8.

### mbedTLS and FatFs on Zephyr

| Window | Operations | Warm ms/op | SCOPT ms/op | SCOPT vs warm (95% CI) | SCOPT vs stock |
|---|---:|---:|---:|---:|---:|
| cert-first | 1 | 740.448 | 432.807 | +71.0% [+69.7, +72.1] | +72.2% |
| cert-repeat | 2 | 740.526 | 432.791 | +69.3% [+65.8, +72.0] | +68.0% |
| cert-parse | 2 | 0.900 | 0.543 | +64.9% [+59.8, +69.0] | +66.1% |
| cert-verify | 2 | 739.753 | 431.025 | +71.9% [+70.5, +73.2] | +69.7% |
| fs-first | 1 | 0.875 | 0.597 | +37.2% [+26.6, +47.3] | +347.8% |
| fs-remount | 1 | 0.582 | 0.291 | +85.6% [+70.5, +99.4] | +113.1% |
| fs-mounted | 1 | 0.534 | 0.258 | +88.0% [+72.4, +102.8] | +103.1% |

Empty window, stock/warm/SCOPT µs, respectively — 30.2 12.5 10.8.

### NuttX commands in both orders

| Application | Warm ms/command | Outside body, warm | Command gain | Body gain (95% CI) | Body gain forward / reverse |
|---|---:|---:|---:|---:|---:|
| sort | 13.113 | 3.1% | +4.1% | +3.7% [-0.5, +7.9] | +0.6% / +6.8% |
| join | 11.963 | 2.7% | +17.7% | +17.2% [+12.3, +22.7] | +17.9% / +16.5% |
| grep | 4.005 | 7.3% | +13.5% | +11.8% [+8.1, +16.6] | +13.5% / +10.1% |
| sed | 11.215 | 2.8% | +21.9% | +21.6% [+16.0, +27.1] | +23.7% / +19.6% |
| sha256sum | 2.298 | 10.6% | +13.6% | +11.1% [+2.3, +19.8] | +8.4% / +13.9% |
| tsort | 1.791 | 15.9% | +6.5% | +4.1% [-5.4, +14.4] | +10.5% / -2.0% |
| strings | 23.552 | 1.4% | +7.4% | +7.1% [+3.1, +11.2] | +4.3% / +10.0% |
| comm | 6.015 | 4.9% | +10.8% | +9.7% [+3.7, +16.2] | +12.1% / +7.3% |
| Hoedown | 1.833 | 16.7% | +13.7% | +11.9% [+3.3, +20.7] | +10.8% / +13.1% |
| Lua | 35.910 | 0.9% | +4.3% | +4.1% [+2.2, +6.1] | +4.8% / +3.5% |
| gzip | 1.677 | 18.5% | +23.6% | +20.9% [+13.8, +28.1] | +20.0% / +21.7% |
| MiniUnz | 2.263 | 12.3% | +11.4% | +8.6% [+2.3, +14.9] | +7.4% / +9.8% |
| LZF | 0.926 | 20.5% | +21.1% | +21.8% [+15.0, +27.5] | +21.2% / +22.3% |
| hex2bin | 67.528 | 0.3% | +8.4% | +8.3% [+6.5, +10.0] | +7.2% / +9.5% |
| cut | 13.209 | 2.3% | +14.8% | +14.4% [+10.5, +18.1] | +14.7% / +14.0% |
| fold | 3.492 | 8.5% | +16.3% | +14.9% [+8.8, +21.9] | +12.9% / +16.8% |
| qoiconv | 1.936 | 13.9% | +8.7% | +5.4% [-3.7, +14.9] | +13.7% / -2.4% |
| sha256sum-file | 2.236 | 12.7% | +13.3% | +11.2% [+1.2, +21.3] | +17.2% / +5.4% |
| MiniUnz-file | 2.611 | 15.8% | +13.2% | +10.7% [+3.0, +18.5] | +15.1% / +6.5% |


All 17 NuttX applications, command: +12.7% [+11.0, +14.3]


All 17 NuttX applications, body: +11.4% [+9.8, +13.0]

sha256sum, warm, redirect vs UART time change: -1.1% [-6.2, +4.3]

sha256sum, scopt, redirect vs UART time change: -0.8% [-5.6, +4.9]

MiniUnz, warm, redirect vs UART time change: +4.6% [+1.0, +8.8]

MiniUnz, scopt, redirect vs UART time change: +3.0% [-4.6, +10.9]

Empty window, stock/warm/SCOPT µs, respectively — 28.0 10.7 14.6.

### NuttX paired file inputs

| Window | Operations | Warm ms/op | SCOPT ms/op | SCOPT vs warm (95% CI) | SCOPT vs stock |
|---|---:|---:|---:|---:|---:|
| sha-small | 1 | 1.229 | 1.033 | +15.5% [+5.8, +25.5] | +28.7% |
| sha-large | 1 | 5.452 | 4.730 | +13.0% [+5.6, +20.7] | +15.6% |
| gzip-large | 1 | 4.035 | 3.045 | +33.1% [+23.7, +42.5] | +49.8% |
| gzip-small | 1 | 1.281 | 0.974 | +27.5% [+20.9, +34.0] | +44.4% |
| MiniUnz-small | 1 | 1.741 | 1.313 | +34.7% [+30.6, +39.8] | +45.6% |
| MiniUnz-large | 1 | 4.972 | 3.604 | +38.2% [+30.6, +45.9] | +52.5% |
| LZF-large | 1 | 3.177 | 2.382 | +33.3% [+24.5, +42.9] | +34.1% |
| LZF-small | 1 | 0.718 | 0.569 | +29.1% [+17.7, +46.9] | +23.6% |

| Program | Change in SCOPT/warm throughput ratio, larger vs smaller file (95% CI) |
|---|---:|
| sha | -2.2% [-7.1, +2.7] |
| gzip | +4.4% [-4.3, +14.0] |
| MiniUnz | +2.6% [-2.8, +7.7] |
| LZF | +3.2% [-7.2, +14.1] |

Empty window, stock/warm/SCOPT µs, respectively — 36.9 19.2 17.7.

## Measurement and replay

The five new firmware images used the existing guest marker and host thread-clock observer. Each image had its own raw cache, SCOPT capture and offline O4 IRQ build with edge and helper profiles. On the original NuttX command image, recording covered both guest orders and profiling used the forward order. The outer markers wrap the complete NSH command. Two additional markers wrap the built-in application from entry through return, or its success-path exit for LZF. The command interval includes both additional marker calls. On the size-control image, both inputs reside on tmpfs, each utility processes the small input once before measurement, each measured run starts with fresh outputs and each size pair alternates which size runs first by utility. The SHA-256 of the output is checked after every operation, including priming.

There were 24 matched stock/warm/SCOPT triplets per firmware. Each of six arm orders ran twice on each of two physical cores. For the two TLS images we collected another 24 triplets per image on two further cores with the same caches after seeing wide intervals in the initial series. The tables include both series separately and pooled. TLS entropy was fresh per VM. The 504 timed VMs all passed output and marker validation. There were zero incomplete timing attempts and zero cache discards in these samples. The observer checked the Linux thread ID against QMP during each run. The empty interval is per window, including for batched operations. We show the observed times without subtracting it. VM entry, cache loading, untimed preparation and shutdown are outside the reported windows. First-use translation inside them counts. All measurements came from one host.

To reproduce the tables from this directory, run the following commands. To reconstruct the scored CSV from the original raw archive, use its bundled extractor with its matching marker layout and retain the active workload rows.

```sh
python3 compare.py
archive=/path/to/rtos-operation-review
python3 "$archive/report/extract.py" "$archive" | awk -F, '$8 !~ /^uudecode\//' > recovered.csv
cmp samples.csv recovered.csv
```

The suite replay runner accepts `nuttx-review`, `nuttx-size-review` and `zephyr-review` with the bundled images. The NuttX command image accepts `--reverse`. Build `bearssl-review` and `wolfssl-review` with the existing FreeRTOS service build recipe and pass the result through `--firmware`. The updated NuttX command image passed stock replay in both orders and ordinary warm-cache replay. The original firmware and caches used to produce the timing data are identified in the artifact manifest. The Zephyr campaign used the Zephyr build environment's host shared-library path for all three arms. Replaying its cache with a different host library mapping produced a cache-signature rejection. Restoring the original library path reproduced successful replay. The rejection was outside the timing data. [Runtime and cache identities](artifacts.json) · [All individual trials in nanoseconds](samples.csv) · [Service build requirements](../network-services/README.md) · [Suite replay and cache requirements](../README.md#replay)

```sh
python3 ../replay.py nuttx-review --reverse --qemu /path/to/qemu-system-arm --out reversed
python3 ../replay.py nuttx-size-review --qemu /path/to/qemu-system-arm --out sizes
python3 ../replay.py zephyr-review --qemu /path/to/qemu-system-arm --out cert-and-files
```

The NuttX harness generator takes the original prepared suite apps tree. The separate size generator takes a clean prepared realutils directory and a copy of tzdata.zi matching the recorded 2026f digest. The Zephyr harness uses the existing suite assets and board configuration. The trace diagnostic takes an original unstripped ELF. Build it with the same QEMU plugin header as the stock executable and GLib development headers. TLS has no configured UART trace symbol, represented by an empty field in the activity CSV.

```sh
cc -shared -fPIC -O2 -I/path/to/qemu/include/qemu $(pkg-config --cflags glib-2.0) activity.c -o activity.so
python3 trace.py nuttx /path/to/original/nuttx.elf --qemu /path/to/stock/qemu-system-arm --plugin activity.so
```
