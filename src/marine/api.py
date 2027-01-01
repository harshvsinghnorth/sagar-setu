"""FastAPI + SSE.

POST /ask streams one question: `agent` events as each node finishes, `chunk` events as
the answer is written, then one `result` event with everything the interface renders —
verdict (from the engine, never the prose), the ledger, degradation, PFZ and boundary
geometry, the projected track — then `done`. GET /geo/static serves the simplified EEZ and
IMBL lines once per session. On startup the PFZ advisory and the demo harbours are pre-warmed
so the first question does not pay the cold-fetch cost.

  uv run uvicorn marine.api:app --reload
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager, nullcontext, suppress
from datetime import UTC, datetime
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, field_validator
from shapely.geometry import mapping, shape

from marine import net
from marine.agents.ban_text import ban_title
from marine.agents.conversation import ANSWER_KEPT, Memory
from marine.agents.llm import LLMUnavailable, get_llm
from marine.agents.planner import Intent
from marine.agents.synthesis import RESET, Brief
from marine.config import CACHE_DIR, ROOT, SNAPSHOT_DIR, STATIC_DIR, settings
from marine.fixtures import HARBOURS, KNOWN_PORTS
from marine.geo.boundaries import IMBL_TYPES, load_eez
from marine.geo.offshore import offshore_point
from marine.limits import Limits
from marine.risk.rules import RiskVerdict
from marine.risk.thresholds import TABLE_SOURCE, TABLES, VesselClass
from marine.sources import gdacs, incois_pfz, incois_warnings, metar, relay, sachet
from marine.sources.base import PointQuery
from marine.sources.open_meteo import OpenMeteoMarine, OpenMeteoWeather
from marine.tools import ToolContext
from marine.tools.windows import named_window

log = logging.getLogger("marine.api")


# -- startup: pre-warm -------------------------------------------------------------------------


# A question that comes before the first half of `prewarm` is done waits for it: working on both at
# once on a tenth of a processor made the cyclone check run out of time (2026-12-30).
WAIT_FOR_READY_S = 30.0


async def _fetch_early(name: str, fetch) -> None:
    try:
        await fetch()
        log.info("prewarm: %s ok", name)
    except Exception as ex:  # noqa: BLE001
        log.warning("prewarm: %s failed: %s", name, ex)


async def prewarm(ready: asyncio.Event | None = None) -> None:
    """What every question needs first: the agents, the maps, the official warnings and the fishing
    zones; then `ready` is set. After that the demo harbours' forecasts, so that a demo question
    is warm."""
    await asyncio.to_thread(import_module, "marine.graph")  # LangGraph: half the loading time
    offshore_point(*HARBOURS["kochi"])  # the coastline and the outline of the sea
    # Cyclone list (1-3 s cold, plus storm geometry when one is active) and warnings.
    await asyncio.gather(
        _fetch_early("cyclones", gdacs.fetch_active_storms),
        _fetch_early("warnings", sachet.fetch_lightning_warnings),
        _fetch_early("airports", metar.fetch_airport_reports),
        _fetch_early("sea warnings", incois_warnings.fetch_sea_warnings),
    )
    await _fetch_early("fishing zones", incois_pfz.fetch_pfz)  # 1 MB to read, so on its own
    if ready:
        ready.set()
    s, e = named_window("tomorrow", "morning")
    marine, weather = OpenMeteoMarine(), OpenMeteoWeather()
    for name, (lat, lon) in HARBOURS.items():
        out = offshore_point(lat, lon)
        for at in ((lat, lon), (out.lat, out.lon) if out else None):
            if at is None:
                continue
            q = PointQuery(lat=at[0], lon=at[1], start=s, end=e)
            for src in (marine, weather):
                try:
                    await src.fetch(q)
                except Exception as ex:  # noqa: BLE001
                    log.warning("prewarm: %s %s failed: %s", name, src.name, ex)
    log.info("prewarm: done")


@asynccontextmanager
async def lifespan(app: FastAPI):
    ready = app.state.ready = asyncio.Event()
    task = asyncio.create_task(prewarm(ready))
    task.add_done_callback(lambda _: ready.set())  # even if it failed, nobody waits for ever
    yield
    app.state.ready = None
    task.cancel()


app = FastAPI(title="Sagar Setu", version="0.4.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    # Any local port: if 5173 is taken, Vite moves to 5174 and the page must still work.
    allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
    allow_methods=["*"],
    allow_headers=["*"],
)


# -- models --------------------------------------------------------------------------------------


class AskRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    vessel: VesselClass | None = None
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    speed_kt: float | None = Field(default=None, ge=0, le=40)
    llm: str = "auto"
    # The page can fetch a forecast for us if the weather service refuses this server.
    can_fetch: bool = False
    # The `memory` of the last answer, sent back unchanged. The server keeps no conversations.
    memory: Memory | None = None

    @field_validator("memory", mode="wrap")
    @classmethod
    def _or_start_again(cls, value: Any, read: Any) -> Memory | None:
        """A memory we cannot read (a page left open over an update) must not block the question."""
        try:
            return read(value)
        except ValidationError:
            return None


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


# -- static geometry -------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def static_geo() -> dict:
    """EEZ outline and IMBL lines, simplified to ~1 km so the browser loads ~200 KB, not 3 MB."""
    eez_geom = load_eez().simplify(0.01, preserve_topology=True)  # with Andaman & Nicobar
    b = json.loads((STATIC_DIR / "india_eez_boundaries.geojson").read_text(encoding="utf-8"))
    imbl = []
    for f in b["features"]:
        p = f["properties"]
        if p.get("line_type") not in IMBL_TYPES:
            continue
        g = shape(f["geometry"]).simplify(0.005, preserve_topology=True)
        other = p.get("sovereign2") if p.get("sovereign1") == "India" else p.get("sovereign1")
        imbl.append(
            {
                "type": "Feature",
                "properties": {
                    "name": p["line_name"],
                    "other_state": other,
                    "line_type": p["line_type"],
                },
                "geometry": mapping(g),
            }
        )
    harbours = [
        {
            "type": "Feature",
            "properties": {"name": n.replace("_", " ").title(), "kind": k},
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
        }
        for src, k in ((HARBOURS, "test_harbour"), (KNOWN_PORTS, "port"))
        for n, (lat, lon) in src.items()
    ]
    return {
        "eez": {
            "type": "Feature",
            "properties": {"name": "Indian EEZ"},
            "geometry": mapping(eez_geom),
        },
        "imbl": {"type": "FeatureCollection", "features": imbl},
        "harbours": {"type": "FeatureCollection", "features": harbours},
    }


@lru_cache(maxsize=1)
def static_geo_body() -> bytes:
    """`static_geo` as sent. Simplifying the outline takes half a second of processor time, so it
    is kept on disk; the server's image is built with it already there (Dockerfile)."""
    made, inputs = CACHE_DIR / "geo_static.json", [*STATIC_DIR.glob("*.geojson"), Path(__file__)]
    if made.exists() and made.stat().st_mtime >= max(p.stat().st_mtime for p in inputs):
        return made.read_bytes()
    body = json.dumps(static_geo(), separators=(",", ":")).encode()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    made.write_bytes(body)
    return body


