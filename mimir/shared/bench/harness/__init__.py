"""The helpers a harness marks its measured region with (``shared/bench/region.py`` reads the
marks): ``mimir_region.py``, ``mimir_region.h`` (C, C++), ``mimir_region.f90`` (Fortran).
A bench's commands name their directory as ``{harness.dir}``: ``-I {harness.dir}`` for C,
the path a Python harness puts on ``sys.path``; outside a bench they do nothing."""
from __future__ import annotations

import os

HERE = os.path.dirname(os.path.abspath(__file__))
