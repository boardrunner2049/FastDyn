# HTTP first request and sustained service

We compared the ordinary warm cache with SCOPT O4 on the same firmware, requests and machine. The earlier lwIP and Mongoose cases each fetched one page on a new connection. The original lwIP timing included connection close, and Mongoose stopped when its client received the whole HTTP response. Those are first-request measurements.

## Where the vCPU time goes

In five diagnostic runs of each original ELF on upstream QEMU, the lwIP window contained one loopback poll, which processed 12 incoming TCP packets. Mongoose made ten manager polls. One interval had no packets and accounted for a median 0.49% of its diagnostic vCPU time. Neither guest executed instructions in the FreeRTOS idle task or a WFI/WFE instruction in the window. The callback timestamps include instrumentation and stock TCG translation. A packet-free poll can also do application work. Use the diagnostic for activity attribution and the uninstrumented runs below for throughput.

All three windows in the follow-up share the same cache and execute in this order in each VM.

| Window | Work inside the vCPU interval |
|---|---|
| First request | Connect, request the index page and receive the response. lwIP waits for connection close. The stack and listener are ready when timing starts. |
| Sequential keep-alive | After an untimed successful request on a fresh connection, send and receive 64 complete responses over that connection with no think time. Includes both TCP endpoints and client response collection. |
| Backlogged server only | Establish and prime 16 keep-alive connections and enqueue one request per connection before opening the window. Run the server until it has handed the replies to the outbound queue. Stop timing before the client processes any reply. |

For lwIP, the benchmark uses the normal loopback enqueue operation with a separate queue for outbound frames while the server drains its input. For Mongoose, the guest runs only the server manager while it has queued input or pending HTTP output. After closing the window, only the client side drains the response frames. A short response, a missing response, HTTP failure, or incorrect page contents fails the trial. The guest checks every response against its own server's packaged index. Checks of completed body bytes occur after the timed windows. In the diagnostic server-only batch both stacks processed 16 incoming packets and emitted 32 packets. lwIP took one poll and Mongoose took four. Every one of those polls had packet activity.

The two servers serve different pages. lwIP uses its static HTTP index (1,881 bytes including the HTTP header), and Mongoose serves the upstream device dashboard (566 gzip body bytes). The follow-up enables lwIP's keep-alive option, provisions enough PCBs and buffers for the clients, and uses a 1,460-byte TCP MSS so the whole page can be sent without waiting for a client ACK. Mongoose has larger queues and a larger FreeRTOS heap for the 16 connections. These are guest benchmark settings. The first-request control, sequential case and server-only case all use those same settings within each image.

## Results


Two independent record/profile/optimize campaigns produced byte-identical raw caches and byte-identical O4 caches for each firmware. Each campaign ran 24 matched stock/warm/SCOPT triplets per server. The following table pools the 48 triplets per server. Times are median host vCPU-thread microseconds per finished request. Gains are geometric means of paired throughput ratios. The 95% intervals resample full triplets within campaign and pinned CPU with 10,000 bootstrap draws.

| Server | Window | Stock µs/req | Warm µs/req | SCOPT µs/req | Throughput vs warm (95% CI) | Throughput vs stock |
|---|---|---:|---:|---:|---:|---:|
| lwIP | First | 6255.04 | 702.32 | 713.01 | −3.07% [−6.02, −0.56] | +761.13% |
| lwIP | 64 sequential | 79.88 | 78.32 | 40.68 | +95.22% [+92.62, +98.03] | +102.02% |
| lwIP | 16 server only | 43.52 | 41.82 | 21.28 | +97.32% [+92.83, +101.37] | +105.77% |
| Mongoose | First | 6787.48 | 898.59 | 890.42 | +0.54% [−0.76, +1.85] | +667.70% |
| Mongoose | 64 sequential | 156.62 | 146.62 | 88.99 | +64.27% [+61.75, +66.69] | +75.41% |
| Mongoose | 16 server only | 93.50 | 82.88 | 51.75 | +58.94% [+55.69, +61.95] | +79.44% |

