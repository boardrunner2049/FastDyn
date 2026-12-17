"""Standalone entry point for the isolated SCOPT native helper solver."""
from pathlib import Path
from runpy import run_path

implementation = Path(__file__).resolve().parents[2] / "scopt/validate_sym/helper_leaf.py"
if __name__ == "__main__":
    run_path(str(implementation), run_name="__main__")
else:
    namespace = run_path(str(implementation))
    Unsupported, compare = namespace["Unsupported"], namespace["compare"]
