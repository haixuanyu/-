"""Filesystem roots shared by source and packaged desktop runtimes.

The repository layout is the default for development and server deployments.
The Windows desktop launcher supplies ``WUZIDITU_RESOURCE_DIR`` so read-only
assets can live under Electron's resources directory while mutable state lives
under the per-user application data directory.
"""

from __future__ import annotations

import os
from pathlib import Path


SOURCE_ROOT = Path(__file__).resolve().parents[1]


def resource_root() -> Path:
    """Return the absolute root containing read-only application resources."""

    configured = str(os.getenv("WUZIDITU_RESOURCE_DIR", "")).strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return SOURCE_ROOT


__all__ = ["SOURCE_ROOT", "resource_root"]
