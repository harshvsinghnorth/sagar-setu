import json
from datetime import UTC, datetime

import httpx
import pytest

from marine import net
from marine.agents import llm, reuse
from marine.config import SNAPSHOT_DIR
from marine.sources import base, incois_warnings, metar
from marine.tools import windows


@pytest.fixture(autouse=True)
def _fresh_circuit_breaker():
    """A host marked unreachable by one test must not be skipped in the next."""
    net.reset()
    base._failed_lately.clear()
    base._refused.clear()
    yield
    net.reset()


@pytest.fixture(autouse=True)
def _fresh_models():
    """What one test learned about a model (spent, slow, quick) must not reach the next."""
    for memory in (llm._PARKED, llm._QUICKER, llm._NO_THINKING_CONFIG):
        memory.clear()
    reuse.forget()


@pytest.fixture(autouse=True)
def _frozen_clock(monkeypatch):
    """ "Tomorrow" is the day after the snapshot was taken, whenever the tests are run."""
    manifest = json.loads((SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
    snap_day = datetime.fromisoformat(manifest["created_at"]).astimezone(UTC)
    monkeypatch.setattr(windows, "utcnow", lambda: snap_day)
    monkeypatch.setattr(metar, "_utcnow", lambda: snap_day)
    monkeypatch.setattr(incois_warnings, "_utcnow", lambda: snap_day)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch, tmp_path):
    """No test reaches a real server or reads this machine's cache. A test that needs answers
    puts its own in place (below, or in the test)."""

    def refuse(request):
        raise httpx.ConnectError("no network in tests", request=request)

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(
        base, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    )
    base._inflight.clear()


# -- fixtures: network stub (same as test_tools) ------------------------------------------------


@pytest.fixture
def live_from_snapshot(monkeypatch, tmp_path):
    def handler(request):
        host = request.url.host
        key = {
            "marine-api.open-meteo.com": "open_meteo_marine",
            "api.open-meteo.com": "open_meteo_weather",
            "coastwatch.noaa.gov": "noaa_viirs_chl",
        }.get(host)
        if host == "incois.gov.in":
            return httpx.Response(
                200,
                json=json.loads(
                    (SNAPSHOT_DIR / "incois_pfz_lines.json").read_text(encoding="utf-8")
                ),
            )
        if key is None:
            return httpx.Response(404)
        # Off Kochi the coast is at 76.2 E: a request further west is for the sea 30 km out.
        lon = request.url.params.get("longitude", "")
        at_sea = lon.replace(".", "").isdigit() and float(lon) < 76.1
        point = "kochi_offshore" if at_sea else "kochi"
        return httpx.Response(
            200,
            json=json.loads((SNAPSHOT_DIR / point / f"{key}.json").read_text(encoding="utf-8")),
        )

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(
        base,
        "client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0),
    )
    base._inflight.clear()


@pytest.fixture
def network_down(monkeypatch, tmp_path):
    """Wifi off: every request fails to connect and the cache is empty, so every source
    falls to the frozen snapshot."""

    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(
        base,
        "client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0),
    )
    base._inflight.clear()
