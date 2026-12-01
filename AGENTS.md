# Working on FastSan

Use the `FastSan` branch for this work. Check `git status --short --branch`
before editing so you can identify existing changes in the checkout.
Follow the repository's [coding conventions](docs/CodingConventions.md).

## Making changes

- Trace the behavior from its public entry point and check the tests for
  that component before editing.
- Keep plugin-specific configuration and runtime behavior together under
  `virtuals/<feature>/`. Use the existing host and runtime interfaces
  described in [WritingVirtuals.md](docs/WritingVirtuals.md) for plugin work.
- Keep generated binaries, run logs, and the local virtual environment out
  of commits. Include configuration examples and documentation when changing
  user-visible behavior.

## Checking changes

Run commands from the checkout root. Activate the existing environment with
`source fastdyn-env/bin/activate`. After editing native plugin code, rebuild
with `ninja -C build` before testing so QEMU loads the updated library.

During development, run the tests for the component you changed. Before
opening a pull request, run the unit suite and the bundled FreeRTOS example:

```bash
python -m pytest -q tests/unit
fastdyn -q run -c configs/minimal.toml
```

The example should exit successfully and print both `Reg 0:0x00000003`
and a `[BENCH][minimal]` timing line. The elapsed time varies by machine.
