# Immutable FreeRTOS firmware on FastDyn

Sealed scopt O4 performed zero live guest-code hash checks on all three firmwares with either setting. On the production warm-cache path, the switch removed 549–1,100 checks per process. Each throughput interval on that path includes zero.

| Firmware | Immutable option vs default sealed O4 | Full O4 with immutable option vs plain FastDyn | Immutable option vs checked production warm cache |
|---|---:|---:|---:|
| compute | +0.12% [-0.76%, +1.02%] | +24.19% [+23.00%, +25.38%] | +0.29% [-0.94%, +1.53%] |
| kernbench | +0.48% [-0.61%, +1.59%] | +19.85% [+19.27%, +20.43%] | -0.16% [-0.72%, +0.41%] |
| libbench | +0.23% [-0.63%, +1.10%] | +63.11% [+61.61%, +64.61%] | -0.21% [-1.21%, +0.79%] |

Throughput is completed guest work per host second between the firmware's START and DONE markers. Each paired run used the same final input and produced the same 16 result words as the original firmware on uncached FastDyn. Positive values mean faster. Values in brackets are approximate 95% paired t intervals on log ratios across whole blocks, with the three final inputs equally weighted.

| Firmware | Production checks per run, default → immutable | Sealed O4 checks per run, default → immutable | Sealed O4 region activations per diagnostic run | Native helper inlines emitted | Firmware regions emitted |
|---|---:|---:|---:|---:|---:|
| compute | 1,099–1,100 → 0 | 0 → 0 | 67 | 1 | 70 |
| kernbench | 628 → 0 | 0 → 0 | 39 | 0 | 40 |
| libbench | 549–551 → 0 | 0 → 0 | 9 | 0 | 9 |

## Configuration

Sealed O4 used the FirmBOLT O4 Cortex-M3 guest and a matching scopt O4-r3 cache with four WHOPR partitions. Profiles used the three original training inputs. The compiler collected helper counts with its training replay. Plain FastDyn ran the original O0 guest with SuperCache disabled on the same FastDyn QEMU executable. Each of the six timed blocks ran all three final inputs. For each input the three arms used all six possible orders across blocks. Independent diagnostic replays recorded the counters. The broader trusted-input setting required by sealed O4 already skips live guest-code hashes. The default and immutable arms used fresh copies of the same cache.

The production warm-cache comparison used the original guest, the main-branch QEMU build, and one frozen warm cache per firmware. Four blocks ran all three final inputs, alternating which arm went first. The runtime hashes guest bytes when it restores a previously unused translation block. Executing an already-restored block adds no hash check. Each workload used a fixed CPU for timing.

The first single-input capture of libbench missed the Thumb IT state for a conditional move in qsort at `0x11042` during training. Replaying the training inputs in capture mode added one record. The regenerated cache passed all three final input checks. Reference outputs and final-input timings were excluded from profile training.

| Firmware | FirmBOLT O4 ELF SHA-256 | scopt cache ID |
|---|---|---|
| compute | `5736372a39fa51b581569e832239a6f76304fc15b10a3db6ed5038012b255973` | `sha256:a09124455e25e22cc74ba37d3ab16a45856ee20832acefb646476980a8f1e37b` |
| kernbench | `65e4b18ab1edcb107bfe0bbed02befbec86a877d5a6234d755427362e76a31f5` | `sha256:5c6050dc54f7c25b6ad9b23c505bc6123267e79d29db232344ed6d4d6eaa07c5` |
| libbench | `2fff7b48a51c9e52a590c06d01b2f96c13feafcbcb96c62493f0534ea5d3f4a6` | `sha256:6993cb0968201d31340ea39c4d1077186454624cb370775068977e7eeb3045be` |

The sealed runtime SHA-256 is `7477206939c267c40d41f3ff478000c85d86ca3910219982606826f6e5249040`. The production warm-cache comparison used FastDyn main commit `c3631229`. [Raw timings](2026-12-01-freertos-immutable.csv)
