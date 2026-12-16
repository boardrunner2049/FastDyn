"""``scopt deploy`` and ``scopt rundir``: per-run directories, deploy oracle,
launch and the post-run proof (WP8, design §4.8)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click


def register(group: click.Group) -> None:
    group.add_command(deploy_cmd)
    group.add_command(rundir)


def _emit(doc, as_json: bool, summary: dict) -> None:
    if as_json:
        click.echo(json.dumps(doc, indent=2, sort_keys=True))
    else:
        for k, v in summary.items():
            click.echo(f"{k}: {v}")


def _selected_cache(path, config):
    from ..run.selection_receipt import verify_candidate_receipt

    doc = json.loads(path.read_text())
    if (not isinstance(doc, dict) or doc.get("schema") != "scopt.warm_selection/1"
            or doc.get("status") not in ("ok", "fallback")):
        raise ValueError("no successful selection")
    selected = doc["selected"]
    chosen = doc["artifacts"][selected]
    if selected not in ("warm", "candidate") or chosen["path"] != doc["selected_artifact"]:
        raise ValueError("selected artifact disagrees with recorded source")
    if selected == "candidate":
        verify_candidate_receipt(path, doc, config)
    elif "ordinary_replay" in chosen:
        from ..run.selection_receipt import _arm_receipt
        _arm_receipt(selected, chosen)
    runtime = doc.get("runtime") if selected == "candidate" or "ordinary_replay" in chosen else None
    return (chosen["path"], chosen["cache_sha256"], runtime, chosen.get("restore_hints", {}).get("sha256"),
            chosen.get("ordinary_replay"), chosen.get("sealed_mode"))


@click.command("deploy")
@click.argument("artifact", required=False, type=click.Path(exists=True))
@click.option("--sealed", is_flag=True, help="Deploy an exact-PC cache in its captured sealed mode.")
@click.option("--selection", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="Verify and use the cache chosen by scopt select-warm. Keep the candidate "
                   "decision with its complete timing evidence directory.")
@click.option("-c", "--config", "base_toml", required=True, type=click.Path(exists=True,
              dir_okay=False), help="Base FastDyn TOML.")
@click.option("--run-dir", required=True, type=click.Path(file_okay=False),
              help="Fresh run directory to create (must not exist or be empty).")
@click.option("--check", is_flag=True, help="Also run the shim twice in scratch work dirs and "
              "require equal fingerprints.")
@click.option("--method", type=click.Choice(["oracle", "seed"]), default="oracle",
              show_default=True, help="oracle: FastDyn shim; seed: one cold seed run.")
@click.option("--quiet/--no-quiet", "quiet", default=False, show_default=True,
              help="Run FastDyn with -q (the oracle and the launch always agree).")
@click.option("--qemu", type=click.Path(exists=True, dir_okay=False),
              help="QEMU binary, exported as FASTDYN_QEMU (default: inherit).")
@click.option("--timeout", "timeout_s", type=float, default=120.0, show_default=True)
@click.option("--x-manifest-override", "manifest_override", hidden=True,
              type=click.Path(exists=True, dir_okay=False),
              help="Testing only: replace the oracle manifest with this file after the copy.")
@click.option("--json", "as_json", is_flag=True)
def deploy_cmd(artifact, selection, sealed, base_toml, run_dir, check, method, quiet, qemu, timeout_s,
               manifest_override, as_json):
    """Create RUN_DIR from BASE.toml and deploy ARTIFACT (artifact dir or .sc) into it.

    Exit status 2 when deploy refuses (reason code printed).
    """
    from ..run.deploy import DeployError, deploy_new

    if bool(artifact) == bool(selection):
        raise click.UsageError("Supply one of ARTIFACT or --selection.")
    cache_digest = measured_runtime = hint_digest = replay = sealed_mode = None
    if selection:
        try:
            (artifact, cache_digest, measured_runtime, hint_digest,
             replay, sealed_mode) = _selected_cache(selection, base_toml)
            if sealed and sealed_mode is None:
                raise ValueError("selection was made without sealed replay")
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise click.ClickException(f"Invalid cache selection: {exc}") from exc
    try:
        rd, doc = deploy_new(artifact, base_toml, run_dir, check=check, method=method,
                             quiet=quiet, qemu=qemu, timeout_s=timeout_s,
                             manifest_override=manifest_override, expected_sc_sha256=cache_digest,
                             measured_runtime=measured_runtime, expected_hint_sha256=hint_digest,
                             ordinary_replay=replay, expected_sealed_mode=sealed_mode, sealed=sealed)
    except DeployError as e:
        click.echo(f"deploy refused: {e.code}: {e.detail}", err=True)
        sys.exit(2)
    _emit(doc, as_json, {
        "run_dir": doc["run_dir"], "method": doc["method"],
        "fingerprint": doc["oracle"]["fingerprint"],
        # --check (two extra shim runs, equal fingerprints); off by default
        "check": "not run (no --check)" if "check" not in doc else
                 ("ok" if doc["check"]["ok"] else "FAILED"),
        "deployed_records": doc["state"]["n"],
        "bundle_id": doc["identity"].get("bundle_id"),
    })


@click.group()
def rundir() -> None:
    """Per-run directories: create, launch, prove."""


@rundir.command("create")
@click.option("-c", "--config", "base_toml", required=True, type=click.Path(exists=True,
              dir_okay=False))
@click.option("--run-dir", required=True, type=click.Path(file_okay=False))
@click.option("--quiet/--no-quiet", "quiet", default=False, show_default=True)
@click.option("--qemu", type=click.Path(exists=True, dir_okay=False))
def rundir_create(base_toml, run_dir, quiet, qemu):
    """Create a fresh run directory (run.toml with only the path keys rewritten)."""
    from ..run.launcher import RunDirError, create_run_dir
    from ..run.toml_rewrite import TomlRewriteError

    try:
        rd = create_run_dir(base_toml, run_dir, quiet=quiet, qemu=qemu)
    except (RunDirError, TomlRewriteError) as e:
        click.echo(f"refused: {e}", err=True)
        sys.exit(2)
    click.echo(str(rd.root))


@rundir.command("oracle")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--timeout", "timeout_s", type=float, default=120.0, show_default=True)
def rundir_oracle(run_dir, timeout_s):
    """Run only the deploy oracle in RUN_DIR: writes the FastDyn manifest and oracle.json."""
    from ..run.deploy import DeployError, oracle
    from ..run.launcher import RunDir

    rd = RunDir.open(run_dir)
    try:
        rec = oracle(rd, timeout_s=timeout_s)
    except DeployError as e:
        click.echo(f"refused: {e.code}: {e.detail}", err=True)
        sys.exit(2)
    click.echo(f"manifest: {rd.manifest}")
    click.echo(f"fingerprint: {rec['supercache']['fingerprint']}")


@rundir.command("launch")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--timeout", "timeout_s", type=float, default=120.0, show_default=True)
@click.option("--reference-norm", type=click.Path(exists=True, dir_okay=False),
              help="Compare the B0-normalized output with this .norm/.log file; a "
                   "mismatch makes the exit status 1.")
@click.option("--inputs", "input_file", type=click.Path(exists=True, dir_okay=False),
              help="Input file written into the --input-bank RAM bank after the RAM reset "
                   "(launch resets every RAM bank, so a file put there by hand is lost).")
@click.option("--input-bank", default="input", show_default=True,
              help="Id of the file-backed memory bank that receives --inputs.")
@click.option("--v7-stats", is_flag=True,
              help="Collect QEMU_SC_V7_STATS=<run-dir>/v7-stats.json (diagnostic run).")
@click.option("--immutable-firmware", is_flag=True,
              help="Skip live guest-instruction checks on restore. Use the exact firmware "
                   "that produced the cache and keep its executable bytes immutable.")
@click.option("--json", "as_json", is_flag=True)
def rundir_launch(run_dir, timeout_s, reference_norm, input_file, input_bank, v7_stats,
                  immutable_firmware, as_json):
    """Run FastDyn once in RUN_DIR, then the post-run proof; writes run.json.

    Exit status 0 only when the verdict is PASS (or NOT_PROVED for an
    undeployed run that exited 0) and, with --reference-norm, the normalized
    output equals the reference; else 1. 2 when refused.
    """
    from ..run.launcher import RunDir, RunDirError, launch

    inputs = {input_bank: input_file} if input_file else None
    stats_path = Path(run_dir).resolve() / "v7-stats.json"
    extra_env = {"QEMU_SC_V7_STATS": str(stats_path)} if v7_stats else None
    try:
        doc = launch(RunDir.open(run_dir), timeout_s=timeout_s, reference_norm=reference_norm,
                     inputs=inputs, extra_env=extra_env, immutable_firmware=immutable_firmware)
    except RunDirError as e:
        click.echo(f"refused: {e}", err=True)
        sys.exit(2)
    if v7_stats:
        try:
            stats = json.loads(stats_path.read_text())
        except (OSError, ValueError) as exc:
            stats = {"schema": None, "problems": [f"v7 stats unreadable: {exc}"]}
        if stats.get("schema") != "qemu-sc-v7-stats@1":
            stats.setdefault("problems", []).append(
                "schema is not qemu-sc-v7-stats@1")
        expected = None
        try:
            deployed = json.loads((Path(run_dir) / "deploy.json").read_text())
            expected = (deployed.get("state") or {}).get("firmware_artifact_id8")
        except (OSError, ValueError):
            pass
        identity_ok = (stats.get("loaded") is True and expected is not None and
                       stats.get("artifact_id8") == expected)
        if not identity_ok:
            stats.setdefault("problems", []).append(
                f"loaded artifact id {stats.get('artifact_id8')!r} != deployed {expected!r}")
        stats["loaded_artifact_identity_ok"] = identity_ok
        from ..run.v7_stats import counter_problems
        counter_errors = counter_problems(stats)
        if counter_errors:
            stats.setdefault("problems", []).extend(
                f"v7 counters: {problem}" for problem in counter_errors)
        doc["v7_stats"] = stats
    ref_equal = (doc.get("reference_norm") or {}).get("equal")
    _emit(doc, as_json, {
        "verdict": doc["verdict"], "exit_code": doc["exit_code"], "appended": doc["appended"],
        "bench": doc["bench"], "proof_failed": (doc["proof"] or {}).get("failed"),
        "reference_norm_equal": ref_equal,
    })
    ok = doc["verdict"] in ("PASS", "NOT_PROVED")
    if reference_norm is not None and ref_equal is not True:
        click.echo("output differs from --reference-norm", err=True)
        ok = False
    if v7_stats and not doc["v7_stats"]["loaded_artifact_identity_ok"]:
        click.echo("v7 loaded artifact identity was not proved", err=True)
        ok = False
    if doc.get("immutable_firmware_error"):
        click.echo(doc["immutable_firmware_error"], err=True)
    sys.exit(0 if ok else 1)


@rundir.command("prove")
@click.argument("run_dir", type=click.Path(exists=True, file_okay=False))
def rundir_prove(run_dir):
    """Re-run the §4.8 proof for RUN_DIR (prints JSON)."""
    from ..run.launcher import RunDir
    from ..run.proof import prove_run

    doc = prove_run(RunDir.open(run_dir))
    click.echo(json.dumps(doc, indent=2, sort_keys=True))
    sys.exit(0 if doc["verdict"] == "PASS" else 1)
