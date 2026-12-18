# FreeRTOS network service workloads

Each workload has its own Cortex-M3 firmware image, ordinary warm cache and offline SCOPT artifact. All three use the pinned FreeRTOS MPS2 board and the suite's vCPU-thread observer.

| Image | Timed operation | Outside the timing window |
|---|---|---|
| mongoose | Fetch the upstream device dashboard's index page. Mongoose runs its upstream dashboard handler and packed filesystem. Its HTTP client and server communicate over its TCP/IP stack using two in-guest Ethernet interfaces connected by a frame queue. | Initialize both interfaces and listeners, wait for link readiness, then measure through receipt of the entire response. Check HTTP 200 and compare the received gzip body with the packed index. |
| bearssl | Negotiate a fresh TLS 1.2 connection, validate the upstream example chain and hostname, send an HTTP status request, and return the response through the BearSSL record engine. | Load the example trust anchors, configure the contexts and obtain entropy. Check the negotiated version, engine errors and complete plaintext reply. |
| wolfssl | Negotiate a fresh TLS 1.3 connection with peer and hostname verification, send the same HTTP request and recover the response. wolfSSL uses its I/O callbacks with an in-memory byte stream. | Load the example trust anchor, certificate and key, configure contexts and obtain entropy. Check the negotiated version and complete plaintext reply. |

Both TLS endpoints run inside the measured vCPU. The TLS workloads use a fixed certificate-validation date within their pinned sample certificates' validity and fresh entropy for each VM. Negative controls using a mismatched hostname must fail on both libraries. The two workloads exercise different protocol versions, certificates and implementations. Each speedup compares the same firmware across three emulator/cache configurations.

## Build and replay

From the FastDyn checkout, set `suite` to the absolute path shown below. These commands use Git, curl, GNU patch, Python 3.10+, Arm GNU GCC with newlib-nano, and an ARM system QEMU. GCC 13.2.1 produced the measured images. The build uses upstream FreeRTOS startup with tracing disabled, the Cortex-M3 interrupt priority encoded for BASEPRI, and the supplied MPS2 vector and section-layout patch. The networking images that use newlib's allocator omit the blinky demo's malloc trap.

```sh
suite="$PWD/tools/scopt/experiments/rtos-apps"
mkdir network-work
cd network-work
git clone https://github.com/FreeRTOS/FreeRTOS.git
git -C FreeRTOS checkout --detach 48d4714c71da903b39baa4615b623525a0c0e2a3
git -C FreeRTOS submodule update --init FreeRTOS/Source FreeRTOS-Plus/Source/FreeRTOS-Plus-Trace
git clone --depth 1 --branch 7.24 https://github.com/cesanta/mongoose.git
git clone --depth 1 --branch v5.8.4-stable https://github.com/wolfSSL/wolfssl.git
curl -fLsS https://bearssl.org/bearssl-0.6.tar.gz -o bearssl-0.6.tar.gz
echo "6705bba1714961b41a728dfc5debbe348d2966c117649392f8c8139efc83ff14  bearssl-0.6.tar.gz" | sha256sum -c -
tar xf bearssl-0.6.tar.gz
for app in mongoose bearssl wolfssl; do
    source_dir=$app
    if [ "$app" = bearssl ]; then source_dir=bearssl-0.6; fi
    python3 "$suite/network-services/build.py" "$app" --source "$source_dir" --freertos FreeRTOS --out "build/$app"
    python3 "$suite/replay.py" "$app" --firmware "build/$app/service.elf" --qemu /path/to/stock/qemu-system-arm --out "stock/$app"
done
```

For cached runs, supply the matching firmware, a persistent observer and one cache per image as in the [suite replay instructions](../README.md#replay). The full comparison used SCOPT O4 IRQ, with a steady-phase profile starting at the FreeRTOS worker and a separate helper-count run. Fresh copies of the raw warm and published O4 cache were used for each timing trial. [Mongoose dashboard sources](https://github.com/cesanta/mongoose/tree/91b87a6bd8568f101680d4fc0db3d8773f74eb6c/tutorials/http/device-dashboard) · [BearSSL 0.6](https://bearssl.org/) · [wolfSSL sources](https://github.com/wolfSSL/wolfssl/tree/59f4fa568615396fbf381b073b220d1e8d61e4c2)
