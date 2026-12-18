# RTOS application benchmarks

Across 23 application workloads, SCOPT O4 delivered **1.167×** the throughput of the ordinary warm cache and **2.197×** the throughput of stock QEMU. These are equal-application geometric means. Four workloads run on FreeRTOS, two on Zephyr and seventeen on NuttX, including ten from sbase. Each RTOS has a separate result in the table below.

The [HTTP server follow-up](network-services/http-load/README.md) measures lwIP and Mongoose on established connections and separates backlogged server work from client processing. The HTTP entries in the 23-application aggregate below retain the original single-request definition.

The timing audit of the other 21 workloads compares first and repeated file operations, handshake and established TLS traffic, and whole commands with their application bodies. It also tests command order, serial output and two real input sizes. [Per-workload timing audit](operation-review/README.md)

Across the same 23 applications in the audited runs, the equal-workload throughput gains were **20.75% over ordinary warm and 69.75% over stock** for the body or established operation, and **14.62% and 99.26%**, respectively, for the first operation or whole command. These are recalculations of the recorded paired vCPU times after retiring the decoder workload. The bundled NuttX command images also omit that job from execution. [Audited per-workload percentages](audited-speedups.csv) · [Firmware used for the original timings](https://github.com/boardrunner2049/FastDyn/tree/629e0bff383fe3625f99e0cf427b9ae05869432c/tools/scopt/experiments/rtos-apps)

## What ran

| RTOS and guest | Application work | Correctness check |
|---|---|---|
| FreeRTOS, Cortex-M3 | An lwIP client requests the built-in HTTP server's index over TCP loopback. The application measures the request through connection close. | Check HTTP status and compare the entire response with lwIP's packaged index. |
| FreeRTOS, Cortex-M3 | Mongoose serves its device dashboard index over TCP using two guest Ethernet interfaces. | Require HTTP 200 and the complete packed gzip body. |
| FreeRTOS, Cortex-M3 | BearSSL negotiates TLS 1.2 and exchanges an HTTP request and reply. | Require hostname and chain verification, TLS 1.2, and the expected application data. |
| FreeRTOS, Cortex-M3 | wolfSSL negotiates TLS 1.3 and exchanges an HTTP request and reply. | Require hostname and chain verification, TLS 1.3, and the expected application data. |
| Zephyr, Cortex-M3 | mbedTLS parses the Let's Encrypt E5 intermediate and ISRG Root X2 DER certificates and verifies the certificate chain. | The X.509 verifier must return success. This workload exercises certificate verification only. |
| Zephyr, Cortex-M3 | ChaN FatFs mounts a 64 KiB RAM disk, writes the IANA zone table, closes the file, unmounts, remounts, reads to EOF, closes and unmounts. Volume initialization precedes the timed operation. | Check file-system calls, length and EOF, then compare the recovered bytes with the input after timing. |
| NuttX, Cortex-M7 | sort, join, grep, sed, sha256sum, tsort, strings, comm, cut and fold process IANA zone and country data, package dependencies, Markdown and ARM firmware. | Check application exit status and host-derived output digests. |
| NuttX, Cortex-M7 | Hoedown renders its README. Lua runs a dkjson script to make a country report. gzip, MiniUnz and LZF recover zone data. hex2bin reconstructs a firmware image. qoiconv converts an application icon from PNG to QOI. | Check application exit status and the digest of each generated file. |

These are 23 application cases in six firmware images. The three new FreeRTOS images each run one application. [Network applications, build and validation](network-services/README.md) Programs within an image run in a fixed order, so later jobs can reuse translations from earlier jobs. NuttX timings include launching the actual NSH command and writing its output. The network and disk workloads exercise guest software using guest loopback, in-guest Ethernet, in-memory TLS streams and RAM storage. Physical NIC and storage latency are outside their scope. The images and per-command inputs are fixed. [NuttX commands and expected digests](nuttx-jobs.json) · [Guest measurement code](guest) · [Image hashes, source revisions and inputs](provenance.json)

## Timing

Each comparison starts a fresh VM. Stock is upstream QEMU 10.0.50 with its normal in-process TCG cache. Warm is the cache-enabled QEMU running an ordinary cache recorded with two full guest passes. SCOPT is the same executable loading an offline O4 IRQ-profiled cache derived from that raw cache. Both cached arms use a fresh copy per trial. The profile and helper-count collection runs are separate from measurement. The comparison times the published O4 candidate directly against the ordinary warm cache. It does not apply a winner-selection rule.

Guest markers bracket each operation. A host observer takes timestamps on the executing thread using CLOCK_THREAD_CPUTIME_ID. The runner verifies its Linux TID against QMP and verifies the order of every guest marker. Boot, cache loading, post-operation checks and shutdown fall outside the intervals. Translation and dispatch that occur during an operation count. Each boot also measures an empty pair of markers. The tables report the observed deltas without subtracting this calibration.

One host (Intel Xeon w5-3435X), two pinned physical cores per image, two rounds of all six arm orders on each core, 24 matched triplets per application. lwIP, BearSSL and Zephyr used cores 3 and 13, NuttX used 2 and 11, Mongoose used 5 and 15, and wolfSSL used 4 and 14. All 432 timed VMs passed, with zero incomplete attempts. The CSV contains 1,656 application measurements and 432 empty intervals. Times are per-arm medians in milliseconds. Speedup is the geometric mean of paired baseline time divided by SCOPT time. Ratios above 1 favor SCOPT. The 95% bootstrap intervals use 10,000 draws of complete blocks within each core and preserve shared boots for applications in the same image. These intervals describe repeated runs with these inputs on this host.

| Guest image | Application | Stock ms | Warm ms | SCOPT ms | SCOPT vs warm (95% CI) | SCOPT vs stock (95% CI) |
|---|---|---:|---:|---:|---:|---:|
| freertos | lwIP-httpd | 6.151 | 0.673 | 0.695 | 0.975× [0.941, 1.020] | 9.070× [8.804, 9.380] |
| zephyr | mbedTLS | 714.290 | 704.624 | 405.389 | 1.745× [1.736, 1.753] | 1.765× [1.756, 1.774] |
| zephyr | FatFs | 2.723 | 0.822 | 0.539 | 1.528× [1.498, 1.565] | 5.011× [4.939, 5.078] |
| nuttx | sort | 16.034 | 13.113 | 12.155 | 1.075× [1.048, 1.103] | 1.292× [1.257, 1.325] |
| nuttx | join | 12.615 | 11.444 | 10.007 | 1.125× [1.100, 1.148] | 1.228× [1.207, 1.249] |
| nuttx | grep | 4.507 | 3.713 | 3.319 | 1.121× [1.101, 1.143] | 1.363× [1.337, 1.388] |
| nuttx | sed | 18.474 | 10.820 | 8.447 | 1.277× [1.255, 1.301] | 2.367× [2.105, 2.767] |
| nuttx | sha256sum | 2.992 | 2.704 | 2.328 | 1.177× [1.152, 1.200] | 1.285× [1.250, 1.322] |
| nuttx | tsort | 2.166 | 1.739 | 1.469 | 1.182× [1.157, 1.205] | 1.480× [1.438, 1.521] |
| nuttx | strings | 22.440 | 21.041 | 19.994 | 1.040× [1.010, 1.065] | 1.129× [1.095, 1.164] |
| nuttx | comm | 5.967 | 5.584 | 5.123 | 1.099× [1.071, 1.128] | 1.165× [1.129, 1.200] |
| nuttx | Hoedown | 5.930 | 1.727 | 1.412 | 1.207× [1.159, 1.249] | 4.114× [3.933, 4.271] |
| nuttx | Lua | 67.424 | 34.778 | 33.045 | 1.049× [1.033, 1.062] | 2.067× [2.015, 2.127] |
| nuttx | gzip | 5.718 | 1.610 | 1.330 | 1.199× [1.176, 1.223] | 4.309× [4.239, 4.379] |
| nuttx | MiniUnz | 8.353 | 2.280 | 1.890 | 1.197× [1.168, 1.223] | 5.061× [4.086, 6.645] |
| nuttx | LZF | 2.340 | 0.898 | 0.698 | 1.286× [1.259, 1.313] | 3.358× [3.283, 3.436] |
| nuttx | hex2bin | 61.695 | 61.217 | 57.921 | 1.065× [1.057, 1.073] | 1.069× [1.062, 1.077] |
| nuttx | cut | 13.276 | 12.597 | 10.967 | 1.136× [1.119, 1.153] | 1.214× [1.199, 1.229] |
| nuttx | fold | 3.797 | 3.243 | 2.789 | 1.155× [1.131, 1.178] | 1.363× [1.340, 1.388] |
| nuttx | qoiconv | 5.059 | 1.963 | 1.760 | 1.114× [1.095, 1.133] | 2.869× [2.793, 2.941] |
| freertos-mongoose | Mongoose | 6.841 | 0.879 | 0.882 | 0.996× [0.983, 1.009] | 7.710× [7.602, 7.819] |
| freertos-bearssl | BearSSL | 79.249 | 54.388 | 35.888 | 1.232× [1.138, 1.332] | 1.974× [1.860, 2.088] |
| freertos-wolfssl | wolfSSL | 118.814 | 88.992 | 80.526 | 1.095× [1.086, 1.105] | 1.479× [1.462, 1.496] |

| Equal application weight | SCOPT vs warm | SCOPT vs stock |
|---|---:|---:|
| freertos | 1.070× [1.046, 1.094] | 3.780× [3.716, 3.845] |
| zephyr | 1.633× [1.615, 1.653] | 2.974× [2.949, 2.997] |
| nuttx | 1.145× [1.137, 1.154] | 1.866× [1.826, 1.915] |
| All | 1.167× [1.159, 1.175] | 2.197× [2.161, 2.239] |

| Empty window, median µs | Stock | Warm | SCOPT |
|---|---:|---:|---:|
| freertos | 31.2 | 15.1 | 15.3 |
| zephyr | 27.5 | 11.2 | 9.8 |
| nuttx | 32.4 | 18.1 | 17.1 |
| freertos-mongoose | 38.7 | 22.2 | 22.4 |
| freertos-bearssl | 31.3 | 15.1 | 16.0 |
| freertos-wolfssl | 31.4 | 14.9 | 15.3 |

Both HTTP servers show a large speedup over stock QEMU. Most of that benefit was already present with the ordinary warm cache. For Mongoose and lwIP HTTP, the incremental SCOPT intervals both span 1×. The [original 21-workload report](https://github.com/boardrunner2049/FastDyn/blob/9141b06a79b5cd2bef7172e23197e0270f3c4399/tools/scopt/experiments/rtos-apps/README.md) preserves the previous suite and measurements.

## Replay

On Linux x86-64 with Python 3.10+, a C compiler, util-linux and an ARM system QEMU, run the following commands from this directory. Use trusted images with semihosting enabled. For Mongoose, BearSSL or wolfSSL, build the dedicated image and pass its path with `--firmware`. [FreeRTOS service build instructions](network-services/README.md) Each invocation creates a fresh output directory containing the guest console, boundary records and verified per-application vCPU nanoseconds.

```sh
cc -O2 -fPIC -shared vcpu-clock.c -ldl -o "$PWD/vcpu-clock.so"
python3 replay.py zephyr --observer "$PWD/vcpu-clock.so" --qemu /path/to/stock/qemu-system-arm --out stock-zephyr
python3 replay.py zephyr --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --record raw.sc --capture --out train-cold
python3 replay.py zephyr --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --record raw.sc --capture --out train-warm
python3 replay.py zephyr --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --cache raw.sc --out warm-zephyr
python3 replay.py zephyr --observer "$PWD/vcpu-clock.so" --qemu /path/to/sc/qemu-system-arm --cache /path/to/published/cache.sc --out scopt-zephyr
python3 summarize.py
```

Use a separate training cache per firmware image. The SCOPT import consumes the raw cache and capture sidecars. The experiment collected a steady-phase edge profile at the guest entry symbol (worker, main or appbench_main) and a whole-run helper-site profile before compiling with `-O4 --o4-runtime irq`. The cache signature binds the QEMU executable and mapped host libraries, including the measurement observer. Keep their paths and identities stable across training and replay. The runner rejects a reported cache discard. The bundled replay images omit debug sections. The updated NuttX image passed stock replay and ordinary cache recording and replay. Historical cache identities refer to the firmware used in the timed campaign. [Raw nanoseconds and arm order](samples.csv) · [SCOPT workflow](../../docs/workflow.md) · [Third-party notices for the bundled images](images/third-party-notices.tar.gz)
