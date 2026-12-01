# ArduCopter with immutable firmware

Disabling live guest-instruction hash checks changed throughput by **+0.43% [-0.11%, +1.00%]** on the indexed FastDyn runtime. Both O4 arms used the same QEMU executable, FirmBOLT O4 guest and scopt O4-irq cache with four WHOPR partitions. The interval spans zero, so this experiment cannot resolve an incremental throughput gain from removing the checks. The earlier 27.65% improvement compared full Trebuchet before and after the firmware dispatch index. [Earlier index measurements](2026-12-01-arducopter-firmware-index.md)

| Comparison | AHRS | Flight mode | Fixed task mix |
|---|---:|---:|---:|
| O4, guest-code hashing off vs on | +0.24% [-0.02%, +0.48%] | +0.28% [-0.12%, +0.68%] | +0.43% [-0.11%, +1.00%] |
| O4, guest-code hashing off vs plain FastDyn | -1.38% [-1.65%, -1.11%] | -1.84% [-2.52%, -1.17%] | -0.75% [-1.32%, -0.02%] |
| O4, guest-code hashing on vs plain FastDyn | -1.61% [-2.04%, -1.16%] | -2.12% [-2.99%, -1.36%] | -1.17% [-2.08%, -0.21%] |

## Verification

The rebuilt cache passed its qualification flight with zero guest-code checks. In six checked timed flights QEMU issued 41,552 to 42,028 guest-code checks per process. All six immutable timed flights recorded zero. Two additional diagnostic flights loaded the same artifact and activated firmware regions. The checked flight recorded 41,731 live guest-code checks and 52,534 public record checksum checks. The immutable flight recorded zero live guest-code checks and 52,534 public record checksum checks. Between AUTO start and landing, the checked flight performed 7,030 guest-code checks and the immutable flight performed zero. Both used IRQ-preserving restore with the broader trusted-input switch disabled.

An independent FreeRTOS test recorded 1,108 live guest-code checks in checked mode and zero in immutable mode. Both restored 1,108 public TBs and checked 1,118 record checksums. Changing the expected guest hashes in a private test cache caused checked mode to restore zero TBs. Immutable mode restored 1,108. Corrupting the record checksums caused immutable mode to restore zero TBs. All five runs produced the expected guest output. A separate end-to-end `scopt rundir launch --immutable-firmware` restored 3,154 blocks with zero guest-code checks and produced the expected FreeRTOS result. The same option reported an unsupported policy on the older QEMU build.

The ARM system QEMU target built successfully. The focused scopt tests passed 72 cases and skipped 12. One additional static-validation test failed on both the changed and unmodified source because its fixture lacked `validation.json`. Three ArduCopter reporting tests passed.

## Measurement

All 18 timed flights reached waypoint five and landed. Six paired blocks used every ordering of plain FastDyn, checked O4 and immutable O4 once. Plain FastDyn ran the original O0 guest with SuperCache disabled. All arms used automatic direct indexing. Each O4 run began with a fresh copy of the same optimized cache. The compiler emitted 17 native helper inlines and 17 firmware regions. Task time excludes idle and interrupts. Each block used the plain arm’s callback counts to weight all three arms. The table gives paired geometric means and 95% bootstrap intervals from 10,000 resamples of whole blocks. 82 of 83 callbacks had samples in every arm and block, covering at least 99.99970% of active callback time. Sampling intervals alternated between 3.5 and 7 µs. Flights retained at least 99.77% of scheduler ticks. Maximum vCPU run-queue wait was 0.08% of wall time. [Per-task measurements](2026-12-01-arducopter-immutable-firmware.csv)

The QEMU SHA-256 was `7477206939c267c40d41f3ff478000c85d86ca3910219982606826f6e5249040`, the FirmBOLT guest was `650b343feb396c14311d2b96a6a91c8fc07d48b5883902c536a95fc60375a079`, and the scopt cache was `sha256:0dd7650c1415739ff6278b25a872bd275b25f5c66b53c88c087cfbd7eeb97ca7`. [ArduCopter launch settings](../firmware/arducopter/README.md#firmware-dispatch) · [scopt option](../../scopt/docs/workflow.md#restoring-immutable-firmware)
