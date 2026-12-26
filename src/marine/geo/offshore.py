"""Where a boat from this harbour is likely to be working: a point about 30 km out to sea.

A harbour's own grid cell is sheltered. From June to August 2026 the wind there averaged little
more than half of what satellites measured in open water nearby, and the waves were 0.3–0.5 m
lower (docs/BUILD_LOG.md, Step 50). A verdict for the harbour alone is too kind to anyone who
leaves it, so the engine grades both places and the worse one decides.

Pure geometry, no model and no network. The point is the candidate on the circle that lies
farthest from land, inside Indian waters, among those a boat can steer for without crossing land.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import shapely
from shapely.geometry import LineString, Point

from marine.geo.boundaries import inside_india_eez
from marine.geo.geodesy import compass_point, destination
from marine.geo.land import load_land

# OUR OWN CHOICE, agreed 2026-12-25: not from a cited source. It lies beyond territorial waters
# (12 nautical miles, 22 km) and within a day trip for a small boat.
OFFSHORE_KM = 30.0
# In a bay or a strait there may be no open water at 30 km; try nearer before giving up.
DISTANCES_KM = (OFFSHORE_KM, 20.0)
# A harbour far up a creek has no straight way out at all. Its boats still reach the sea, so
# take the open water nearest to it, this far from any land, and do not ask how they get there.
CREEK_DISTANCES_KM = (OFFSHORE_KM, 45.0, 60.0)
CREEK_CLEARANCE_KM = 5.0
# A position already this far from land is at sea: its own forecast is the right one.
AT_SEA_KM = 15.0
# Harbours sit in river mouths and backwaters, so the first few kilometres may cross land on
# a 1:10 000 000 coastline. Beyond that the way out has to be clear.
HARBOUR_MOUTH_KM = 6.0
BEARING_STEP_DEG = 10
KM_PER_DEG = 111.2


@dataclass(frozen=True)
class OffshorePoint:
    lat: float
    lon: float
    distance_km: float
    bearing_deg: float

    @property
    def compass(self) -> str:
        return compass_point(self.bearing_deg)

    @property
    def label(self) -> str:
        """Fixed wording: agents/localize.py matches it to translate it."""
        return f"{self.distance_km:g} km out to sea ({self.compass})"


def _local(lat: float, lon: float, reach_km: float):
    """Land near the point, in kilometres east and north of it, so distances are plain."""
    kx, d = KM_PER_DEG * math.cos(math.radians(lat)), reach_km / KM_PER_DEG
    dx = reach_km / kx
    near = shapely.clip_by_rect(load_land(), lon - dx, lat - d, lon + dx, lat + d)
    return shapely.transform(near, lambda c: (c - [lon, lat]) * [kx, KM_PER_DEG])


def is_at_sea(lat: float, lon: float) -> bool:
    """Far enough from land that the position's own forecast already describes open water."""
    land = _local(lat, lon, 90.0)
    return land.is_empty or land.distance(Point(0, 0)) >= AT_SEA_KM


def _best(lat: float, lon: float, land, km: float, straight: bool) -> OffshorePoint | None:
    found: list[tuple[float, int]] = []
    for brg in range(0, 360, BEARING_STEP_DEG):
        ux, uy = math.sin(math.radians(brg)), math.cos(math.radians(brg))
        end = Point(ux * km, uy * km)
        if straight:
            way = LineString([(ux * HARBOUR_MOUTH_KM, uy * HARBOUR_MOUTH_KM), (end.x, end.y)])
            if way.intersects(land):
                continue
        elif land.distance(end) < CREEK_CLEARANCE_KM:
            continue
        if inside_india_eez(*destination(lat, lon, brg, km)):
            found.append((round(end.distance(land), 1), -brg))
    if not found:
        return None
    brg = -max(found)[1]
    at = destination(lat, lon, brg, km)
    return OffshorePoint(round(at[0], 3), round(at[1], 3), km, float(brg))


@lru_cache(maxsize=512)
def offshore_point(lat: float, lon: float) -> OffshorePoint | None:
    """None when the position is already at sea, or when no open water lies within reach."""
    if is_at_sea(lat, lon):
        return None
    land = _local(lat, lon, 90.0)
    tries = [(km, True) for km in DISTANCES_KM] + [(km, False) for km in CREEK_DISTANCES_KM]
    return next((p for km, s in tries if (p := _best(lat, lon, land, km, s))), None)
