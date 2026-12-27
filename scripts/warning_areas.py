"""Save the areas INCOIS issues its sea warnings for: data/static/incois_warning_areas.geojson.

    uv run python scripts/warning_areas.py

One shape per coastal district or island, reaching about 50 km out to sea. INCOIS's own warning
map (incois.gov.in/site/services/hwa.jsp) draws these shapes and matches them to its warnings by
the District name, which is kept here exactly as issued. The original is 7 MB; the outlines are
simplified to about 500 m.
"""

from __future__ import annotations

import json

import httpx
import shapely
import truststore
from shapely.geometry import mapping, shape

from marine.config import STATIC_DIR

URL = "https://samudra.incois.gov.in/incoismobileappdata/rest/incois/districtpolygons"
SIMPLIFY_DEG = 0.005


def main() -> None:
    truststore.inject_into_ssl()
    r = httpx.get(URL, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    features = []
    for f in r.json()["features"]:
        g = shapely.make_valid(shape(f["geometry"])).simplify(SIMPLIFY_DEG)
        p = f["properties"]
        features.append(
            {
                "type": "Feature",
                "properties": {"District": p["District"], "STATE": p["STATE"]},
                "geometry": mapping(shapely.set_precision(g, 0.0001)),
            }
        )
    out = STATIC_DIR / "incois_warning_areas.geojson"
    out.write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, separators=(",", ":")),
        encoding="utf-8",
    )
    print(f"{len(features)} areas, {out.stat().st_size / 1024:.0f} KB -> {out}")


if __name__ == "__main__":
    main()
