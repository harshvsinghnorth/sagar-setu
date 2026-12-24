"""Satellite check: how close was the wave forecast to what a satellite actually measured?

`backtest.py` compares the forecast with the same model's later analysis, so it cannot see an
error the model makes in both. This module uses an independent instrument. Radar altimeters
measure significant wave height directly beneath the satellite, and Copernicus Marine
publishes about ten of them, calibrated, within hours (WAVE_GLO_PHY_SWH_L3_NRT_014_001, free
account).

One case is one PASS: a satellite crossing within RADIUS_KM of a harbour. Its 1 Hz samples
(about 7 km apart) are reduced to their median, and the forecast issued 1, 2 or 3 days earlier
is read at the same place and time. Both heights go through the same wave-height band the risk
engine uses, and `backtest.score` does the counting.

What this does not cover: wind, steepness and visibility; the harbour mouth itself, because an
altimeter cannot measure right against the coast; and mornings specifically, because a
satellite passes when it passes. It tests the wave forecast near the harbour, not the verdict.
"""

from __future__ import annotations

import asyncio
import csv
import math
import random
import statistics
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from marine.config import settings
from marine.eval.backtest import DayCase, Metrics, score
from marine.risk.rules import RiskInputs
from marine.risk.thresholds import TABLES, Band, Level, VesselClass

PRODUCT = "WAVE_GLO_PHY_SWH_L3_NRT_014_001"
DATASET = "cmems_obs-wave_glo_phy-swh_nrt_{sat}-l3_PT1S"
SATELLITES: dict[str, str] = {
    "al": "SARAL/AltiKa (ISRO–CNES)",
    "c2": "CryoSat-2",
    "cfo": "CFOSAT",
    "h2b": "HaiYang-2B",
    "h2c": "HaiYang-2C",
    "j3": "Jason-3",
    "s3a": "Sentinel-3A",
    "s3b": "Sentinel-3B",
    "s6a": "Sentinel-6A",
    "s6b": "Sentinel-6B",
    "swon": "SWOT nadir",
}
LEADS = (0, 1, 2, 3)  # 0 = the model's own analysis, kept for comparison only

RADIUS_KM = 75.0
PASS_GAP = timedelta(minutes=2)  # a pass crosses the circle in about 25 s
MIN_SAMPLES = 3  # fewer than ~20 km of track is too little to average
# Two satellites on the same ground track minutes apart (Sentinel-6A and -6B do this) see the
# same sea. Counting both would count one event twice.
TANDEM_GAP = timedelta(minutes=10)
TANDEM_KM = 50.0

WAVE_BAND = TABLES[VesselClass.TRADITIONAL].wave_height_m


@dataclass(frozen=True)
class Sample:
    time: datetime
    lat: float
    lon: float
    hs: float