The lwIP first-request regression is measurable in this matched control. Mongoose's first-request interval spans zero. Both servers improve substantially once connections are established, including the sequential measurement that retains client work. This locates the difference at the workload phase level. The measurements do not isolate an individual SCOPT pass or a specific cause of the lwIP first-request penalty.

Results are specific to the tested firmware and cache. In an earlier two-window pilot that omitted the first-request control, the backlogged point estimates were +25.2% for lwIP and +52.7% for Mongoose over warm. Adding the control changed the guest image and the training trace. For lwIP the ordinary warm batch median moved from 455 to 670 µs between the pilot and the first matched campaign, while the O4 median moved from 351 to 342 µs. That sensitivity is large enough that the lwIP percentage should be quoted with its workload definition. [Pilot data](pilot.csv)

Each arm used a fresh VM, a 96 MiB TCG cache and identical instruction counting. Each cached trial started from a private copy of its seed. Within each campaign, each of the six arm orders appeared twice on each of two pinned cores (3 and 13 for lwIP, 5 and 15 for Mongoose). All 288 timed VMs passed with zero retries. A separate diagnostic plugin recorded guest activity on the stock executable. The timing runs used only the suite's semihost marker observer and checked every marker against the QMP vCPU TID. Boot, cache load, guest setup, final comparisons and VM shutdown are outside the timed intervals. First-use translation inside a window counts. Measured warm/O4 empty-window medians were 15.3/15.6 µs on lwIP and 18.0/17.8 µs on Mongoose per **batch**; reported times include this boundary cost. These are emulated guest networking workloads on one host, with no physical NIC or external network latency.

[First campaign samples](vcpu.csv) · [Repeated campaign samples](vcpu-retrained.csv) · [Diagnostic counts](poll-audit.csv) · [First cache identities](artifacts.json) · [Repeated cache identities](artifacts-retrained.json)

## Reproduce

Use the FreeRTOS and Mongoose revisions and toolchain in the [network service build instructions](../README.md). For lwIP, use the source revision from the [suite provenance](../../provenance.json). From the dependency checkout directory, with `suite` pointing to the RTOS suite and `stock` pointing to the upstream ARM QEMU binary, run:

```sh
git clone https://github.com/lwip-tcpip/lwip.git lwip
git -C lwip checkout --detach 0a0452b2c39bdd91e252aef045c115f88f6ca773
for app in lwip mongoose; do
    python3 "$suite/network-services/build.py" "$app-load" --source "$app" --freertos FreeRTOS --out "build/$app-load"
    python3 "$suite/replay.py" "$app-load" --firmware "build/$app-load/service.elf" --qemu "$stock" --out "stock/$app-load"
done
python3 "$suite/network-services/http-load/compare.py"
```

The suite cache workflow records two complete passes per firmware, imports the raw cache and capture sidecars, and profiles the worker entry and helper sites before running offline O4 with IRQ handling. Use a persistent marker observer for training and replay. The `measure.py` entry point accepts the matching QEMU executables, firmware, warm and published caches, observer, CPU and output directory. Run it once on each of two separate cores. It starts a new VM for every arm and follows the same counterbalancing as the report. Pass either samples CSV to `compare.py` for the single-campaign statistics.

For the guest poll diagnostic, compile against the headers from the same plugin-enabled stock QEMU build. Invoke `audit.py` with the original suite image for a first-request audit and the rebuilt load image for the three-window audit. The original lwIP ELF can be decompressed from the suite's images directory. The original Mongoose ELF uses the `mongoose` build target. Example for the lwIP load image:

```sh
load="$suite/network-services/http-load"
cc -O2 -shared -fPIC -I"$qemu_src/include/qemu" $(pkg-config --cflags glib-2.0) "$load/poll-audit.c" -o poll-audit.so
python3 "$load/audit.py" lwip-load --qemu "$stock" --firmware build/lwip-load/service.elf --plugin poll-audit.so --core 10
```
