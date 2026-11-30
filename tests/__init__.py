# -----------------------------------------------------------------------------
# ANNEX.cs — unit tests for answer grading and the map invariants.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""Test package: `python -m unittest` from the repository root runs it all.

The map recipe is pinned here, before any test imports `server`, so a failure
reproduces from its message alone. Explicit environment variables still win.
"""
import os

os.environ.setdefault("SHAPE_SEED", "annex-tests")
os.environ.setdefault("SHAPE", "blob")
os.environ.setdefault("GRID_W", "20")
os.environ.setdefault("GRID_H", "15")
os.environ.setdefault("ISLAND_COUNT", "2")
os.environ.setdefault("QUIET", "1")
