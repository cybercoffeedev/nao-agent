"""Shared test fixtures and import path setup.

The application lives in ``python/`` (not a package installed into the
environment), so tests need that directory on ``sys.path`` to import ``agent``,
``robot`` and ``config``.
"""

import sys
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parent.parent / "python"

if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))