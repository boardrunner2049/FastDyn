# Precompute the exact-PC lookup mask

Precomputing the exact-PC mask increased the throughput of a sealed Cortex-M4 call/return loop by **6.17% to 11.58%** across four guest layouts in an independently repeated study. The guest executed four million checked iterations per launch. The ArduCopter task-active effect has yet to be measured.

## Runtime change

QEMU’s generated-code lookup obtains the current TB compilation flags at each dynamic transfer. It then calls `tcg_supercache_normalize_cflags`, which reads `supercache.exact_pc` and clears `CF_PCREL` when set. The option `CONFIG_TCG_LOOKUP_CFLAGS_MASK` initializes an unsigned mask to all ones. SuperCache configuration sets it to `~CF_PCREL` when the existing exact-PC rule selects either sealed mode or explicit producer ranges. This happens during TCG accelerator setup before vCPU execution. A no-cache launch returns from configuration with its original all-ones mask. The source assigns `exact_pc` at this one configuration site. Cache invalidation and CPU reset preserve that policy. [QEMU source patch](../../scopt/patches/qemu-lookup-cflags-mask.patch).

The generated-code generic and proven-state lookup helpers still call `curr_cflags(cpu)` for each transfer. The new source then performs one `and eax,[rip+mask]`. The dispatcher, atomic single-step path, icount deadline handling, and breakpoint processing use their existing logic. On the reference x86-64 executable, the original normalizer had a conditional jump, an optional immediate AND and a return. Both lookup-helper entry addresses and sizes stayed fixed. All 11,311 public text symbols shared with the separately rebuilt control retained their addresses.

## Paired throughput

Each block included both native source builds, a diagnostic control that initialized the mask while keeping the original two lookup calls, and a copy of that executable with only their two seven-byte call sequences replaced. Every other byte of the latter pair was identical. The runs matched guest addresses, native helper entry addresses, code-cache budgets and physical CPU. Each sealed QEMU populated and verified its own fingerprinted cache before timing. The host measured Linux vCPU scheduled running time between semihosting markers. All guests verified their iteration and result checksums. [Guest and measurement driver](../experiments/firmware_index/compare.py).

| Guest branch pattern | Replay | First 16 blocks, source | Independent 16 blocks, source | Independent 16 blocks, same-layout |
|---|---|---:|---:|---:|
| Two register targets | No SuperCache | +11.00% [+9.72%, +12.29%] | +11.99% [+9.67%, +14.35%] | +12.56% [+11.06%, +14.07%] |
| Two register targets | Sealed icount | +10.49% [+9.32%, +11.67%] | +11.58% [+10.10%, +13.08%] | +10.77% [+9.61%, +11.94%] |
| 16 table targets, 32 B stride | No SuperCache | +10.17% [+9.13%, +11.23%] | +10.24% [+9.15%, +11.34%] | +9.42% [+8.54%, +10.31%] |
| 16 table targets, 32 B stride | Sealed icount | +6.86% [+6.16%, +7.57%] | +6.49% [+5.86%, +7.12%] | +6.40% [+5.72%, +7.08%] |
| 128 table targets, 64 B stride | No SuperCache | +5.13% [+2.94%, +7.38%] | +6.13% [+3.47%, +8.86%] | +5.61% [+4.81%, +6.41%] |
| 128 table targets, 64 B stride | Sealed icount | +5.80% [+4.42%, +7.21%] | +6.17% [+5.06%, +7.30%] | +5.44% [+4.45%, +6.44%] |
| 128 table targets, 1,024 B stride | No SuperCache | +6.80% [+6.20%, +7.40%] | +5.83% [+3.98%, +7.72%] | +6.01% [+5.25%, +6.77%] |
| 128 table targets, 1,024 B stride | Sealed icount | +6.47% [+5.50%, +7.45%] | +6.25% [+5.72%, +6.78%] | +5.14% [+4.47%, +5.82%] |

Intervals are two-sided paired 95% t intervals on log throughput ratios. The first series coincided with a large cache capture. The repeat used an independent randomized order, a quiet-start gate and a predeclared host memory-pressure check for each full 32-launch block. Three complete attempts exceeded 1% PSI and were retained separately. The maximum in the 16 accepted blocks was 0.218%. The cold-initialization control comparison had intervals spanning zero in all eight workloads. Those point estimates ranged from −0.43% to +0.74%. The agreement of the source and same-layout pairs attributes the improvement to changing the two normalization call sequences on these loops.

## Correctness checks

With firmware indexing both enabled and disabled, the short guest produced identical ordered guest traces across source and diagnostic variants in ordinary replay, explicit-range capture/replay and sealed-icount replay. All guest-keyed profile records matched in both profile-capable modes, including the 24 TBs, 28 edge rows and all lookup-hit counts. Ordinary replay preserved compilation flags `0xff022000`. Both exact-PC modes used `0xff002000`, clearing only `CF_PCREL` (`0x00020000`). Legacy sealed replay with icount disabled also reached the expected loop result.

On the Cortex-M4 MPU and dynamic-branch regression guests the candidate reproduced the expected access fault and invalid Thumb target handling. Guest GDB reached `0x0800405c`, stepped to `0x0800405e` and reached the second breakpoint at `0x08004068`. The four source/diagnostic ELFs passed those breakpoints on cold and warm runs with ordinary, explicit-range and sealed-icount caches.

In two earlier ArduCopter flights, 116 of 16,753 task-active asynchronous native samples fell inside the standalone normalizer. The samples count interrupted PCs. They do not time the call and return path or distinguish generated-code lookup from dispatcher normalization. On the subsequently qualified broad-memory O4, a separate mission recorded 74,582,109 successful lookups, or 9,049 per scheduler tick. These counts establish that the warm lookup path still runs frequently.

## Reproduction

Apply the firmware-index fill check and lookup-by-reference patches, then apply the mask patch. Build the control with the two preceding options. For the candidate also define `CONFIG_TCG_LOOKUP_CFLAGS_MASK=1` when compiling `accel/tcg/cpu-exec.c` and `tcg/supercache.c`. The preprocessed source with the mask option disabled retains the original hot calls. [Firmware-index patch](../../scopt/patches/qemu-firmware-index-check-on-fill.patch) · [Lookup-by-reference patch](../../scopt/patches/qemu-lookup-state-reference.patch).

```sh
python3 tools/trebuchet/experiments/firmware_index/compare.py \
    /path/to/control/qemu-system-arm /path/to/candidate/qemu-system-arm \
    --cpu 3 --layout table-128x64 --iterations 4000000 --cache-mode sealed-icount
```

The driver also accepts `--cache-mode none`, `ordinary` and `exact-pc`. It prepares separate caches for each executable and firmware-index setting. Preparation and restore validation run before the measured loop launches.

| Measured artifact | SHA-256 |
|---|---|
| Rebuilt reference with the earlier two options | `992cebda798a2481db3ffebd6eabfdb16155a53c0976253ffa8b0150e394ec4d` |
| Source candidate with lookup mask | `75d13720591fc6304456ee0e72c60ecc243c91b358cc01fb1ace77f80f04b582` |
| Same-layout control with cold mask initialization | `85501ec315494fbe93e7fa27ac4af84784529f81dc926fc0c2cf76c28db05012` |
| Same-layout candidate with the two native replacements | `a03a09f260e3eb13275d5af778aa498881b62159e58e38891573958e80709f44` |
