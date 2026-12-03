"""Compatibility import for the shared x86-64 instruction semantics."""

import sys

from hostsym import semantics

# Share the module itself so native model checks exercise the installed kernel.
sys.modules[__name__] = semantics
