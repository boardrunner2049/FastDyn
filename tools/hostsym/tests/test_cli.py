from hostsym.cli import main


def test_modular_arithmetic_proof(capsys):
    # rax = ((rdi + rsi) - rsi) - rdi for arbitrary 64-bit inputs.
    assert main(["--hex", "4889f84801f04829f04829f8c3",
                 "--register", "rax", "--equals", "0"]) == 0
    assert "proved:" in capsys.readouterr().out


def test_witness_and_incomplete_execution(tmp_path, capsys):
    binary = tmp_path / "code"
    binary.write_bytes(bytes.fromhex("4889f8c3"))  # mov rax,rdi; ret
    query = ["--file", str(binary), "--register", "rax", "--equals", "0"]
    assert main(query) == 1
    assert "disproved:" in capsys.readouterr().out
    binary.write_bytes(bytes.fromhex("ffd0"))  # call rax
    assert main(query) == 2
    assert "inconclusive:" in capsys.readouterr().out
