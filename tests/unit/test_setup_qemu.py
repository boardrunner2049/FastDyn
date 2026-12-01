"""Exercise setup's QEMU lifecycle with local Git sources and a tiny build.

Git, patch application, and make are real; no network or QEMU compiler is used.
"""

import os
from pathlib import Path
import subprocess

import pytest


SETUP = Path(__file__).resolve().parents[2] / "setup.sh"
HEADER = Path("include/qemu/qemu-plugin.h")


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, stderr=subprocess.PIPE
    ).strip()


def run_function(name, *args):
    return subprocess.run(
        [
            "bash", "-ec",
            'source "$1" --help >/dev/null; shift; "$@"',
            "test-setup", str(SETUP), name, *map(str, args),
        ],
        capture_output=True, text=True, timeout=20,
    )


def assert_success(result):
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def source_repo(tmp_path):
    root = tmp_path / "origin"
    root.mkdir()
    git(root, "init", "-b", "fastdyn")
    (root / HEADER).parent.mkdir(parents=True)
    (root / HEADER).write_text("base\n")
    (root / "local-change").write_text("original\n")
    configure = root / "configure"
    configure.write_text(
        "#!/usr/bin/env bash\nset -e\n"
        'printf "%s\\n" "$@" > configure.args\n'
        'targets=${1#--target-list=}\n'
        'printf "TARGET_DIRS=%s\\n" "${targets//,/ }" > config-host.mak\n'
        "cat > Makefile <<'MAKE'\n"
        ".PHONY: FORCE\n"
        "qemu-system-%: FORCE\n"
        "\tcat ../include/qemu/qemu-plugin.h ../local-change > $@\n"
        "\tchmod +x $@\n"
        "\techo build >> build-runs\n"
        "MAKE\n"
        "touch build.ninja\n"
    )
    configure.chmod(0o755)
    git(root, "add", ".")
    git(
        root, "-c", "user.name=Setup Test", "-c", "user.email=setup@example.test",
        "-c", "commit.gpgsign=false", "commit", "-m", "QEMU fixture",
    )
    git(root, "tag", "test-ref")
    return root


@pytest.fixture
def patch_repo(tmp_path):
    root = tmp_path / "fastdyn"
    (root / "patches").mkdir(parents=True)
    (root / "patches/qemu-fastdyn-plugin-icount.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-base\n"
        "+patched\n"
    )
    (root / "patches/qemu-fastdyn-insn-fragments.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched\n"
        "+patched-fragments\n"
    )
    (root / "patches/qemu-fastdyn-mmio.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-fragments\n"
        "+patched-mmio\n"
    )
    (root / "patches/qemu-fastdyn-mmio-pc.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-mmio\n"
        "+patched-mmio-pc\n"
    )
    (root / "patches/qemu-fastdyn-constant-pc.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-mmio-pc\n"
        "+patched-constant-pc\n"
    )
    (root / "patches/qemu-fastdyn-translation-overhead.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-constant-pc\n"
        "+patched-translation-overhead\n"
    )
    (root / "patches/qemu-fastdyn-ram-spans.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-translation-overhead\n"
        "+patched-ram-spans\n"
    )
    (root / "patches/qemu-fastdyn-sparse-spans.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-ram-spans\n"
        "+patched-sparse-spans\n"
    )
    (root / "patches/qemu-fastdyn-prepared-spans.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-sparse-spans\n"
        "+patched-prepared-spans\n"
    )
    (root / "patches/qemu-fastdyn-capture.patch").write_text(
        "diff --git a/include/qemu/qemu-plugin.h b/include/qemu/qemu-plugin.h\n"
        "--- a/include/qemu/qemu-plugin.h\n"
        "+++ b/include/qemu/qemu-plugin.h\n"
        "@@ -1 +1 @@\n"
        "-patched-prepared-spans\n"
        "+patched-capture\n"
    )
    return root


@pytest.mark.parametrize("existing_ws", [False, True])
@pytest.mark.parametrize("ref", ["fastdyn", "test-ref"])
def test_clone_downloads_only_and_preserves_workspace(tmp_path, source_repo, existing_ws, ref):
    target = tmp_path / "qemu with spaces"
    ram = target / "ws/my_m4_ram"
    if existing_ws:
        ram.parent.mkdir(parents=True)
        ram.write_bytes(b"existing RAM")

    assert_success(run_function("fastdyn_setup_qemu_clone", target, source_repo, ref))

    assert git(target, "rev-parse", "HEAD") == git(source_repo, "rev-parse", ref)
    assert (target / HEADER).read_text() == "base\n"
    assert not (target / "build").exists()
    if existing_ws:
        assert ram.read_bytes() == b"existing RAM"


