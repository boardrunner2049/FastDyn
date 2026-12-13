"""Prepare the linked native TCG helper catalog for scopt O4."""

from pathlib import Path
import json
import subprocess
import tempfile

import click


_FILE = click.Path(path_type=Path, dir_okay=False, resolve_path=True)
_DIR = click.Path(path_type=Path, file_okay=False, resolve_path=True)


def register(group: click.Group) -> None:
    group.add_command(helper_catalog)
    group.add_command(helper_sites)
    group.add_command(helper_softfloat)


@click.command("helper-sites")
@click.option("--snapshot", type=_DIR, required=True, help="Original imported scopt snapshot.")
@click.option("--qemu", type=_FILE, required=True, help="Exact unstripped executable from the capture.")
@click.option("--profile", type=_FILE, help="Optional matching per-site execution counts.")
@click.option("--helper", help="Display only calls to this helper.")
@click.option("--helper-model", type=click.Choice(["cortex-m4", "cortex-m3"]),
              help="Show sites eligible for the selected model-specific catalog.")
@click.option("--summary", is_flag=True, help="Group the inventory by helper and show call-site and proof counts.")
@click.option("--format", "output_format", type=click.Choice(["table", "jsonl"]), default="table")
def helper_sites(snapshot, qemu, profile, helper, helper_model, summary, output_format):
    """List captured TCG and backend load/store helper calls, proofs and skip reasons."""
    from ..helper_spec.collect import collect
    from ..helper_spec.sites import describe, read_rows, site_id, summarize

    try:
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            collect(snapshot, profile, qemu, folder, inventory=True, quiet=True, helper_model=helper_model)
            rows = (row for row in read_rows(folder / "all-sites.jsonl") if not helper or row["helper"] == helper)
            if summary:
                if output_format == "table":
                    click.echo("KIND  HELPER  SITES  PROVEN  CALLS")
                for row in summarize(rows):
                    count = row["site_calls"] if row["site_calls"] is not None else "?"
                    click.echo(json.dumps(row) if output_format == "jsonl" else
                               f"{row['kind']}  {row['helper'] or '?'}  {row['sites']}  {row['proven_sites']}  {count}")
                return
            if output_format == "table":
                click.echo("SITE  HELPER  CALLS  BINDINGS OR REASON")
            for row in rows:
                click.echo(json.dumps({**row, "id": site_id(row)}) if output_format == "jsonl" else describe(row))
    except (OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.command("helper-catalog", context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--training", type=(_DIR, _FILE), multiple=True, metavar="SNAPSHOT PROFILE",
              help="Original imported snapshot and its exact helper-site profile. Repeat for multiple captures.")
@click.option("--snapshot", type=_DIR, multiple=True, help="Original snapshot without a profile. Repeatable.")
@click.option("--qemu", type=_FILE, required=True,
              help="Unstripped QEMU executable that produced every training capture.")
@click.option("--qemu-build", type=_DIR,
              help="Up-to-date Meson/Ninja build that produced the training QEMU executable.")
@click.option("--bitcode", type=_FILE,
              help="Linked LLVM bitcode from the exact configured QEMU build. Requires --bitcode-provenance.")
@click.option("--bitcode-provenance", type=_FILE,
              help="Build receipt with the QEMU and bitcode SHA-256 hashes.")
@click.option("--qemu-source", type=_DIR,
              help="QEMU source tree with its registry generator. Defaults to the source recorded by Meson.")
@click.option("--target", help="Ninja executable target. Defaults to the training QEMU filename.")
@click.option("--llvm-bin", type=_DIR, required=True,
              help="LLVM bin directory containing llvm-config, Clang and the LLVM tools.")
@click.option("--specializer", type=_FILE,
              help="Compatible external helper-specialization executable. Defaults to scopt's Python specializer.")
@click.option("--clang-arg", multiple=True, help="Additional sidecar compiler flag. Repeat for multiple flags.")
@click.option("--tb-state-model", type=click.Choice(["cortex-m4"]),
              help="Generate live and model-folded O3 TB state getters for cold per-CPU selection in QEMU.")
@click.option("--helper-model", type=click.Choice(["cortex-m4", "cortex-m3"]),
              help="Fold realized CPU features in the M4 NZCV or M3 M-profile hflags helper.")
@click.option("--helper-model-callees", type=click.Choice(["runtime", "secure-reg", "all"]),
              help="Inline the NZCV runtime callees, secure-register selector, or both in the model helper.")
@click.option("--callee-depth", type=click.IntRange(min=0), default=1, show_default=True,
              help="Levels of direct LLVM callees to resolve when building bitcode.")
@click.option("--limit", type=click.IntRange(min=1),
              help="Maximum number of constant argument tuples to try, ranked by measured helper calls.")
@click.option("--helper", "helpers", multiple=True, help="Generate variants for this helper. Repeatable.")
@click.option("--site", "sites", multiple=True, help="Specialize this exact call site from scopt helper-sites. Repeatable.")
@click.option("--interactive", is_flag=True, help="Browse calls and choose exact sites before building.")
@click.option("--cache-dir", type=_DIR, help="Reusable on-demand objects (default: the scopt/helper-spec user cache).")
@click.option("--cc", envvar="CC", default="cc", show_default=True, show_envvar=True,
              help="Host C compiler for the relocatable QEMU registry.")
@click.option("--output", type=_DIR, required=True,
              help="New directory for helper-catalog.o, the variants and the preparation receipt.")
def helper_catalog(snapshot, **options):
    """Build an O3 native helper catalog for a QEMU executable.

    Supply either --qemu-build or previously linked --bitcode. With multiple
    --training pairs, every snapshot must come from the same executable.
    Link the resulting helper-catalog.o into QEMU to enable --helper-spec.
    """
    from ..helper_spec.prepare import CatalogOptions, prepare

    options["training"] += tuple((s, None) for s in snapshot)
    if not options["training"]:
        raise click.UsageError("provide --snapshot or --training")
    try:
        config = CatalogOptions(**options)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc
    try:
        prepare(config)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise click.ClickException(str(exc)) from exc


@click.command("helper-softfloat")
@click.option("--manifest", type=_FILE, required=True, help="Existing O4 variants.json.")
@click.option("--candidates", type=_FILE, required=True, help="Collector binding/count JSONL.")
@click.option("--helper", "helpers", multiple=True, help="Restrict selection to this helper name.")
@click.option("--limit", type=click.IntRange(min=1), default=6, show_default=True,
              help="Maximum profiled argument tuples to attempt, highest call counts first.")
@click.option("--qemu", type=_FILE, required=True, help="Executable matching the input sidecar or build.")
@click.option("--qemu-build", type=_DIR, help="Configured matching Meson build.")
@click.option("--target", help="Meson target name if different from the QEMU executable name.")
@click.option("--qemu-source", type=_DIR, help="Source tree with QEMU's registry generator.")
@click.option("--bitcode", type=_FILE, help="Alternatively, supply matched VFP and SoftFloat LLVM IR.")
@click.option("--bitcode-provenance", type=_FILE, help="Manifest binding QEMU and bitcode SHA-256.")
@click.option("--llvm-bin", type=_DIR, required=True)
@click.option("--cache-dir", type=_DIR, help="Cache for on-demand native objects.")
@click.option("--cc", default="cc", envvar="CC")
@click.option("--output", type=_DIR, required=True, help="New directory for the catalog and receipt.")
def helper_softfloat(**options):
    """Specialize the SoftFloat callees of selected ARM floating-point helpers."""
    from ..helper_spec.softfloat import prepare_softfloat

    try:
        result = prepare_softfloat(**options)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise click.ClickException(str(exc)) from exc
    applied = sum("selected_sha256" in rule for rule in result["forms"])
    click.echo(f"Deepened {applied} of {len(result['forms'])} selected forms.")
