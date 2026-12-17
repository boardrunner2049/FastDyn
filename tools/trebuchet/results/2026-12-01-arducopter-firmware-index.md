# Automatic Cortex-M firmware dispatch

Full Trebuchet with the automatic TB index measured +22.25% against the previous plain FastDyn on ArduCopter. With the index enabled in both builds, the full FirmBOLT O4 and scopt O4/WHOPR pipeline measured -0.26% against plain FastDyn. Enabling the index in the same plain FastDyn executable increased throughput by +25.24%. Percentages measure completed scheduler callbacks per active host second on the five-waypoint Courbet mission. [All 83 callbacks](2026-12-01-arducopter-firmware-index.csv)

## Paired production comparison

Both plain arms ran the original O0 guest with SuperCache disabled. Both pipeline arms ran the same FirmBOLT O4 guest, including its ChibiOS stage. The previous build used its qualified scopt O4-irq cache. The updated build used a freshly trained cache qualified on its QEMU executable. Both optimized caches used four WHOPR partitions with safe restore and preserved interrupts and icount. The new compiler receipt records 17 native helper-call inlines and 17 emitted firmware regions. Brackets give paired 95% bootstrap intervals.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| Updated plain FastDyn vs previous plain | +22.41% [+21.13%, +23.47%] | +23.11% [+22.66%, +23.49%] | +22.57% [+21.91%, +23.59%] |
| Updated full O4 vs previous full O4 | +25.95% [+24.59%, +27.53%] | +27.61% [+26.69%, +28.76%] | +27.65% [+26.10%, +29.22%] |
| Updated full O4 vs previous plain FastDyn | +21.03% [+20.37%, +22.08%] | +22.04% [+21.08%, +23.23%] | +22.25% [+21.08%, +23.66%] |
| Updated full O4 vs updated plain FastDyn | -1.13% [-2.56%, +0.84%] | -0.86% [-1.63%, +0.21%] | -0.26% [-1.25%, +1.30%] |
| Previous full O4 vs previous plain FastDyn | -3.91% [-4.48%, -3.08%] | -4.37% [-4.96%, -3.77%] | -4.23% [-5.13%, -3.07%] |

The previous full pipeline was 4.23% slower than previous plain FastDyn. Indexing brought the two updated builds within 0.26% of each other. The paired interval crosses zero, so this experiment cannot resolve an additional throughput gain from FirmBOLT and scopt together on the indexed runtime.

### Mission vCPU time on the same four blocks

The archived vCPU thread counters also give the running time from mission start to landing, including guest idle execution inside this interval. The geometric means were 17.103 s for previous plain FastDyn and 15.208 s for updated full O4, a paired 1.125× speedup. Updated plain FastDyn averaged 15.238 s. The +22.25% result above measures completed callbacks per active host second with a fixed callback mix. Comparing two compilers requires matching the runtime, guest, cache baseline and metric. [Per-flight vCPU counters and artifact identities](2026-12-01-arducopter-firmware-index-mission-vcpu.csv)

## Isolating the dispatch change

These runs used the new QEMU binary throughout. The off arms set `QEMU_TB_FIRMWARE_INDEX=off`. All four arms used uncached FastDyn to isolate the lookup effect from SuperCache training and restore.

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| Plain FastDyn, index on vs off | +25.04% [+24.48%, +25.61%] | +26.30% [+25.31%, +26.91%] | +25.24% [+24.60%, +25.80%] |
| FirmBOLT O4, index on vs off | +25.47% [+24.56%, +26.18%] | +26.31% [+25.36%, +27.32%] | +25.81% [+25.11%, +26.52%] |
| FirmBOLT vs plain, index on | -3.07% [-4.22%, -2.41%] | -4.41% [-5.31%, -3.25%] | -2.65% [-3.55%, -1.73%] |
| FirmBOLT vs plain, index off | -3.40% [-3.72%, -3.09%] | -4.42% [-5.02%, -3.64%] | -3.09% [-3.23%, -2.96%] |

Four additional AB/BA pairs compared the updated executable with indexing disabled against the previous executable on the plain ArduCopter guest. The fixed-mix change was -2.72% [-4.41%, -1.32%]. Those pairs ran during O4 cache compilation. The production comparison measured the new default after compilation finished.

Four separate counting flights sampled 6,500 complete scheduler sweeps per configuration. Each lookup belonged to the active application callback with interrupts excluded. Values are events per completed callback. A slow lookup can find an existing TB or request a new translation.

| Callback | Guest | Slow, off | Slow, auto | Different-PC collisions, off | Different-PC collisions, auto |
|---|---|---:|---:|---:|---:|
| AHRS | Plain | 1,149.37 | 1.12 | 1,148.69 | 0.00 |
| AHRS | FirmBOLT O4 | 1,262.51 | 1.15 | 1,261.86 | 0.00 |
| Flight mode | Plain | 812.00 | 1.53 | 811.18 | 0.00 |
| Flight mode | FirmBOLT O4 | 893.60 | 1.53 | 892.86 | 0.00 |

