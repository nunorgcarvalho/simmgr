"""``python -m simmgr.dash``: the same as ``simmgr dashboard`` (see :mod:`simmgr.dash.cli`)."""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
