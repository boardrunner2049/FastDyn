# Stable plugin layout for sealed SuperCache startup

With the new QEMU option `QEMU_SC_STABLE_PLUGIN_LAYOUT=1`, all 30 instrumented ArduCopter starts used the executable mappings recorded at capture. With the option unset, delaying the RCU worker displaced the FastDyn plugin on all 10 stress starts. This fixes a startup reliability issue observed in paired ArduCopter runs. Guest task throughput was outside this test.

## Why the cache refused to start

SuperCache fingerprints the native executable and its executable memory mappings. Those addresses matter because saved native code can refer to them. With address randomization disabled, the RCU worker and the main thread still compete for virtual address space. The POSIX thread wrapper frees its startup arguments, which can create a glibc thread arena. If the main thread loads the plugin first, the kernel can place the plugin at a different address. The firmwares, plugin bytes and QEMU arguments in the two arms were identical. Changing only the plugin's executable mapping in an independent reconstruction reproduced the observed signature difference.

For this qualification the Linux executable map for the release plugin began at `0x7fffeb00a000` on normal starts. Under forced loader-first scheduling the default reached `0x7ffff1e0a000`. These two addresses are specific to this build and host.

## Enabling the option

Set `QEMU_SC_STABLE_PLUGIN_LAYOUT=1` in the Linux system QEMU environment for both capture and restore. The default is off. Capture a new cache with the selected executable. SuperCache also fingerprints executable identity, code-generation options and library mappings, which must match at replay.

After daemonization, a process with configured plugins waits once for its RCU worker to enter its routine. The worker signals after its wrapper finishes the allocator calls and before RCU registration or acquisition of the Big QEMU Lock. Each supported fork child initializes its own unsignaled event before it starts its replacement worker. The constructor and fork handlers spawn the worker and return. The change adds no code to translated guest instructions.

## Qualification

Both arms used the same QEMU ELF and full ArduCopter plugin command. Each launch used the same address-randomization setting, firmware, module paths and plugin arguments. GDB sampled the map bytes used by QEMU before guest execution. An independent reconstruction reproduced all 60 native signatures. For the stress case the debugger delayed the worker while the main thread advanced, releasing the worker at the new handshake when enabled. Ordinary starts used no scheduling intervention. Counts below describe these tests, not the expected production failure rate.

| Launch condition | Option unset, capture signature matched | Option enabled, capture signature matched |
|---|---:|---:|
| Ordinary scheduling | 20/20 | 20/20 |
| Delayed RCU worker | 0/10 | 10/10 |

- Eight actual ArduCopter launches with Linux `-daemonize` completed both forks, loaded the release plugin at the capture address, answered QMP `query-status` at prelaunch, and exited by QMP request.
- A Cortex-M floating-point fixture with the same release plugin captured 1,052 translation blocks. Ten separate immutable sealed processes validated all 1,052 records, selected `icount` sealed execution and printed `LOOP-DONE`. Changing the direct-BL code-generation setting on a disposable copy produced a runtime-signature refusal and exit status 1.
- Release reconstruction reproduced the original QEMU SHA-256 `9248ecf36fc0c99aa00f950a9afedaf40160bd83e0007a460d3c9c4e2a6672a8` before applying this change. The candidate SHA-256 was `d0d7e623466279df53170257c2c1442ef649346a30ca2252906bb8f60daba41a`, and the release plugin SHA-256 was `d5a32613e99f286228cb344ff84828a758d401d5d925d6004c3203736643f008`. [QEMU startup change](https://github.com/boardrunner2049/qemu/commit/65817e7d663a73739611af564c9281a936eefeb7)