## Re-entry into the scopt cache

Two further flights used the same new O4 artifact with the index off and on. From AUTO start to landing, the safe restore path made 441,574 guest-code hash checks with the index off and 8,875 with it on. Region selections through the restore lookup fell from 432,162 to 38. The counters record visits to the restore lookup. Subsequent dispatches can execute the cached TB directly, so total optimized executions cannot be inferred from these counts.

## Small-firmware regression and fix

On FreeRTOS compute the first index implementation changed throughput by -9.63% [-10.43%, -8.84%] versus the previous QEMU. Disassembly showed that GCC had moved the common TB lookup out of line. Hits on indexed addresses also called a leaf lookup. Keeping the hit path inline while retaining the leaf representation improved throughput by +17.11% [+15.58%, +18.60%] versus that first implementation. The shipped version uses a single flat slot load. Only fills and invalidations need the markers that track which parts of the array have been populated.

The shipped build measured +7.44% [+5.67%, +9.17%] versus the previous QEMU on this small image. The same build with the index disabled measured -0.40% [-1.41%, +0.59%] versus the previous QEMU. All 108 runs produced the expected output. Eighteen paired blocks balanced six configurations across three inputs. Timing covered the guest's START and DONE markers. The FreeRTOS comparison is independent of the ArduCopter callback measurements.

## Selection and correctness

The Cortex-M kernel loader reads virtual address spans from file-backed executable ELF program headers. Raw kernels use their address and loaded size. Each halfword in a span up to 16 MiB has a direct slot. The dispatcher indexes that slot with `(guest_pc - base) >> 1`, so distinct Thumb addresses in the span no longer displace one another. Addresses outside the span still use the 4,096-slot hashed jump cache. The 16 MiB limit bounds the slot array at 64 MiB per configured vCPU on a 64-bit host, plus one byte per 512 guest bytes for invalidation. Larger spans keep the hashed jump cache. The original ArduCopter ELF is 62,004,108 bytes on disk. Its 2,782,269-byte executable span reserves 10.62 MiB of host address space. The FirmBOLT ELF covers 5,170,032 bytes across its executable segments and reserves 19.73 MiB including the invalidation markers. Allocation is per vCPU configured by the loader. The host can back the array with physical pages on demand.

The dispatcher checks CPU flags, code-segment state and translation flags for every hit. An empty slot or alternate key takes the ordinary TB lookup path. TB invalidation, TLB remaps and CPU reset retire cached entries. The scopt artifact keeps its usual guest-byte and mapping checks on restore.

A clean ARM system build passed the self-modifying Thumb regression. It changed the second page of a previously executed block and re-entered through the same guest PC. ELF and raw forms passed with the index both enabled and disabled on the benchmark executable. A debugger check confirmed that the index covered the same 4,100 guest bytes in both forms and zero span on an oversized sparse ELF and on a file without executable segments. Two FreeRTOS inputs produced their expected outputs in both modes. An additional ARM Linux-user build stopped in the pre-existing system-only `tb_supercache_protect_code` code. The parent source reproduced the same compile error.

## Measurement

Each timing experiment ran four balanced blocks with the same application, plant, 1 ms interrupt, icount shift 4 and release peripheral plugin. Each flight reached waypoint five and landed. The observer ran on a separate physical core. The active-time sampling steps alternated between 3.5 and 7 µs. For the fixed task mix, each arm was charged the time it needed to execute the same callback counts observed in that block’s plain reference. The full comparison matched 83 of 83 callbacks, covering 100% of measured active callback time. The control comparison matched 82 of 83, covering at least 99.99976%. Intervals resample whole blocks 10,000 times. Four independent blocks limit the precision of small differences. The CSV gives pooled rates and paired percent changes. A blank interval indicates a callback for which at least one arm lacked a call or active-time sample in at least one block.

The 40 timing flights retained 99.78% to 100.00% of scheduler ticks. Maximum vCPU run-queue wait was 0.08% of wall time. Instrumented lookup counts came from separate flights. [Per-task method](../firmware/arducopter/README.md#per-task-service-throughput)

The new QEMU build was `d87ee5b87ce1ad1de59f80c34ad53d1955d98abcca65a68bd402d5d814453b93`, its qualified scopt artifact was `sha256:e7b386c83e0d979079484d965609e848522ed1c260bf507a61a5b5f38e9a4448`, and the FirmBOLT guest was `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`. The earlier runtime and artifact were `7e40ae4dbadd67c7d8d83971feb5b8f45631fe72f44036a3af440d93dde25249` and `sha256:49dcb60ebaedd8ae3df1bd537b81cf6c3fe54a3b5518bb5022eb6cdb7f860ccf`. [QEMU change](https://github.com/boardrunner2049/qemu/commit/1c16345d8d548f12e211064f9cd8155ff61b09d8) · [FastDyn integration](https://github.com/boardrunner2049/FastDyn/commit/257f62d942ced29461d82267f15e3332e1dcc68d)
