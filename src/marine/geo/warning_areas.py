"""Which of the areas INCOIS warns for does a point belong to?

INCOIS issues its high wave, swell surge and ocean current warnings for 89 named coastal
districts and islands. The shapes are its own (data/static/incois_warning_areas.geojson, made by
scripts/warning_areas.py) and reach about 50 km out to sea, so a point is matched by where it
is, never by comparing spellings of a district name.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from functools import lru_cache

import shapely
from shapely.geometry import Point, shape

from marine.config import STATIC_DIR

AREAS_FILE = STATIC_DIR / "incois_warning_areas.geojson"
KM_PER_DEG = 111.2
# OUR OWN CHOICES, not from a cited source. A boat leaving a harbour this close to the next
# district is in that district's water within the hour, so its warnings count too.
NEAR_KM = 10.0
# Landing places up a creek lie outside every shape; the nearest one is taken up to this far.
REACH_KM = 25.0


@dataclass(frozen=True)
class WarningArea:
    name: str  # exactly as INCOIS writes it in a warning: "KANNIYAKUMARI"
    state: str
    distance_km: float  # 0 = the point is inside


@lru_cache(maxsize=1)
def _areas() -> list[tuple[str, str, shapely.Geometry]]:
    data = json.loads(AREAS_FILE.read_text(encoding="utf-8"))
    return [
        (f["properties"]["District"], f["properties"]["STATE"], shape(f["geometry"]))
        for f in data["features"]
    ]


@lru_cache(maxsize=1)
def known_areas() -> dict[str, str]:
    """name → state, for every area INCOIS issues warnings for."""
    return {name: state for name, state, _ in _areas()}


def areas_at(lat: float, lon: float) -> list[WarningArea]:
    """The areas whose warnings count at this point, its own first. Empty: too far from any."""
    kx, d = KM_PER_DEG * math.cos(math.radians(lat)), REACH_KM / KM_PER_DEG
    box = shapely.box(lon - 1.2 * d, lat - 1.1 * d, lon + 1.2 * d, lat + 1.1 * d)
    found = []
    for name, state, geom in _areas():
        if not geom.intersects(box):
            continue
        local = shapely.transform(geom, lambda c: (c - [lon, lat]) * [kx, KM_PER_DEG])
        km = round(local.distance(Point(0, 0)), 1)
        if km <= REACH_KM:
            found.append(WarningArea(name, state, km))
    found.sort(key=lambda a: a.distance_km)
    return [a for a in found if a.distance_km <= NEAR_KM] or found[:1]