@app.get("/geo/static")
def geo_static() -> Response:
    return Response(
        static_geo_body(),
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


QUESTION_BANK = ROOT / "data" / "question_bank"


@app.get("/question-bank")
def question_bank() -> dict:
    """The fisherman question bank for the demo panel, with each question's result from the
    latest scored run (scripts/run_question_bank.py) attached when one exists."""
    bank = json.loads((QUESTION_BANK / "bank.json").read_text(encoding="utf-8"))
    results = QUESTION_BANK / "results.json"
    if results.exists():
        run = json.loads(results.read_text(encoding="utf-8"))
        status = {
            r["id"]: {"understood": r.get("understood"), "behaved": r.get("behaved")}
            for r in run.get("rows", [])
            if "error" not in r
        }
        for q in bank["questions"]:
            q["last_run"] = status.get(q["id"])
        bank["summary"] = run.get("summary")
    return bank


@app.get("/health")
def health() -> dict:
    try:
        provider = get_llm().name
    except LLMUnavailable:
        provider = "none"
    manifest = SNAPSHOT_DIR / "manifest.json"
    snap = (
        json.loads(manifest.read_text(encoding="utf-8"))["created_at"]
        if manifest.exists()
        else None
    )
    return {
        "ok": True,
        "waking_up": waking_up(),
        "llm": provider,
        "gemini_model": settings.gemini_model,
        # Hosts that failed to connect in the last minute: the interface shows "model
        # unreachable" / "live data unreachable" instead of pretending all is well.
        "unreachable": net.down_hosts(),
        "snapshot_created_at": snap,
        "vessel_classes": [v.value for v in VesselClass],
        "thresholds": {
            v.value: {
                "wave_height_m": [t.wave_height_m.caution, t.wave_height_m.no_go],
                "wind_kt": [t.wind_kt.caution, t.wind_kt.no_go],
                "visibility_km": [t.visibility_km.caution, t.visibility_km.no_go],
                "source": TABLE_SOURCE[v.value],
            }
            for v, t in TABLES.items()
        },
        "time": datetime.now(UTC).isoformat(),
    }


# -- the result payload ----------------------------------------------------------------------------


def _ban_payload(brief: Brief) -> dict | None:
    """The notice beside the verdict. None when the ban was the question: then it is the answer."""
    if not brief.ban_local or brief.intent == Intent.BAN:
        return None
    return {
        "status": brief.ban_status,
        "title": ban_title(brief.language),
        "lines": brief.ban_local,
        "source_url": brief.ban_url,
    }


def _verdict_payload(verdict: RiskVerdict | None, brief: Brief) -> dict:
    """The engine's decision, and what was stale or missing when it was taken. Sent as soon as
    it exists and again with the full result, so the two can never differ."""
    return {
        "verdict": verdict.model_dump() | {"label": verdict.label} if verdict else None,
        "window": brief.window,
        "ban": _ban_payload(brief),
        "degradation": brief.degradation,
        "gaps": brief.gaps,
    }


def _result_payload(state: dict) -> dict:
    plan, ans, verdict = state["plan"], state["answer"], state.get("verdict")
    ctx: ToolContext = state["ctx"]
    geo = state.get("geo")
    ocean = state.get("ocean")
    analytics = state.get("analytics")
    out: dict[str, Any] = {
        "query": state["query"],
        "plan": {
            "source": plan.source,
            "intent": plan.intent,
            "language": plan.language,
            "english_query": plan.english_query,
            "location": plan.location.model_dump() if plan.location else None,
            "day": plan.day_label,
            "part": plan.part,
            "vessel": plan.vessel,
            "heading_deg": plan.heading_deg,
            "speed_kt": plan.speed_kt,
            "model_unavailable": plan.model_unavailable,
            "carried": plan.carried,
        },
        "answer": {
            "text": ans.text,
            "language": ans.language,
            "source": ans.source,
            "verified": ans.verification.ok,
            "unsupported": ans.verification.unsupported,
        },
        **_verdict_payload(verdict, ans.brief),
        "ledger": {
            "observations": [o.model_dump() for o in ctx.ledger.observations],
            "missing": [m.model_dump() for m in ctx.ledger.missing],
            "sources": ctx.ledger.sources(),
            "degraded": ctx.ledger.degraded(),
        },
        "events": state.get("events", []),
        "memory": state["memory"]
        .model_copy(update={"answer": ans.text[:ANSWER_KEPT]})
        .model_dump(mode="json"),
        "map": {},
    }
    m = out["map"]
    if plan.location:
        m["location"] = {
            "lat": plan.location.lat,
            "lon": plan.location.lon,
            "name": plan.location.name,
        }
        out_at_sea = offshore_point(plan.location.lat, plan.location.lon)
        if verdict and verdict.places and out_at_sea:
            m["offshore"] = {
                "lat": out_at_sea.lat,
                "lon": out_at_sea.lon,
                "where": verdict.places[1].where,
                "label": verdict.places[1].label,
            }
    if geo:
        # The zone the route goes to is drawn differently from the rest (see MapView).
        dest_rank = geo.route_pfz_rank if geo.route and geo.route.found else None
        m["pfz"] = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "uid": z.uid,
                        "state": z.state,
                        "advisory_date": z.advisory_date,
                        "distance_km": z.distance_km,
                        "bearing_deg": z.bearing_deg,
                        "compass": z.compass,
                        "rank": i,
                        "destination": i == dest_rank,
                    },
                    "geometry": {
                        "type": "MultiLineString",
                        "coordinates": [[list(pt) for pt in part] for part in z.coordinates],
                    },
                }
                for i, z in enumerate(geo.pfz, 1)
            ],
        }
        m["pfz_bearings"] = [
            {
                "rank": i,
                "to": [z.nearest_lon, z.nearest_lat],
                "distance_km": z.distance_km,
                "bearing_deg": z.bearing_deg,
                "compass": z.compass,
                "state": z.state,
                "destination": i == dest_rank,
            }
            for i, z in enumerate(geo.pfz, 1)
        ]
        if geo.position and geo.position.nearest_imbl:
            n = geo.position.nearest_imbl
            m["nearest_imbl"] = {
                "name": n.name,
                "other_state": n.other_state,
                "distance_km": n.distance_km,
                "bearing_deg": n.bearing_deg,
                "compass": n.compass,
                "closest": [n.closest_lon, n.closest_lat],
                "zone": geo.position.zone,
            }
        if geo.crossing:
            c = geo.crossing
            m["track"] = {
                "points": [[lon, lat] for lat, lon in c.track],
                "crossing": [c.crossing_lon, c.crossing_lat]
                if c.crossing_lat is not None
                else None,
                "boundary": c.boundary,
                "minutes": c.minutes_to_crossing,
                "within_horizon": c.crosses_within_horizon,
            }
        if geo.route:
            r = geo.route
            m["route"] = {
                "found": r.found,
                "reason": r.reason,
                "destination": r.destination,
                "dest": [r.dest_lon, r.dest_lat],
                "points": [[lon, lat] for lat, lon in r.path],
                "distance_km": r.distance_km,
                "eta_min": r.eta_min,
                "min_imbl_km": r.min_imbl_km,
                "direct_crosses_border": r.direct_crosses_border,
                "sea_state_source": r.sea_state_source,
                "dest_rank": geo.route_pfz_rank,
            }
    if ocean:
        m["conditions"] = {
            k: {
                "value": o.value,
                "unit": o.unit,
                "valid_time": o.valid_time.isoformat(),
                "provenance": o.provenance,
            }
            for k, o in ocean.summary.items()
        }
    if analytics and analytics.latest:
        out["analytics"] = {
            "latest": analytics.latest.value,
            "unit": analytics.latest.unit,
            "baseline_mean": analytics.baseline_mean,
            "baseline_sd": analytics.baseline_sd,
            "z_score": analytics.z_score,
            "trend": analytics.trend,
            "interpretation": analytics.interpretation,
        }
    return out


