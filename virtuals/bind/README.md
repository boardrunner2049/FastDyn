# BIND collection plugin

BIND recovers the formulas that firmware functions compute. This plugin collects the data
for it, in two modes:

- **Function mode** runs one function of the firmware again and again with sampled
  inputs, from its entry to its return. It finds out at run time which memory the function
  reads, groups the runs by the path they execute, and writes the inputs and outputs of
  every path.
- **Stage mode** replays one of those paths and samples one stretch of it, a stage: the
  stage's inputs get new values when the stage starts, and its outputs are read when it
  ends. Inputs and outputs in memory are found in the first run.

## Requirements

- A QEMU that has `qemu_plugin_vcpu_exit_tb_now()`. The plugin abandons a running call
  from inside a callback with it. Without the call the plugin refuses to start.
- Capstone's development files (`libcapstone-dev`) when FastDyn is built. Without them
  the plugin is left out of `libfastdyn.so`.
- An ARM Cortex-M firmware, given as an ELF file.

## Configuration

```toml
[CPU.cpu0.plugins.bind]
enabled = true
workspace = "/path/to/workspace"   # the collection's input files, see below
startup_end = "0x80001ec"          # run the firmware's startup code up to here
```

The firmware starts at its reset handler, so that its startup code initialises memory.
When it reaches `startup_end`, the plugin enters the function instead. No debugger is
involved.

| Setting | Default | Meaning |
|---|---|---|
| `workspace` | required | Folder with the input files. An absolute path, or one relative to the directory `fastdyn` is started in. |
| `mode` | `"function"` | `"function"` or `"stage"`. |
| `stage_number` | none | Stage mode only, and required there: the stage's number on its path. It names the inputs and outputs found in memory (`x_s<number>_<k>`, `y_s<number>_<k>`). |
| `startup_end` | none | Address at which startup is over. Without it the function is entered at the last `startup_skip` pair, or at reset. |
| `startup_skip` | `[]` | Pairs `[address, target]`: at `address`, startup continues at `target`. For startup code that cannot run in the emulated machine. |
| `startup_stack_pointer` | `0x20000600` | Stack pointer of the startup code. |
| `int_range`, `demote_range`, `float_range` | `[0, 3]`, `[1, 3]`, `[-5.0, 5.0]` | Value ranges of inputs found at run time: integers, pointer candidates that turn out to be integers, floats. |
| `special_values` | `true` | Now and then sample a special float value (0, ±epsilon, ±1, NaN). |
| `special_pass` | none | A value such as `"nan"`: each run sets one float input to it, the next input every run. |
| `memory_outputs` | `false` | Float fields of object arguments are outputs too, read at return. |
| `seed` | none | Seed of the random inputs. With a seed and an `iteration_budget`, a run can be repeated exactly. |
| `iteration_budget` | `0` | End the collection after this many runs instead of after 2.5 s. |
| `time_limit_seconds` | `5` | Stop QEMU when there is no result by then; 0 for no limit. |

`int_range`, `demote_range`, `special_values`, `special_pass`, `memory_outputs` and
`iteration_budget` concern function mode only. Stage mode ignores them.

## Unmapped memory

A pointer candidate is sampled with an address as its value. When it is really an index
or a count, the function can reach an address where the machine has nothing. The plugin
expects that access to fault: the call then does not return, the plugin turns the
candidates into small integers and runs the function again.

The generic Cortex-M machine answers such an access instead (a read gives 0), through a
catch-all device under the whole address space. Narrow that device to the peripheral
region, so that the access faults:

```toml
[Machine.globals]
cortexm-soc.io_baseaddr = "0x40000000"
cortexm-soc.io_size = "0x1FFFFFFF"
```

Without these lines a collection still runs, but such a call goes on with the 0 it read.

## Input files

Written by BIND's analysis: one folder for a function, and one for every stage of every
path of it.

Both modes:

| File | Content |
|---|---|
| `function_start.txt` | The function's entry address. |
| `function_ends.txt` | The function's last address. Nothing after it is instrumented. |
| `rand_setting.json` | The inputs: register or address, type, pointer or not, size, value range. |
| `out_setting.json` | The outputs. |

Function mode:

| File | Content |
|---|---|
| `virtuals.txt` | `<address> randargs` for the entry and `<address> logrets` for every return. |
| `modifier.txt` | `<return address> r15 <entry>` for every return: run the function again. |
| `bb.txt` | Block starts of the function. |
| `edge.txt` | Optional: control-flow edges, `<source>, <target>`. |
| `callee_bb.txt` | Optional: block starts of callees that count in a path. |

Stage mode:

| File | Content |
|---|---|
| `virtuals.txt` | `<entry> setargs`, `<start> randargs_sub_semantics <visit>`, and `<end> logrets_sub_semantics <visit>` for every end of the stage. A visit of k means the k-th time the address is reached in one call, so a stage can be one iteration of a loop; 0 means every time. |
| `modifier.txt` | Empty: the plugin itself runs the function again when the stage ends. |
| `fstart_rand_setting.json` | The inputs that take the path, each with its value. |
| `sub_semantic_start.txt`, `sub_semantic_end.txt` | The stage's address range. Memory accesses outside it are not looked at. |
| `active_var_defs.json` | Optional: the definitions that reach the stage. For the first stage of a path these are the path's inputs, for a later stage what the stage before it wrote. |

## Results

In `<work dir>/run-artifacts/bind/collected_data/`.

Function mode:

| File | Content |
|---|---|
| `path_id_<k>_len_<n>/in_outs.txt` | One line per input and per output of the path, with the value of every sample. |
| `path_id_<k>_len_<n>/bb_seqs.txt` | The path: the function's blocks in the order they ran. With callee blocks, `bb_seqs_full.txt` holds those too. |
| `path_id_<k>_len_<n>/concrete_inputs.json` | One sample of inputs that takes the path. |
| `calling_interface_input.json`, `calling_interface_output.json` | The inputs and outputs found. |
| `calling_interface_memory_output.json` | With `memory_outputs`: the memory outputs. |
| `coverage.json` | Blocks and edges executed, and the edges that never ran. |

Stage mode:

| File | Content |
|---|---|
| `in_outs.txt` | One line per sampled input and per output of the stage, with the value of every sample. An output's line carries the order of its last store in the stage. |
| `sub_sem_input.json`, `sub_sem_output.json` | The stage's inputs that are sampled (floats, and integers the code converts to float) and its float outputs, those found in memory included. |
| `reach_defs_mem.json` | Pairs of a memory input and the definition that reaches it: a function input, or the output of an earlier stage. |
| `active_var_defs.json` | The definitions after the stage: the input file of the next stage of the path. |

A collection ends by itself. In function mode that is when every path has 100 samples, or
2.5 s after the first run when at least one path exists. In stage mode it is when the stage
has 100 samples. QEMU then exits with status 0 and the log holds the line
`total fuzzing time: <seconds> sec`. A function or stage that is never reached, or that
never gives a sample, leaves no result; QEMU is stopped at the time limit.
