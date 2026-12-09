"""Pytest/unittest bootstrap for the SpectraGate workbench.

The product verification entry points are the ``scripts.verify_*`` modules
run with ``python3 -m`` from the repository root.  This empty conftest keeps
the repository root on ``sys.path`` when a test runner collects the package
from a copied-in test suite.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