@pytest.mark.parametrize("worktree", [False, True])
def test_clone_preserves_existing_branch_remote_and_changes(tmp_path, source_repo, worktree):
    target = tmp_path / "qemu"
    if worktree:
        git(source_repo, "worktree", "add", "-b", "local-work", str(target))
    else:
        assert_success(run_function("fastdyn_setup_qemu_clone", target, source_repo, "fastdyn"))
        git(target, "checkout", "-b", "local-work")
    git(target, "remote", "add", "personal", "/missing/personal-origin")
    (target / HEADER).write_text("local changes\n")
    git(target, "add", str(HEADER))
    (target / "local-change").write_text("unstaged changes\n")
    before = (
        git(target, "rev-parse", "HEAD"), git(target, "branch", "--show-current"),
        git(target, "remote", "-v"), git(target, "diff", "--cached"), git(target, "diff"),
    )

    assert_success(run_function("fastdyn_setup_qemu_clone", target, "/missing/repo", "missing-ref"))

    assert before == (
        git(target, "rev-parse", "HEAD"), git(target, "branch", "--show-current"),
        git(target, "remote", "-v"), git(target, "diff", "--cached"), git(target, "diff"),
    )


def test_clone_can_retry_failed_fetch(tmp_path, source_repo):
    target = tmp_path / "qemu"
    failed = run_function("fastdyn_setup_qemu_clone", target, source_repo, "missing-ref")
    assert failed.returncode != 0
    assert_success(run_function("fastdyn_setup_qemu_clone", target, source_repo, "fastdyn"))
    assert (target / HEADER).read_text() == "base\n"


def test_clone_does_not_overwrite_untracked_files(tmp_path, source_repo):
    target = tmp_path / "qemu"
    target.mkdir()
    (target / "configure").write_text("keep this file\n")
    result = run_function("fastdyn_setup_qemu_clone", target, source_repo, "fastdyn")
    assert result.returncode != 0
    assert (target / "configure").read_text() == "keep this file\n"


def test_build_requires_sources_before_environment_setup(tmp_path):
    target = tmp_path / "qemu"
    venv = tmp_path / "venv"
    result = subprocess.run(
        ["bash", str(SETUP), "--build-qemu", "--qemu-root", str(target), "--venv", str(venv)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert "--clone-qemu --build-qemu" in result.stderr
    assert not target.exists()
    assert not venv.exists()


def test_build_patches_and_rebuilds_local_sources_without_fetching(source_repo, patch_repo):
    git(source_repo, "remote", "add", "origin", "/missing/offline-origin")
    git(source_repo, "checkout", "-b", "local-work")
    head = git(source_repo, "rev-parse", "HEAD")
    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, source_repo))
    binary = source_repo / "build/qemu-system-arm"
    assert binary.read_text() == "patched-capture\noriginal\n"

    (source_repo / "local-change").write_text("updated locally\n")
    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, source_repo))

    assert binary.read_text() == "patched-capture\nupdated locally\n"
    assert (source_repo / "build/build-runs").read_text().splitlines() == ["build", "build"]
    assert git(source_repo, "rev-parse", "HEAD") == head
    assert git(source_repo, "branch", "--show-current") == "local-work"
    assert git(source_repo, "remote", "get-url", "origin") == "/missing/offline-origin"


def test_existing_binary_is_rebuilt_after_patch_application(source_repo, patch_repo):
    build = source_repo / "build"
    build.mkdir()
    binary = build / "qemu-system-arm"
    binary.write_text("old unpatched binary\n")
    binary.chmod(0o755)

    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, source_repo))
    assert binary.read_text() == "patched-capture\noriginal\n"


def test_patch_series_upgrades_a_checkout_with_the_previous_tip(source_repo, patch_repo):
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-plugin-icount.patch"))
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-insn-fragments.patch"))
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-mmio.patch"))
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-mmio-pc.patch"))
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-constant-pc.patch"))

    assert_success(run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo))

    assert (source_repo / HEADER).read_text() == "patched-capture\n"


def test_patch_series_upgrades_an_older_prefix(source_repo, patch_repo):
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-plugin-icount.patch"))
    git(source_repo, "apply", str(patch_repo / "patches/qemu-fastdyn-insn-fragments.patch"))

    assert_success(run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo))

    assert (source_repo / HEADER).read_text() == "patched-capture\n"


def test_patch_series_is_idempotent(source_repo, patch_repo):
    assert_success(run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo))
    first = (source_repo / HEADER).read_text()

    assert_success(run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo))

    assert first == "patched-capture\n"
    assert (source_repo / HEADER).read_text() == first


def test_missing_required_terminal_patch_fails_clearly(source_repo, patch_repo):
    (patch_repo / "patches/qemu-fastdyn-capture.patch").unlink()

    result = run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo)

    assert result.returncode != 0
    assert "missing required QEMU patch" in result.stderr


def test_build_accepts_explicit_multi_target_list(source_repo, patch_repo):
    targets = "arm-softmmu,aarch64-softmmu,x86_64-softmmu,riscv32-softmmu,riscv64-softmmu"

    assert_success(run_function(
        "fastdyn_setup_qemu_build", patch_repo, source_repo, targets
    ))

    assert f"--target-list={targets}" in (source_repo / "build/configure.args").read_text()
    for target in ("arm", "aarch64", "x86_64", "riscv32", "riscv64"):
        binary = source_repo / f"build/qemu-system-{target}"
        assert binary.read_text() == "patched-capture\noriginal\n"


