"""Shapes that take long to put together, kept ready on disk.

Joining the outlines of India's EEZ takes 0.7 s of processor time, which is 7 s on the free server
after every wake-up. The first use stores the result as WKB (exact: the same coordinates to the
last bit) in the cache folder, and the server's image is built with it already there.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import shapely

from marine import config


def stored(name: str, source: Path, build: Callable[[], shapely.Geometry]) -> shapely.Geometry:
    """`build()`, or what it gave last time if `source` has not changed since."""
    kept = config.CACHE_DIR / f"{name}.wkb"
    try:
        if kept.stat().st_mtime >= source.stat().st_mtime:
            return shapely.from_wkb(kept.read_bytes())
    except (OSError, shapely.errors.ShapelyError):
        pass  # not there yet, or damaged: build it again
    shape = build()
    try:
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(shapely.to_wkb(shape))
    except OSError:
        pass  # a read-only disk costs time, not correctness
    return shape
