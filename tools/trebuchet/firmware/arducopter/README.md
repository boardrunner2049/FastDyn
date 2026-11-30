# ArduCopter for the Courbet benchmark

Run the builder in a disposable directory with Git, the Arm GNU 13.2 toolchain
(including the Cortex-M4 hard-float C++ multilib), ArduPilot's Waf dependencies,
and pyelftools available.

```sh
python3 tools/trebuchet/firmware/arducopter/build.py /tmp/courbet-build
```

The script checks out ArduCopter 4.6.2 and its pinned ChibiOS, sets the application
optimization level to `-O0`, retains static relocations, and verifies the vector
table and RAM origin in the linked ELF. The linker reserves 256 bytes after
`.ARM.exidx` for the index entries that FirmBOLT adds when it moves code. The
builder reconstructs static PREL31 relocations from the final, sorted unwind
entries and checks every loadable segment against the linker output. It writes `arducopter-courbet-o0.elf` in
the work directory. The simulated flash for the input extends from
`0x08004000` to `0x08400000`. This ELF exceeds the physical CubeBlack's flash
capacity. The ROM range from `0x08400000` to `0x08800000` is available to the
guest optimizer. Both ranges are inside Courbet's simulated flash mapping.

The output contains debug information for binding simulator peripherals. Cache
captures and profiles must match the exact ELF, QEMU, plugin, and simulator
configuration used in that run.