def test_multi_target_build_reconfigures_an_existing_default_build(source_repo, patch_repo):
    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, source_repo))
    targets = "arm-softmmu,aarch64-softmmu,x86_64-softmmu,riscv32-softmmu,riscv64-softmmu"

    assert_success(run_function(
        "fastdyn_setup_qemu_build", patch_repo, source_repo, targets
    ))

    assert (source_repo / "build/config-host.mak").read_text() == (
        "TARGET_DIRS=arm-softmmu aarch64-softmmu x86_64-softmmu "
        "riscv32-softmmu riscv64-softmmu\n"
    )
    assert f"--target-list={targets}" in (source_repo / "build/configure.args").read_text()


def test_patch_failure_stops_build_even_with_existing_binary(source_repo, patch_repo):
    (source_repo / HEADER).write_text("incompatible source\n")
    build = source_repo / "build"
    build.mkdir()
    binary = build / "qemu-system-arm"
    binary.write_text("existing binary\n")
    binary.chmod(0o755)

    result = run_function("fastdyn_setup_qemu_build", patch_repo, source_repo)

    assert result.returncode != 0
    assert "does not apply cleanly" in result.stderr
    assert not (build / "configure.args").exists()
    assert binary.read_text() == "existing binary\n"


def test_build_initializes_pinned_submodule_without_advancing_ref(source_repo, patch_repo):
    relative = "third_party/common/qemu"
    target = patch_repo / relative
    git(patch_repo, "init")
    git(patch_repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source_repo), relative)
    pinned = git(target, "rev-parse", "HEAD")
    git(patch_repo, "submodule", "deinit", "-f", relative)
    (source_repo / "local-change").write_text("new upstream commit\n")
    git(source_repo, "add", ".")
    git(source_repo, "-c", "user.name=Setup Test", "-c", "user.email=setup@example.test",
        "-c", "commit.gpgsign=false", "commit", "-m", "Advance upstream")

    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, target))

    assert git(target, "rev-parse", "HEAD") == pinned
    assert (target / "build/qemu-system-arm").read_text() == "patched-capture\noriginal\n"
    (target / "local-change").write_text("local submodule edit\n")
    assert_success(run_function("fastdyn_setup_qemu_build", patch_repo, target))
    assert git(target, "rev-parse", "HEAD") == pinned
    assert (target / "build/qemu-system-arm").read_text() == "patched-capture\nlocal submodule edit\n"


def test_hint_rejects_stale_binary_even_when_source_is_fully_patched(source_repo, patch_repo):
    assert_success(run_function("fastdyn_setup_qemu_patch", patch_repo, source_repo))
    build = source_repo / "build"
    build.mkdir()
    binary = build / "qemu-system-arm"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)

    result = run_function(
        "fastdyn_setup_qemu_hint", patch_repo, source_repo,
        "/unused/repository", "unused-ref",
    )

    assert_success(result)
    assert "QEMU binary is stale" in result.stderr
    assert "qemu_plugin_fastdyn_const_pc_chain_version" in result.stderr


@pytest.mark.parametrize(
    "options,expected",
    [
        ([], []),
        (["--clone-qemu"], ["clone"]),
        (["--build-qemu"], ["build", "plugin"]),
        (["--clone-qemu", "--build-qemu"], ["clone", "build", "plugin"]),
        (["--build-qemu", "--clone-qemu"], ["clone", "build", "plugin"]),
        (["--clone-qemu", "--build-qemu", "--build-gazebo"], ["clone", "build", "gazebo"]),
    ],
)
def test_main_dispatches_requested_steps_in_dependency_order(tmp_path, source_repo, options, expected):
    # Stub unrelated setup work and lifecycle functions to isolate CLI dispatch.
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    python = venv / "bin/python"
    python.write_text("#!/bin/sh\nexit 0\n")
    python.chmod(0o755)
    calls = tmp_path / "calls"
    script = '''
source "$1" --help >/dev/null
shift
ctags() { :; }
fastdyn_setup_qemu_clone() { echo clone >> "$SETUP_CALLS"; }
fastdyn_setup_qemu_build() { echo build >> "$SETUP_CALLS"; }
fastdyn_setup_plugin_build() { echo plugin >> "$SETUP_CALLS"; }
fastdyn_setup_gazebo_plugin_build() { echo gazebo >> "$SETUP_CALLS"; }
fastdyn_setup_main "$fastdyn_setup_repo_root" "$@"
'''
    result = subprocess.run(
        [
            "bash", "-ec", script, "test-setup", str(SETUP),
            "--python", str(python), "--venv", str(venv),
            "--qemu-root", str(source_repo), "--skip-submodules", "--skip-optifuzz",
            "--skip-qemu-workspace", "--no-upgrade-pip", *options,
        ],
        env={**os.environ, "SETUP_CALLS": str(calls)},
        capture_output=True, text=True, timeout=10,
    )
    assert_success(result)
    assert (calls.read_text().splitlines() if calls.exists() else []) == expected
