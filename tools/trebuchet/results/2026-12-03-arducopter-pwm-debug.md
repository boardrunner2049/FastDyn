# Cache ArduPilot and FMU PWM debug settings at startup

Caching the PWM debug setting improved throughput through the registered `write_channel` callback by **93.46% [92.86%, 94.08%]** on a replay of 14 recorded ArduCopter output channels. Restricting the same recording to the four active motors gave **28.74% [28.26%, 29.18%]**. These measurements cover the callback and its physics-backend write. Whole-mission throughput with this option remains unmeasured.

## What the active mission samples showed

Across three broad-O4 five-waypoint flights, 45 of 21,974 runnable-vCPU samples during named non-IRQ tasks (0.205%) landed in libc's environment lookup on the `write_channel` call stack. The flights contributed 18, 13 and 14 samples. The callback saves the channel and pulse arguments read from guest registers R1 and R2 at native frame offsets −11 and −10. All 45 recovered pulses were zero, on channels 4–15. The callback treats a zero previous pulse as a reason to check the logging setting again. An inactive output that repeatedly writes zero therefore searches the process environment on every write. The FMU passes only channels 0–3 into its motor logic.

The launcher copies the process environment before starting QEMU. The ArduPilot callback and the FMU both read `FASTDYN_DEBUG_PWM`, with distinct definitions of “enabled.” The callback disables an absent or empty value and `0`. The FMU also disables the case-sensitive values `false`, `off` and `no`. The opt-in Meson option `-Dcache_pwm_debug=true` reads each policy during its own initialization. It preserves the registered callback symbol, the logging threshold and last-value update, synchronous flushing, channel truncation, clamping, dirty-state update and write-failure reporting. The default retains changes made to the environment during execution. [Physics configuration](../../../virtuals/physics/README.md)

## Native callback replay

The plugin mapped by the original mission was rebuilt from the retained release-plugin objects and the deployed core object. Its SHA-256 reproduced `d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008`. Recompiling the affected source files with caching disabled reproduced every byte of the deployed plugin's executable text. Each candidate used the same link inputs with only the indicated module objects recompiled. Separate normal Meson builds verified both possible public settings with the current in-tree QEMU headers.

The replay used the actual registered callback, plugin register-reading and GLib byte-array operations, physics dispatch and FMU backend. A small host fixture supplies guest register descriptors and their ARM little-endian bytes to the plugin API. It reads the callback by its registered name. It does not advance FMI simulation time or execute a QEMU guest. The ordered guest log contained 415 RCOU frames from a qualified broad-O4 flight, with ten unused outputs sampled at zero and four active motors. The 14-channel replay submits each logged channel in order. These RCOU samples describe logged values and do not record the exact callback frequency or every physical pulse. Environment strings used synthetic values and matched the number, order, common name prefixes and value lengths of 62 environment entries from a running FastDyn QEMU process.

| Input | Cache callback only vs deployed | Cache callback and FMU vs deployed | FMU incremental over callback |
|---|---:|---:|---:|
| Recorded 14 channels | +85.36% [+84.68%, +85.99%] | +93.46% [+92.86%, +94.08%] | +4.37% [+3.95%, +4.85%] |
| Four recorded motors | +11.67% [+11.33%, +12.01%] | +28.74% [+28.26%, +29.18%] | +15.28% [+14.83%, +15.74%] |
| Four steady nonzero outputs | +0.12% [−0.42%, +0.70%] | −0.62% [−1.33%, −0.003%] | −0.74% [−1.38%, −0.17%] |
| Four alternating nonzero outputs | +48.14% [+47.45%, +48.80%] | 3.60× [3.58×, 3.62×] | 2.43× [2.41×, 2.45×] |

Each of 12 counterbalanced blocks per input ran all three arms and measured 2,097,152 callbacks per arm, using calls per thread CPU second as the endpoint. Intervals use 10,000 paired bootstrap resamples. The component worker ran on logical CPU 17 and the controller on CPU 3. All 48 scheduled blocks qualified in 51 attempts, retaining the original order and the sibling-occupancy and memory-pressure limits. The synthetic alternating case forces both modules to test logging for every write and establishes a high-lookup control. [Qualified blocks and all rejected attempts](2026-12-03-arducopter-pwm-debug-blocks.csv)

## Why steady outputs showed a small negative estimate

A diagnostic of 100,000 calls counted eight environment lookups for steady outputs on the deployed plugin, all on the first write to each of four channels, across both modules. After that, the original threshold branches skip the modified code in both arms. For the 14-channel replay the same diagnostic counted 77,504 original hot-path lookups, 3,038 with only callback caching and zero with both caches. The four-motor subset counted 21,384, 10,692 and zero. Both cached modules read the setting once each at startup.

A second series kept the original ELF addresses, instructions, and data placement throughout the recurring steady path. The diagnostic fixed the two cold tests to the disabled outcome at their original addresses. In 12 steady blocks this control scored **+0.31% [−0.55%, +1.24%]**. In those same blocks the actual source candidate scored **−0.33% [−1.04%, +0.36%]**. In 11 qualified 14-channel blocks the fixed-address control gained **93.87% [92.84%, 95.10%]** and the source candidate gained **93.29% [92.00%, 94.59%]**. One 14-channel block reached the original three-attempt quality cap. The small negative steady estimate did not reproduce. The lookup counts and fixed-address comparison explain why eliminating repeated searches speeds up changing or zero outputs and offers essentially no work to remove for steady nonzero outputs.

## Behavior checks

The registered callback ran against FMU, stub and failed backend conditions, including channel and value truncation, out-of-range channels, repeated zeros, threshold deltas of 24 and 25, clamped pulses, different startup spellings and changes to the environment after registration. An independent witness checked the two register reads in order on every call, every diagnostic line, each FMU write and dirty transition, and all log-setting lookups. It passed 360 fresh-process cases. The public integration check also ran against separate default and opt-in Meson builds, 81 cases each. [Runnable regression check](../../../tests/integration/pwm_debug/check.py)
