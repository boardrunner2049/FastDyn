from hostsym import execute_bytes
from hostsym.solver import unique_value
from hostsym.state import ByteMem


def test_registers_and_flat_memory_with_partial_overlap():
    # mov [rsp],rax; mov byte [rsp+1],0xee; mov ebp,[rsp]; ret
    result = execute_bytes(bytes.fromhex("48890424 c6442401ee 8b2c24 c3"),
                           registers={"rsp": 4096, "rax": 0x11223344})
    (st,) = result.exits()
    assert result.complete
    assert st.regs["rbp"] == 0x1122EE44
    assert st.memory.read(4096, 4) == 0x1122EE44
    assert st.end == ("exit", "ret", 12)


def test_solver_eliminates_contradictory_edge_and_keeps_other_outcomes():
    # test eax,eax; je ret; cmp eax,1; jb OUTSIDE; inc eax; ret
    code = bytes.fromhex("85c0 7407 83f801 727f ffc0 c3")
    result = execute_bytes(code)
    assert result.complete and len(result.exits()) == 2
    taken = next(st for st in result.paths if len(st.cond) == 1)
    assert unique_value(("lo", 4, taken.regs["rax"]), 4, taken.cond) == 0
    assert result.paths[0].end == result.paths[1].end == ("exit", "ret", len(code) - 1)


def test_initial_conditions_can_exclude_all_paths():
    zero = ("Z", 8, ("in", "rax"))
    result = execute_bytes(b"\xc3", conditions=[(zero, True), (zero, False)])
    assert result.complete and result.paths == []


def test_concrete_conditional_loop_and_budgets():
    # dec ecx; jne 0; execution falls through after three iterations
    code = bytes.fromhex("ffc9 75fc")
    result = execute_bytes(code, registers={"rcx": 3}, max_steps=6)
    (st,) = result.exits()
    assert result.complete and st.regs["rcx"] == 0 and st.steps == 6
    assert st.end == ("exit", "fallthrough", len(code))
    assert execute_bytes(code, registers={"rcx": 3}, max_steps=5).unsupported == [("step_budget", 2)]
    limited = execute_bytes(bytes.fromhex("7401 90 c3"), max_paths=1)
    assert limited.budget_exhausted and len(limited.paths) == 1


def test_unsupported_taken_target_keeps_valid_fallthrough():
    result = execute_bytes(bytes.fromhex("747f c3"))
    assert result.unsupported == [("jump_outside_code", 0)]
    assert [p.end for p in result.exits()] == [("exit", "ret", 2)]


def test_conservative_unknown_operations():
    assert execute_bytes(bytes.fromhex("0fc7f0 c3")).unsupported == [("mnemonic:rdrand", 0)]
    assert execute_bytes(bytes.fromhex("8b00 c3")).unsupported == [("symbolic_memory_address", 0)]


def test_andn_uses_inverted_first_input_and_leaves_parity_undefined():
    # andn eax,eax,ecx
    st, = execute_bytes(bytes.fromhex("c4e278f2c1")).exits()
    path = [(("Z", 4, ("sub", 4, ("in", "rax"), 1)), True),
            (("Z", 4, ("sub", 4, ("in", "rcx"), 3)), True)]
    assert unique_value(st.regs["rax"], 8, path) == 2
    assert unique_value(st.flags["SF"], 1, path) == 0
    assert unique_value(st.flags["ZF"], 1, path) == 0
    assert st.flags["CF"] == st.flags["OF"] == 0
    assert unique_value(st.flags["PF"], 1, path) is None
    assert unique_value(st.flags["AF"], 1, path) is None


def test_rip_relative_code_data_and_32_bit_address_wrapping():
    (st,) = execute_bytes(bytes.fromhex("8b0501000000 c3 efbeadde"), base=0x10000).exits()
    assert st.regs["rax"] == 0xDEADBEEF
    result = execute_bytes(bytes.fromhex("678b08"), registers={"rax": 0x100000100},
                           memory={0x100: 42, 0x101: 0, 0x102: 0, 0x103: 0})
    assert result.exits()[0].regs["rcx"] == 42


def test_havoc_keeps_distinct_bytes_independent():
    memory = ByteMem("env", {2: 0})
    memory.write(1, 1, 0)
    memory.havoc("call")
    assert memory.byte(1) != memory.byte(2)


def test_repeated_undefined_flag_is_a_fresh_observation():
    # Restore the same shift input each time. OF is undefined for a shift by 2.
    # mov eax,ecx; shl eax,2; seto bl; mov eax,ecx; shl eax,2; seto dl; xor bl,dl
    result = execute_bytes(bytes.fromhex("89c8 c1e002 0f90c3 89c8 c1e002 0f90c2 30d3"))
    (st,) = result.exits()
    assert unique_value(st.regs["rbx"], 1, st.cond) is None
    assert st.regs["rbx"][-1] != 0


def test_unknown_feasibility_retains_both_paths():
    # A shift by two makes OF undefined. Either direction of jo must be explored.
    result = execute_bytes(bytes.fromhex("c1e002 707f c3"))
    assert result.unsupported == [("jump_outside_code", 3)]
    assert len(result.exits()) == 1 and len(result.paths) == 2


def test_low_word_of_displacement_arithmetic_wraps_at_the_requested_width():
    from hostsym.state import binop, lo, mask, zx
    from hostsym.solver import equivalent

    for width in (1, 2, 4):
        x = ('in', 'rax')
        for opcode in ('add', 'sub'):
            for delta in (1, mask(width), mask(width) + 3, mask(8)):
                wide = binop(opcode, 8, zx(width, lo(width, x)), delta)
                narrow = binop(opcode, width, lo(width, x), delta & mask(width))
                assert lo(width, wide) == narrow
                # Build the unnormalized projection independently of lo().
                assert equivalent(('lo', width, wide), narrow, width, ()) is True
