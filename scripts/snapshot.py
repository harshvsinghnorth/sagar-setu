"""Phase 1: fetch every verified source for every test harbour and freeze it.

Writes data/snapshots/<harbour>/<source>.json with the raw response, and
data/snapshots/manifest.json recording URL, status, latency and fetched_at for
each call. This is the offline fallback — the system must answer from it alone.

Run:  uv run python scripts/snapshot.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import truststore

# INCOIS serves an incomplete TLS chain; the OS trust store resolves it where certifi does not.
truststore.inject_into_ssl()

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from marine.config import SNAPSHOT_DIR  # noqa: E402
from marine.fixtures import GULF_OF_MANNAR, HARBOURS, KNOWN_PORTS  # noqa: E402
from marine.geo.offshore import offshore_point  # noqa: E402
from marine.sources.base import cache_read, haversine_km  # noqa: E402

# A saved copy only answers for places within 25 km (sources/base.py), so every major fishing
# harbour gets its own. Those get the two forecasts the verdict needs, and nothing else.
PORTS = {
    name.replace(" ", "_"): at
    for name, at in KNOWN_PORTS.items()
    if all(haversine_km(*at, *h) > 10 for h in HARBOURS.values())
}
POINTS = {**HARBOURS, "gulf_of_mannar": GULF_OF_MANNAR, **PORTS}
# The verdict also grades the sea about 30 km out. Without its own copy that place would be
# answered from the harbour's, which is the mistake it exists to avoid.
OFFSHORE_POINTS = {
    f"{name}_offshore": (p.lat, p.lon)
    for name, at in POINTS.items()
    if (p := offshore_point(*at)) is not None
}
FORECASTS = ("open_meteo_marine", "open_meteo_weather")

MARINE_VARS = ",".join(
    [
        "wave_height",
        "wave_period",
        "wave_direction",
        "swell_wave_height",
        "swell_wave_period",
        "swell_wave_direction",
        "wind_wave_height",
        "wind_wave_period",
        "sea_surface_temperature",
        "ocean_current_velocity",
        "ocean_current_direction",
    ]
)
WEATHER_VARS = ",".join(
    [
        "wind_speed_10m",
        "wind_gusts_10m",
        "wind_direction_10m",
        "visibility",
        "precipitation",
        "weather_code",
        "cape",
    ]
)


def griddap(url: str) -> str:
    """Tomcat behind INCOIS rejects literal brackets; ERDDAP griddap needs them percent-encoded."""
    return url.replace("[", "%5B").replace("]", "%5D")


def point_sources(lat: float, lon: float) -> dict[str, str]:
    """Per-harbour request URLs. These are the exact shapes the sources/ modules will use."""
    chl_start = "2026-08-15T12:00:00Z"
    return {
        "open_meteo_marine": (
            "https://marine-api.open-meteo.com/v1/marine"
            f"?latitude={lat}&longitude={lon}&hourly={MARINE_VARS}"
            "&past_days=7&forecast_days=8&timezone=UTC"
        ),
        "open_meteo_weather": (
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}&hourly={WEATHER_VARS}"
            "&wind_speed_unit=kn&past_days=7&forecast_days=8&timezone=UTC&cell_selection=sea"
        ),
        # NOAA VIIRS gap-filled NRT chlorophyll — open fallback for Copernicus BGC.
        "noaa_viirs_chl": griddap(
            "https://coastwatch.noaa.gov/erddap/griddap/noaacwNPPN20VIIRSDINEOFDaily.json"
            f"?chlor_a[({chl_start}):(last)][(0.0)][({lat})][({lon})]"
        ),
        # INCOIS Argo 10-day gridded temperature, surface level, latest field.
        "incois_argo_temp": griddap(
            "https://erddap.incois.gov.in/erddap/griddap/incois_argo_10d_VAM.json"
            f"?TEMP[(last)][(5)][({lat})][({lon})]"  # 1° grid, 5 m top level
        ),
    }


GLOBAL_SOURCES = {
    "incois_pfz_lines": (
        "https://incois.gov.in/geoserver/PFZ_Automation/ows?service=WFS&version=1.1.0"
        "&request=GetFeature&typeName=PFZ_Automation:pfzlines&outputFormat=application/json"
    ),
}


# All places are fetched side by side, but no server is asked for more than this at a time.
PER_HOST = 4
_gates: dict[str, asyncio.Semaphore] = {}


async def fetch(client: httpx.AsyncClient, name: str, url: str, out: Path) -> dict:
    gate = _gates.setdefault(httpx.URL(url).host, asyncio.Semaphore(PER_HOST))
    async with gate:
        return await _fetch(client, name, url, out)


async def _fetch(client: httpx.AsyncClient, name: str, url: str, out: Path) -> dict:
    t0 = time.perf_counter()
    rec: dict = {"source": name, "url": url, "fetched_at": datetime.now(UTC).isoformat()}
    try:
        r = await client.get(url)
        rec["status"] = r.status_code
        rec["latency_ms"] = round((time.perf_counter() - t0) * 1000)
        rec["bytes"] = len(r.content)
        if r.status_code == 200:
            try:
                payload = r.json()
            except ValueError:
                payload = {"_raw_text": r.text[:4000]}
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(payload), encoding="utf-8")
            rec["file"] = str(out.relative_to(SNAPSHOT_DIR.parent.parent))
        else:
            rec["error"] = r.text[:300]
    except Exception as e:  # noqa: BLE001 — we want every failure recorded, not raised
        rec["status"] = None
        rec["latency_ms"] = round((time.perf_counter() - t0) * 1000)
        rec["error"] = f"{type(e).__name__}: {e}"
    flag = "ok " if rec.get("status") == 200 else "ERR"
    where = out.parent.name if out.parent != SNAPSHOT_DIR else "global"
    print(f"  [{flag}] {where:<24} {name:<20} {rec['latency_ms']:>6} ms  {rec.get('error', '')}")
    return rec


def _keep_or_recover(new: dict, old: dict | None, url: str, out: Path) -> dict:
    """A failed refresh must not stamp today's date on yesterday's file.

    1. If the app's own runtime cache holds a copy of this URL that is newer than the old
       snapshot, promote it — real data, with its TRUE fetch time.
    2. Otherwise keep the previous record unchanged (its file is untouched on disk).
    Either way the failed attempt is recorded, so the manifest never hides it.
    """
    if new.get("status") == 200:
        return new
    failed = {"at": new["fetched_at"], "error": new.get("error")}
    cached = cache_read(url)
    old_at = datetime.fromisoformat(old["fetched_at"]) if old and old.get("status") == 200 else None
    if cached and (old_at is None or cached[1] > old_at):
        payload, fetched_at = cached
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload), encoding="utf-8")
        print(f"         recovered from the runtime cache, fetched {fetched_at.isoformat()}")
        return {
            "source": new["source"], "url": url, "fetched_at": fetched_at.isoformat(),
            "status": 200, "file": str(out.relative_to(SNAPSHOT_DIR.parent.parent)),
            "note": "copied from the runtime cache: the live refresh failed",
            "refresh_failed": failed,
        }
    if old and old.get("status") == 200:
        print(f"         kept the previous snapshot from {old['fetched_at']}")
        return {**old, "refresh_failed": failed}
    return new


def _pfz_date(path: Path):
    """Advisory date of a stored PFZ payload, or None."""
    from marine.sources.incois_pfz import parse_zones

    try:
        zones = parse_zones(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    return max((z.advisory_date for z in zones), default=None)


def _keep_newer_advisory(new: dict, old: dict | None, out: Path, backup: bytes | None) -> dict:
    """INCOIS's WFS can answer 200 with an OLDER advisory than the one we hold (2026-11-13: two
    zones dated 2026-09-04, replacing 81 zones dated 2026-10-15). A refresh must never make the
    offline fallback older: put the previous file back and record what was served."""
    if new.get("status") != 200 or backup is None or not old or old.get("status") != 200:
        return new
    served = _pfz_date(out)
    prev = out.with_suffix(".prev")
    prev.write_bytes(backup)
    held = _pfz_date(prev)
    prev.unlink()
    if served is None or held is None or served >= held:
        return new
    out.write_bytes(backup)
    print(f"         served advisory {served} is older than the stored {held}; kept the stored one")
    return {
        **old,
        "refresh_failed": {
            "at": new["fetched_at"],
            "error": f"served an older advisory ({served}) than the stored one ({held})",
        },
    }


async def main() -> None:
    prev_path = SNAPSHOT_DIR / "manifest.json"
    prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else {}
    manifest: dict = {"created_at": datetime.now(UTC).isoformat(), "points": {}, "global": {}}
    # NOAA CoastWatch returns 403 to the default python-httpx User-Agent.
    headers = {"User-Agent": "Mozilla/5.0 SagarSetu/0.1 (marine decision support; research)"}
    async with httpx.AsyncClient(timeout=30, follow_redirects=True, headers=headers) as client:
        for name, url in GLOBAL_SOURCES.items():
            out = SNAPSHOT_DIR / f"{name}.json"
            backup = out.read_bytes() if out.exists() else None
            old = prev.get("global", {}).get(name)
            rec = await fetch(client, name, url, out)
            if name == "incois_pfz_lines":
                rec = _keep_newer_advisory(rec, old, out, backup)
            manifest["global"][name] = _keep_or_recover(rec, old, url, out)

        async def one_place(harbour: str, lat: float, lon: float) -> None:
            manifest["points"][harbour] = {"lat": lat, "lon": lon, "sources": {}}
            urls = point_sources(lat, lon)
            if harbour in OFFSHORE_POINTS or harbour in PORTS:
                urls = {k: urls[k] for k in FORECASTS}
            tasks = [
                fetch(client, name, url, SNAPSHOT_DIR / harbour / f"{name}.json")
                for name, url in urls.items()
            ]
            old_src = prev.get("points", {}).get(harbour, {}).get("sources", {})
            for rec in await asyncio.gather(*tasks):
                name = rec["source"]
                manifest["points"][harbour]["sources"][name] = _keep_or_recover(
                    rec, old_src.get(name), urls[name], SNAPSHOT_DIR / harbour / f"{name}.json"
                )

        await asyncio.gather(
            *(one_place(h, *at) for h, at in {**POINTS, **OFFSHORE_POINTS}.items())
        )
    (SNAPSHOT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"\nwrote {SNAPSHOT_DIR / 'manifest.json'}")


if __name__ == "__main__":
    asyncio.run(main())