# -- /ask (SSE) ------------------------------------------------------------------------------------


limits = Limits()


def waking_up() -> bool:
    """Has this server just started, without the warnings and fishing zones yet?"""
    ready = getattr(app.state, "ready", None)
    return ready is not None and not ready.is_set()


def visitor(request: Request) -> str:
    """The address a question came from. Behind a host's proxy the first entry is the visitor's;
    it can be forged, which is why the day's total is limited as well."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "?")


@app.post("/ask")
async def ask_endpoint(req: AskRequest, request: Request) -> Response:
    may = limits.ask(visitor(request)) if settings.open_to_all else "ok"
    if may == "too_many":
        return JSONResponse({"detail": "Too many questions. Wait a minute."}, status_code=429)
    if may == "without_model":
        req.llm = "none"
    queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue()

    async def on_chunk(text: str) -> None:
        if text == RESET:
            await queue.put(("reset", {}))
        else:
            await queue.put(("chunk", {"text": text}))

    async def on_event(ev: dict) -> None:
        await queue.put(("agent", ev))

    async def on_fetch(wanted: dict) -> None:
        await queue.put(("fetch", wanted))

    async def on_verdict(verdict: RiskVerdict, brief: Brief) -> None:
        await queue.put(("verdict", _verdict_payload(verdict, brief)))

    overrides = {
        k: v
        for k, v in {
            "vessel": req.vessel,
            "lat": req.lat,
            "lon": req.lon,
            "heading_deg": req.heading_deg,
            "speed_kt": req.speed_kt,
        }.items()
        if v is not None
    }

    async def run() -> None:
        try:
            if waking_up():
                with suppress(TimeoutError):
                    await asyncio.wait_for(app.state.ready.wait(), WAIT_FOR_READY_S)
            from marine.graph import ask_streaming  # already loaded by `prewarm`

            with relay.Relay(on_fetch) if req.can_fetch else nullcontext():
                state = await ask_streaming(
                    req.query,
                    llm=req.llm,
                    ctx=ToolContext(),
                    on_chunk=on_chunk,
                    on_event=on_event,
                    on_verdict=on_verdict,
                    overrides=overrides,
                    before=req.memory,
                )
            await queue.put(("result", _result_payload(state) | {"limited": may != "ok"}))
        except Exception as e:  # noqa: BLE001 — the client must always get a terminal event
            log.exception("ask failed")
            await queue.put(("error", {"message": f"{type(e).__name__}: {e}"}))
        finally:
            await queue.put(None)

    async def gen():
        task = asyncio.create_task(run())
        yield _sse("start", {"query": req.query, "time": datetime.now(UTC).isoformat()})
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield _sse(*item)
            yield _sse("done", {})
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- a forecast from the asker's device (sources/relay.py) ---------------------------------------


@app.post("/relay/{token}/{n}")
async def relay_endpoint(token: str, n: int, request: Request) -> Response:
    question = relay.find(token)
    if question is None:
        return JSONResponse({"detail": "No such open question."}, status_code=404)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > relay.MAX_BYTES:
            return JSONResponse({"detail": "Too large."}, status_code=413)
    try:
        question.deliver(n, bytes(body))
    except ValueError as e:
        log.warning("relay: not used: %s", e)
        return JSONResponse({"detail": "Not the forecast that was asked for."}, status_code=422)
    return Response(status_code=204)


# -- the page -------------------------------------------------------------------------------------

if settings.page_dir:  # last, so that it does not hide the addresses above
    app.mount("/", StaticFiles(directory=settings.page_dir, html=True), name="page")