@dataclass(frozen=True)
class Pass:
    harbour: str
    satellite: str
    time: datetime
    lat: float
    lon: float
    nearest_km: float
    samples: int
    hs: float  # median of the measured 1 Hz heights, m
    forecast: dict[int, float | None] = field(default_factory=dict)  # lead in days → Hs, m


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def group_passes(
    samples: Iterable[Sample], harbour: str, at: tuple[float, float], satellite: str
) -> list[Pass]:
    """Samples inside the circle, split wherever the satellite was away, one Pass per crossing."""
    near = sorted(
        (s for s in samples if distance_km(*at, s.lat, s.lon) <= RADIUS_KM), key=lambda s: s.time
    )
    groups: list[list[Sample]] = []
    for s in near:
        if groups and s.time - groups[-1][-1].time <= PASS_GAP:
            groups[-1].append(s)
        else:
            groups.append([s])
    return [
        Pass(
            harbour=harbour,
            satellite=satellite,
            time=g[len(g) // 2].time,
            lat=statistics.fmean(s.lat for s in g),
            lon=statistics.fmean(s.lon for s in g),
            nearest_km=min(distance_km(*at, s.lat, s.lon) for s in g),
            samples=len(g),
            hs=statistics.median(s.hs for s in g),
        )
        for g in groups
        if len(g) >= MIN_SAMPLES
    ]


def drop_tandem(passes: Iterable[Pass]) -> list[Pass]:
    """Of satellites flying the same track minutes apart, keep the pass with most samples."""
    kept: list[Pass] = []
    for p in sorted(passes, key=lambda p: (-p.samples, p.time, p.satellite)):
        twin = any(
            k.harbour == p.harbour
            and k.satellite != p.satellite
            and abs(k.time - p.time) <= TANDEM_GAP
            and distance_km(k.lat, k.lon, p.lat, p.lon) <= TANDEM_KM
            for k in kept
        )
        if not twin:
            kept.append(p)
    return sorted(kept, key=lambda p: (p.time, p.harbour))


def interpolate(
    times: Sequence[datetime], values: Sequence[float | None], at: datetime
) -> float | None:
    """Linear in time between the two hours around `at`. None if either is missing: a gap in
    the forecast archive must drop the case, not become a number."""
    for i in range(len(times) - 1):
        if times[i] <= at <= times[i + 1]:
            a, b = values[i], values[i + 1]
            if a is None or b is None:
                return None
            w = (at - times[i]) / (times[i + 1] - times[i])
            return a + (b - a) * w
    return None


def to_cases(passes: Iterable[Pass], lead: int, warn_at: Band = WAVE_BAND) -> list[DayCase]:
    """`warn_at` moves only the forecast side. The truth always uses the engine's own band."""
    out = []
    for p in passes:
        f = p.forecast.get(lead)
        if f is None:
            continue
        out.append(
            DayCase(
                p.harbour,
                p.time.date(),
                lead,
                RiskInputs(wave_height_m=p.hs),
                RiskInputs(wave_height_m=f),
                WAVE_BAND.level(p.hs),
                warn_at.level(f),
                p.hs,
                f,
            )
        )
    return out


def score_lead(passes: Iterable[Pass], lead: int, warn_at: Band = WAVE_BAND) -> Metrics:
    return score(to_cases(passes, lead, warn_at))


def hit_rate_interval(
    cases: Sequence[DayCase], draws: int = 2000, seed: int = 7
) -> tuple[float, float] | None:
    """95 % interval for the DO NOT SAIL hit rate, resampling whole harbour-weeks.

    Rough seas last for days and several satellites see the same swell, so passes are not
    independent. Resampling single passes would make the interval look tighter than it is."""
    weeks: dict[tuple, list[int]] = {}
    for c in cases:
        if c.truth_level >= Level.NO_GO:
            tally = weeks.setdefault((c.harbour, *c.day.isocalendar()[:2]), [0, 0])
            tally[0] += c.forecast_level >= Level.NO_GO
            tally[1] += 1
    if len(weeks) < 2:
        return None
    rng, blocks = random.Random(seed), list(weeks.values())
    rates = []
    for _ in range(draws):
        pick = rng.choices(blocks, k=len(blocks))
        rates.append(sum(h for h, _ in pick) / sum(n for _, n in pick))
    rates.sort()
    return round(rates[int(0.025 * draws)], 3), round(rates[int(0.975 * draws)], 3)


# ---------------------------------------------------------------- fetching


def as_utc(value: object) -> datetime:
    """A timestamp with no zone is UTC, as the product defines it. `astimezone` alone would read
    it in the machine's zone and move every comparison 5½ hours on a laptop set to IST."""
    t = datetime.fromisoformat(str(value))
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def to_samples(df) -> list[Sample]:
    """An empty frame has no columns at all. It means this satellite's track never crosses the
    area, which is an answer, not a failed read."""
    if len(df) == 0:
        return []
    cols = (df["time"], df["latitude"], df["longitude"], df["value"])
    return [
        Sample(as_utc(t), float(la), float(lo), float(v))
        for t, la, lo, v in zip(*cols, strict=True)
        if v == v  # NaN
    ]


def _fetch_one(sat: str, harbour: str, at: tuple[float, float], start: str, end: str) -> list[Pass]:
    import copernicusmarine

    dlat = RADIUS_KM / 111.0
    dlon = dlat / math.cos(math.radians(at[0]))
    try:
        df = copernicusmarine.read_dataframe(
            dataset_id=DATASET.format(sat=sat),
            username=settings.copernicus_username,
            password=settings.copernicus_password,
            variables=["VAVH"],
            minimum_latitude=at[0] - dlat,
            maximum_latitude=at[0] + dlat,
            minimum_longitude=at[1] - dlon,
            maximum_longitude=at[1] + dlon,
            start_datetime=start,
            end_datetime=end,
            disable_progress_bar=True,
        ).reset_index()
    except copernicusmarine.CoordinatesOutOfDatasetBounds:
        return []  # this satellite was not flying, or not published, in the window
    return group_passes(to_samples(df), harbour, at, sat)


def fetch_passes(
    harbours: dict[str, tuple[float, float]], start: str, end: str, workers: int = 10
) -> tuple[list[Pass], list[str]]:
    """Every pass of every satellite, plus a list of what could not be read. A satellite that
    fails is reported, never silently missing from the sample."""
    jobs = [(s, h, at) for s in SATELLITES for h, at in harbours.items()]
    passes: list[Pass] = []
    failures: list[str] = []

    def run(job):
        sat, h, at = job
        for attempt in (1, 2):
            try:
                return _fetch_one(sat, h, at, start, end), None
            except Exception as e:  # noqa: BLE001 — recorded and shown in the report
                err = f"{sat}/{h}: {type(e).__name__}: {str(e)[:120]}"
                if attempt == 2:
                    return [], err
        return [], None

    with ThreadPoolExecutor(workers) as ex:
        for got, err in ex.map(run, jobs):
            passes += got
            if err:
                failures.append(err)
    return drop_tandem(passes), failures


async def add_forecasts(passes: list[Pass], batch: int = 50, per_minute: int = 500) -> list[Pass]:
    """Forecast at each pass's own place and time. Open-Meteo's free tier counts every location
    as a call and allows 600 a minute, so batches are paced below that."""
    names = {n: "wave_height" + (f"_previous_day{n}" if n else "") for n in LEADS}
    out: list[Pass] = []
    async with httpx.AsyncClient(timeout=60) as client:

        async def one(chunk: list[Pass], delay: float) -> list[Pass]:
            await asyncio.sleep(delay)
            params = {
                "latitude": ",".join(f"{p.lat:.3f}" for p in chunk),
                "longitude": ",".join(f"{p.lon:.3f}" for p in chunk),
                "start_date": ",".join(p.time.date().isoformat() for p in chunk),
                "end_date": ",".join(
                    (p.time.date() + timedelta(days=1)).isoformat() for p in chunk
                ),
                "hourly": ",".join(names.values()),
                "timezone": "UTC",
                "cell_selection": "sea",
            }
            for attempt in range(4):
                r = await client.get("https://marine-api.open-meteo.com/v1/marine", params=params)
                if r.status_code != 429:
                    break
                await asyncio.sleep(30 * (attempt + 1))
            r.raise_for_status()
            body = r.json()
            body = body if isinstance(body, list) else [body]
            done = []
            for p, loc in zip(chunk, body, strict=True):
                h = loc["hourly"]
                ts = [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in h["time"]]
                done.append(
                    replace(
                        p, forecast={n: interpolate(ts, h[k], p.time) for n, k in names.items()}
                    )
                )
            return done

        chunks = [passes[i : i + batch] for i in range(0, len(passes), batch)]
        gap = 60.0 * batch / per_minute
        for done in await asyncio.gather(*(one(c, i * gap) for i, c in enumerate(chunks))):
            out += done
    return out


# ---------------------------------------------------------------- storage

FIELDS = ["harbour", "satellite", "time", "lat", "lon", "nearest_km", "samples", "hs"]


def save_passes(passes: Iterable[Pass], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(FIELDS + [f"forecast_day{n}" for n in LEADS])
        for p in passes:
            fc = [p.forecast.get(n) for n in LEADS]
            w.writerow(
                [p.harbour, p.satellite, p.time.isoformat(timespec="seconds")]
                + [round(p.lat, 3), round(p.lon, 3), round(p.nearest_km, 1), p.samples]
                + [round(p.hs, 3)]
                + ["" if f is None else round(f, 3) for f in fc]
            )


def load_passes(path: Path) -> list[Pass]:
    with path.open(encoding="utf-8") as fh:
        return [
            Pass(
                harbour=r["harbour"],
                satellite=r["satellite"],
                time=datetime.fromisoformat(r["time"]),
                lat=float(r["lat"]),
                lon=float(r["lon"]),
                nearest_km=float(r["nearest_km"]),
                samples=int(r["samples"]),
                hs=float(r["hs"]),
                forecast={
                    n: float(v) if (v := r[f"forecast_day{n}"]) != "" else None for n in LEADS
                },
            )
            for r in csv.DictReader(fh)
        ]
