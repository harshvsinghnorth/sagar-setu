# Sagar Setu — Build Log

A running journal of how this project was built: what we did, in what order, why, and
what we learned. Every step gets an entry as it happens. Newest entries at the bottom.

Conventions used in this log:
- **Decision** — a choice we made that shapes later work, with the reason.
- **Finding** — something we learned by testing, not by reading docs.
- **Blocked** — needs something from outside the codebase (a key, an account, a person).

---

**The log has two parts.** Part 1 is semester 1 (Steps 0 to 47, September to December 2026).
Part 2 is semester 2 (Step 48 onwards) and opens with a summary in plain words.

---

# Part 1 · Semester 1

## Day 1 — 2026-09-15

### Step 0 · Read the brief

Read `CLAUDE.md` end to end before touching anything. The five rules that govern every
later decision:

1. The LLM never decides safety — that is deterministic Python in `src/marine/risk/`.
2. Every number shown to the user lives in the evidence ledger first.
3. Cache first, network second, snapshot always available; degrade loudly.
4. Four agents, not nine.
5. Consume INCOIS's PFZ product; never reimplement it.

The build order is strict: **1** prove and freeze the data → **2** tools + risk engine
(no LLM) → **3** planner + LangGraph → **4** map + UI → **5** language + stretch →
**6** harden and rehearse. Each phase de-risks the next, so we do not skip ahead.

### Step 1 · Check the machine

Empty `Sagar Setu` folder. Found Python 3.12.2, Node 22.19, npm 10.9, git 2.47. `uv` was
missing — installed it via `pip install uv` (uv 0.12.14).

### Step 2 · Phase 1: verify every data source live, before writing code

CLAUDE.md says the sources table was read from documentation, not tested, and to verify
each one first. We hit every endpoint with `curl` from this machine and recorded exactly
what came back. Full request shapes and schemas are in `docs/data-sources.md`; the story
of how we got there is here.

**Open-Meteo** (marine + weather) — works first try, no key. Marine returns hourly
wave height/period/direction, swell, wind-waves, SST, currents for 8 days; weather gives
wind (we request knots), gusts, visibility, precipitation, weather code, CAPE.
- *Finding:* the response's lat/lon is the **grid node**, not our query point. Kochi
  snaps to (9.958, 76.208), about 8 km away. That number is exactly the `distance_km`
  the ledger must carry, so we record it rather than hide it.
- *Finding:* current velocity comes in **km/h**, not knots. Must convert.

**INCOIS ERDDAP** (`erddap.incois.gov.in`) — reachable, open, 16 gridded datasets.
- *Finding:* almost all of them are **stale**. Listing `allDatasets` with `maxTime`
  showed ASCAT winds end May 2023, OCM chlorophyll ends 2006, AVHRR SST ends 2011, and
  AMSR2 has a broken time axis (years 1901–1915). Only the Argo 10-day / monthly T-S
  fields are current (to 2026-07-30).
- *Decision:* ERDDAP cannot be the live wave/wind/SST source the brief implies.
  Open-Meteo carries that. Argo becomes a weak SST cross-check (1° grid, ~6 weeks old,
  `null` on coastal cells — the ledger will show all of that). The old datasets may serve
  as a climatology baseline for the Analytics agent later, if at all.

**IMD** (`api.imd.gov.in/api/v1/*`) — every endpoint (`cyclone_track`, `cyclone_cou`,
`nowcast`, `district_warning`, `lightning`, `marine_forecast`) returns
`401 {"error":"API key missing"}`. The public `mausam.imd.gov.in/api/*` variant answers
"Your IP … needs to be whitelisted".
- **Blocked:** we need an IMD API key. Until then there is **no live cyclone-track or
  lightning feed**.
- *Decision:* the risk engine still implements the cyclone and lightning rules with unit
  tests; the ledger reports those variables as "no source available" and the answer says
  so. Open-Meteo `cape` + thunderstorm weather codes (95–99) will be recorded as a
  *convective-risk proxy*, never labelled as lightning.

**INCOIS PFZ** — the page `incois.gov.in/MarineFisheries/PfzAdvisory` is prose only; no
data links. We tried the obvious guessed URLs (all 404), then searched and found the
geoportal at `incois.gov.in/geoportal/MFASPFZ/`. That is a Leaflet app, so we downloaded
its JS (`app.js`, `featureinfo.js`, `jsondata.js`) and read what it fetches.
- *Finding:* it calls an **undocumented GeoServer WFS** on `incois.gov.in/geoserver/`.
  `PFZ_Automation:pfzlines` returns the PFZ zones as GeoJSON MultiLineStrings —
  87 features, 1.1 MB, dated Julian day 257 of 2026 = **14 Sept 2026, yesterday**.
  So it is live. Properties: state, year, julian day, serial, length km.
- *Finding:* the same server has `PFZ_Sectors:sector_new` (14 sector polygons),
  `PFZ_LandingCentres:LandingCenters_29Apr2024` (1223 named landing centres with
  district and sector), and `PFZ_EEZ:indiaeez` (EEZ as lines).
- *Finding:* the landing-centre layer has BEARING / DISTANCE / DEPTH fields that look like
  the PFZ text advisory — but every one of them is stamped **2024-04-27**. They are
  frozen. We must not show them.
- *Decision:* bearing and distance to the nearest PFZ are **computed by us** from the
  live line geometry and the harbour position — ordinary great-circle maths, honest.
- *Finding:* on 2026-09-15 Tamil Nadu, Gujarat and Maharashtra had **no PFZ lines**.
  The system must say "no advisory for your sector today", never invent one.
- *Decision:* the 1223 landing centres become the planner's location resolver ("Vypeen",
  "Fort Kochi" → coordinates + sector) — no geocoding API needed.

**Marine Regions (VLIZ)** — WFS works. Pulled the India EEZ polygon (mrgid 8480, 1.85 MB,
38 s) and all EEZ boundary lines where India is a party (941 KB). The first boundary
feature starts at (79.53 E, 9.10 N): the India–Sri Lanka line through Palk Bay / Gulf of
Mannar — the geofencing test case named in the brief.
- *Decision:* static, slow to fetch → committed to `data/static/`, never fetched at runtime.

**Copernicus Marine** — needs a registered (free) account; the Python toolbox exists.
- **Blocked (optional):** register at marine.copernicus.eu if we want BGC/physics.
- *Decision:* look for an open chlorophyll substitute so nothing depends on it.

**NOAA CoastWatch ERDDAP** — queried `allDatasets` for chlorophyll sets with recent
`maxTime`. `noaacwNPPN20VIIRSDINEOFDaily` (VIIRS SNPP+NOAA-20, gap-filled, daily, ~4 km)
is updated to 2026-09-12. Kochi offshore read 3.29 mg/m³.
- *Finding:* the `pfeg.noaa.gov` host redirects to `coastwatch.noaa.gov`; use the latter.
- *Decision:* this is our chlorophyll source. Copernicus becomes an optional upgrade.

### Step 3 · Scaffold the project

Created the layout from CLAUDE.md (`src/marine/{sources,tools,risk,geo,agents}`,
`data/{static,snapshots,cache}`, `tests`, `scripts`, `docs`, `web`), ran `git init`, and
copied the five static GeoJSON files into `data/static/`.

Wrote:
- `pyproject.toml` — uv-managed, Python ≥ 3.11; httpx, pydantic, pydantic-settings,
  shapely, numpy, xarray, netCDF4, python-dotenv; dev: pytest, pytest-asyncio, ruff.
  Later added `truststore` (see Step 4).
- `.gitignore` (`.venv`, `data/cache/`, `.env`, node_modules), `.env.example` listing every
  key we might use — all optional, the system runs with none of them.
- `src/marine/config.py` — paths + `Settings` (pydantic-settings), including the 2 s
  `fetch_timeout_s` from rule 3.
- `src/marine/fixtures.py` — the five harbours from the brief plus `GULF_OF_MANNAR`
  (9.05 N, 79.10 E), ~15 km from the IMBL.

`uv sync --extra dev` — clean install.

### Step 4 · Snapshot fetcher, and three bugs it found

Wrote `scripts/snapshot.py`: async httpx, fans out per harbour, fetches Open-Meteo
marine + weather (7 days past + 8 forecast), VIIRS chlorophyll since 15 Aug, INCOIS Argo
latest, and the PFZ lines once globally. Saves each raw response under
`data/snapshots/<harbour>/<source>.json` and writes `manifest.json` with URL, HTTP
status, latency and `fetched_at` for every call. Failures are recorded, not raised.

First run: Open-Meteo and PFZ fine; Argo and chlorophyll failed. Diagnosis:
1. **INCOIS TLS** — `CERTIFICATE_VERIFY_FAILED` in Python although curl succeeded. The
   server sends an incomplete chain; certifi cannot complete it, the Windows trust store
   can. *Fix:* `truststore.inject_into_ssl()`. Added `truststore` to deps.
2. **NOAA 403** — httpx got `403 Forbidden` on the redirect target, curl did not. The
   server rejects the default `python-httpx` User-Agent. *Fix:* send a descriptive UA.
3. **INCOIS 400** — after the TLS fix, Tomcat returned 400 because httpx leaves `[ ]`
   literal in the URL while curl percent-encodes them. *Fix:* a `griddap()` helper that
   encodes brackets. Also corrected the Argo query to its real dimension layout
   (`TEMP[(last)][(5)][(lat)][(lon)]` — top level is 5 m, not 0).

Second run: every source green at all six points. Snapshot is 1.6 MB.

Windows note: the cp1252 console chokes on Unicode arrows in print output — run Python
with `PYTHONIOENCODING=utf-8`.

### Step 5 · Document and commit

Wrote `docs/data-sources.md` (the reference: exact URLs, schemas, units, gotchas, and the
IMD/Copernicus blockers) and committed everything as
`Phase 1: verify data sources, freeze static boundaries and a demo snapshot`.

**Phase 1 exit criterion met:** we can demo from `data/snapshots/` with the network off.

### Step 6 · Start this build log

Decided to keep this journal, updated with every step, so the whole timeline of the
project is readable in one place. `docs/data-sources.md` stays the *reference* (what the
endpoints are); this file is the *narrative* (what we did and why).

### State at end of Day 1

| Source | Status |
|---|---|
| Open-Meteo marine + weather | live, primary |
| INCOIS PFZ lines (GeoServer WFS) | live, only PFZ source |
| INCOIS sectors / landing centres, Marine Regions EEZ + IMBL | static, committed |
| NOAA VIIRS chlorophyll | live |
| INCOIS Argo | live but weak (1°, 6 weeks old) |
| IMD | **blocked — API key** |
| Copernicus | **blocked — account (optional)** |
| Bhashini | not yet tested (Phase 5) |

**Open actions for the team:** request an IMD API key; optionally register a Copernicus
Marine account.

**Next:** Phase 2 — `ledger.py` (`Observation`, `EvidenceLedger`), the source chain with
2 s timeouts and snapshot fallback, the typed tool belt, and the deterministic risk engine
with unit tests. Exit criterion: answer "is it safe off Kochi tomorrow" from a Python REPL
with a full ledger in under a second, no LLM involved.

---

## Day 1 (continued) — Phase 2 begins

### Step 7 · The evidence ledger (`src/marine/ledger.py`)

`Observation` exactly as CLAUDE.md specifies, plus three fields the rest of the system
needs: `provenance` (`live` / `cache` / `stale_cache` / `snapshot`), `latency_ms`, and an
`id` (`obs_0001`, …) that the ledger assigns so the verifier can match a citation to a
row. `EvidenceLedger` holds observations and — just as important — `MissingObservation`s:
every variable we tried to get and could not, with the reason. Helpers: `series()`,
`worst()` (the most adverse value in a window, which is what the risk engine wants),
`values()` (the set the verifier checks numeric claims against), `degraded()` and
`sources()` for the "this is cached data" banner.

### Step 8 · The source chain (`src/marine/sources/base.py`)

- *Decision:* every source is a `JsonSource` with two pure methods, `url(query)` and
  `parse(payload, query)`. Everything about *where the bytes came from* lives in the base
  class, so every source degrades identically.
- Two stages, kept deliberately separate: `try_live` (fresh disk cache within TTL, else
  network with the 2 s budget) and `try_fallback` (stale cache of any age, else the
  frozen snapshot). `SourceChain` runs stage one across *all* sources in priority order
  before stage two across any of them — rule 3 says "down the source chain, then to the
  snapshot", and a first draft that let each source reach for its own snapshot before the
  next live source was tried got this wrong. Fixed before it shipped.
- Confidence multipliers by provenance: live 1.0, cache 0.95, stale cache 0.7, snapshot
  0.5, times the source's own base confidence.
- Snapshot lookup picks the nearest snapshot point to the query and says so in the note
  ("kochi snapshot point, 12 km away"). If the snapshot does not cover the requested time
  window, `shift_window` moves to the same hours on the snapshot's last day and the note
  says that too. Loud degradation, never silent.
- Disk cache is `data/cache/<sha1(url)>.json` with `fetched_at`, so staleness is real.

Source modules written against the verified shapes: `open_meteo.py` (marine + weather,
unit conversions km/h→kt and m→km, grid-node offset → `distance_km`), `noaa_chl.py`
(VIIRS chlorophyll, trailing 30 days so one URL serves both baseline and latest),
`incois_erddap.py` (Argo 5 m temperature, base confidence 0.6), `incois_pfz.py` (global
daily fetch, parses Year + Julian day into an advisory date), `imd.py` (reports *why*
cyclone/lightning are missing; activates when a key arrives, but refuses to return data
from an unverified shape).

Live check at Kochi: marine 1.9 s first hit (TLS handshake), 13 ms from cache; weather
1.1 s / 13 ms; chlorophyll 2.6 s / 13 ms; PFZ 3.6 s / 66 ms. Forced offline (host
replaced with `offline.invalid`): 85 ms, 77 observations from the snapshot, confidence
0.5, note explaining it. A window 40 days out came back shifted and labelled.
- *Finding:* the PFZ fetch (1.1 MB) takes ~3.6 s live, over the 2 s budget. It is cached
  for 6 h, so the API must **pre-warm it at startup**. Noted for Phase 3.
- *Finding:* Argo at Kochi returns `null` (coastal cell). The source reports "empty" and
  the chain raises `SourceUnavailable`; it does not borrow a neighbouring cell. Chennai
  gets 29.38 °C from 51 km away, dated 30 July, confidence 0.6 — all visible in the row.

### Step 9 · Geo (`src/marine/geo/`)

`geodesy.py`: haversine, initial bearing, destination point, 16-point compass names, and
`LocalPlane` — an equirectangular projection centred on the query so shapely can do exact
nearest-point and line-crossing maths in kilometres.

`boundaries.py`: loads the Marine Regions lines, keeps only the ones that are a boundary
with another state (`Treaty`, `Median line`, `Court ruling` — 23 segments; "200 NM",
baselines and connection lines excluded). `position_status()` gives a three-way zone and
the nearest IMBL with distance, bearing and the closest point. `predict_crossing()`
projects the heading 12 h ahead, finds the first IMBL or EEZ-edge intersection, and flags
whether it falls inside the 90 min horizon — so the warning comes *before* the crossing.
- *Finding:* every harbour reported "not in the EEZ" because harbours are on land and
  the EEZ polygon starts at the coast. Tried INCOIS's India shapefile layer over WFS —
  **503**, the server was down (the snapshot argument, live). Found Marine Regions'
  `eez_land` union layer instead: one polygon for India + Andaman that classifies every
  test point correctly. Committed as `data/static/india_eez_land_union.geojson`.
- *Decision:* zones are `eez` (at sea, Indian), `land_or_port`, `outside_india`.
- Moved the `GULF_OF_MANNAR` fixture to (9.15 N, 79.40 E), 14.6 km from the Sri Lanka
  line, so an 8 kt boat heading east crosses in ~50 min — inside the horizon.

`pfz.py`: nearest PFZ lines to a point with distance, bearing, compass and the closest
point, capped at 300 km. Kochi: Kerala zone 42 km SW (228°). Veraval: empty list — the
honest answer for a sector with no advisory.

### Step 10 · The risk engine (`src/marine/risk/`) — 40 tests

`thresholds.py`: three vessel classes with separate tables; CLAUDE.md numbers for
traditional craft, progressively looser for motorised and mechanised. Every table is
stamped `CALIBRATION = "provisional"` and the verdict carries that string, so the UI can
say so until someone finds the INCOIS/IMD documents. Steepness bands (Hs/T²: 0.04
caution, 0.06 no-go) were chosen so that 1.4 m at 5 s is flagged as chop while 1.4 m at
10 s is not.

`rules.py`: `evaluate(RiskInputs, VesselClass) → RiskVerdict`. Seven parameters — wave
height, wind (gusts escalate), steepness, visibility, lightning, cyclone, boundary — each
returning its own `ParameterVerdict` with value, thresholds, reason and the ledger ids
that produced it. Then `max()` over levels. **Worst-of wins; there is no averaging code
path to get wrong.**
- *Decision:* a missing wave-height or wind value makes the status `insufficient_data`
  and floors the level at CAUTION. The engine can never say GO without both.
- *Decision:* with no lightning feed (IMD key missing), Open-Meteo thunderstorm codes and
  CAPE ≥ 2000 J/kg act as a *convective proxy* — status `proxy`, never labelled lightning,
  and the gap is still listed. The CLAUDE.md "thunderhead over calm seas" case is a test.
- *Decision:* a predicted boundary crossing inside the horizon, or a position already
  outside Indian waters, is NO_GO. Detention is not a lesser outcome than a swamping.

`tests/test_risk.py` (40) and `tests/test_geo.py` (27): all pass. Engine ≈ 0.1 ms.

### Step 11 · The tool belt (`src/marine/tools/`) — 14 tests

Fifteen typed functions, Pydantic at every boundary, all writing into one per-request
`ToolContext.ledger`:

| Tool | Does |
|---|---|
| `resolve_location` | name → coordinates + INCOIS sector, from the 5 test harbours, 16 curated major ports, and INCOIS's 1223 landing centres; exact, alias, then guarded fuzzy |
| `get_wave_forecast` / `get_wind_forecast` / `get_visibility_forecast` / `get_sea_state` | windowed series through the chains |
| `get_chlorophyll` / `get_argo_temperature` | trailing 30-day VIIRS chl; Argo 5 m cross-check |
| `get_pfz_advisory` | nearest INCOIS PFZ lines with our bearing/distance, as ledger rows |
| `check_position` / `predict_boundary_crossing` | zone + nearest IMBL; projected crossing |
| `assess_sailing_risk` | worst-of over the ledger window → `risk.rules.evaluate` |
| `safety_briefing` | the composite: `fan_out` (4 fetches concurrently) then the verdict |
| `cyclone_status` / `lightning_status` | record the IMD gap in the ledger |
| `named_window` | "tomorrow morning" → IST 05:00–12:00 → UTC, deterministic |

- *Decision:* `safety_briefing` exists so the common question costs one tool call and one
  parallel fan-out, not four sequential LLM round-trips. The planner can still call the
  pieces individually for unusual questions.
- *Decision:* geometry results (PFZ distance, IMBL distance, minutes to crossing) are
  written to the ledger as observations too, so "42 km SW" is citable like any number.
- *Finding:* "Kochi" resolved to the same-named INCOIS landing centre instead of the test
  harbour. Fixed ordering so harbours win a name clash.
- *Finding:* "Rameswaram" fuzzy-matched to "Kameshwaram" and "Kasimedu" to
  "Kottaimedu" — neither real port is in INCOIS's landing-centre layer. Added a curated
  `KNOWN_PORTS` list (Rameswaram, Kasimedu, Malpe, Vizag, Sassoon Dock, …), an alias table
  (Cochin, Madras, Bombay, Vizag, Paradeep, …), and a first-three-letters guard on fuzzy
  matches. Unknown names return `None`, never a guess.
- *Finding:* a fresh cache hit was being reported as "degraded". Now only stale cache and
  snapshot count.
- *Finding:* wind and visibility tools hit the same weather URL; under `asyncio.gather`
  both fired. Added in-flight request de-duplication in `try_live` — one network call,
  both callers await it. Test pins it at 2 requests per briefing, not 4.

`tests/test_tools.py` stubs the network with `httpx.MockTransport`: an `offline` fixture
where every request raises (the chain must answer from the committed snapshot and label
it), and a `live_from_snapshot` fixture that serves snapshot payloads as 200s. No test
touches the internet. 14 tests, including "heading east from the Gulf of Mannar is NO_GO
whatever the sea state".

### Step 12 · Phase 2 exit criterion — met

`scripts/ask.py`: the REPL answer with no LLM anywhere.

```
$ uv run python scripts/ask.py kochi
=== GO === for a traditional craft off Kochi, Wed 16 Sep 05:00–12:00 IST
status: verdict   engine: 0.12 ms   fetch+risk: 368 ms   total: 389 ms
  wave_height  GO   wave_height 1.02 m within limits  [obs_0077]
  wind         GO   wind 5.9 kt within limits         [obs_0013]
  ...
  cyclone      —    missing  no cyclone feed (IMD key missing)
PFZ: advisory 2026-09-14 — #1 KERALA 42.1 km SW (228°)
ledger: 128 observations, 2 missing
```

Cold (network): ≈ 2.2 s. **Warm cache: 389–448 ms, full ledger** — under the one-second
target. Engine itself: ≈ 0.1 ms.

Gulf of Mannar, heading 090 at 8 kt: **DO NOT SAIL — current heading crosses
Sri Lanka - India in 59.3 min**, with the sea itself benign. The predictive geofence
works as a safety parameter, not an afterthought. Open-Meteo returned a 503 during that
run; the chain absorbed it.

All five harbours answered (Veraval: CAUTION on visibility 4.72 km and honestly "no PFZ
near this point"; Chennai / Paradip / Port Blair: CAUTION on the CAPE proxy).

**Open calibration item:** the CAPE ≥ 2000 J/kg convective proxy fired at three Bay of
Bengal harbours on an ordinary September day (2230–3540 J/kg). During the monsoon that
may be every day, and a warning that fires every day is ignored. Needs a real lightning
feed (IMD key) or a climatology-aware threshold; parked, not tuned blind.

Test count: 81 (risk 40, geo 27, tools 14). All green. Committed.

**Next:** Phase 3 — the planner (the only free-form LLM step, emitting a typed task DAG
over these tool names), the four specialists, the LangGraph state machine, and the
synthesis + verifier pass that strips any number not in the ledger.

### Step 13 · GitHub

Renamed the branch `master` → `main`, wrote `README.md` (principles, status table, quick
start, sources, layout), and pushed the six commits to the private repo
`github.com/harshvsinghnorth/sagar-setu`. `gh` is not installed on this machine, so the
repo was created on github.com by hand and pushed over HTTPS with the credentials already
in Windows Git Credential Manager. From here every phase ends with a push.

---

## Day 2 — 2026-09-16

### Step 14 · Budget reality check → model-agnostic LLM layer

Before Phase 3, the cost of the LLM layer came up. It is the **only** paid component in
the design (every data source, the map library, hosting and GitHub are free), and it
should have been called out on Day 0. The user has no budget, so the plan changed:

- *Decision:* the LLM sits behind a thin provider interface (`agents/llm.py`, selected by
  `LLM_PROVIDER` in `.env`). Develop and demo on a **free tier**; Anthropic / Ollama are
  optional alternatives. This is also the better story: the intelligence is in the
  architecture, not the vendor.
- *Finding:* Google's Gemini API free tier works from this machine with no card.
  `gemini-2.5-flash` and older are gone for new keys; the API itself points to
  `gemini-3.6-flash`. Verified live: a Tamil question ("நாளை காலை கடலுக்கு போகலாமா?") came
  back correctly identified, translated, and answered in Tamil, as JSON. **2.6 s with
  reasoning off** (`thinkingBudget: 0`), 4.3 s with default reasoning. `gemini-3.8-flash`
  timed out at 45 s; `3.5-flash-lite` rejects the thinking-off flag. So: `gemini-3.6-flash`,
  thinking off for the planner, streaming for synthesis.
- *Finding:* 2.6 s is above the 600 ms planner budget in CLAUDE.md. Mitigations planned:
  a deterministic fast path for the common question shapes (location + day-part + safety
  → no LLM call needed for the plan), and streaming so the first token of the explanation
  lands early. The budget is a target for the demo, not a reason to pay for a faster model.
- *Incident, caught:* the key was pasted into `.env.example` — a **tracked** file — instead
  of `.env`. It was not yet committed. Moved to `.env` (gitignored, verified), template
  restored. Lesson recorded: say "create a new file called `.env`" explicitly, and check
  `git status` before every commit for anything that looks like a credential.

**Still worth getting, none blocking:** IMD API key (cyclone + lightning parameters go
live), Copernicus account (forecast chlorophyll, better currents), Bhashini keys
(government translation for the language round trip; Gemini is the fallback), and
INCOIS's official small-craft thresholds document (calibration).

### Step 15 · Copernicus Marine verified

Registered a free account (Academic; blue markets: Extremes/Hazards/Safety, Education).
`copernicusmarine` toolbox 2.4.1 installed; login works with username + password from
`.env`. Opened `cmems_mod_glo_bgc-pft_anfc_0.25deg_P1D-m` (chlorophyll, daily, 0.25°) at
Kochi offshore:
- *Finding:* time axis runs **2021-11-01 → 2026-09-25** — a 9-day forecast *and* a
  five-year daily baseline in one dataset. That is exactly what the Analytics & Causal
  agent needs for "is this week's chlorophyll unusual?". NOAA VIIRS stays as the
  no-account fallback behind it in the chain.
- *Finding:* opening the dataset takes ~11 s (lazy remote zarr). Far outside the 2 s
  budget, so Copernicus is **pre-fetched per harbour by a background job** into
  `data/cache/` (and the snapshot), never fetched inside a request. Wiring deferred to
  the Analytics work in Phase 3; the source module will read the cache only.
- Latest values near Kochi: ~1.0–1.1 mg/m³ (VIIRS gave 3.3–4.3 at the coast — different
  grid, different product; the ledger will show both with their distances, and the Ocean
  agent's job is to flag the disagreement, not average it).

**Still open (user working on them):** IMD key (needs a letter from the college — the
form at api.imd.gov.in/public/profile.php is free; questionnaire answers drafted),
Bhashini keys, INCOIS threshold document.

### Step 16 · Phase 3 — the LLM layer, planner, specialists, graph, verifier

**`agents/llm.py` — one interface, four providers.** `complete()` and `stream()`
behind a Protocol; `GeminiLLM` (REST, no SDK; `thinkingBudget: 0` for speed), `OllamaLLM`
(local, offline), `AnthropicLLM` (optional, paid, SDK loaded lazily), and `NoLLM`, which
raises `LLMUnavailable` so every caller has a deterministic fallback. Structured output is
done the portable way — JSON schema in the prompt, pydantic validation on the way out, one
corrective retry — so it behaves identically on every provider. `LLM_PROVIDER=auto` picks
Gemini if a key exists, else Anthropic, else none.

**`agents/planner.py` — the only free-form LLM step, and mostly not an LLM.**
- *Decision:* a **deterministic fast path** handles Latin-script questions in the common
  shapes with no model call: intent by keyword, location by scanning 1–3-word spans
  against the resolver, day/part words, vessel words or "9 m", heading and speed by
  regex. ~50 ms. Every English demo question takes this path, which is how we stay inside
  the 600 ms planner budget on a free tier whose round-trip is ~2.8 s.
- The LLM path (Indic scripts, vague phrasing) does language detection, translation and
  intent extraction in **one** JSON call. Verified live: Tamil → Kochi/safety; Hindi with
  "my boat is 15 metres" → Veraval/motorised (it applied the vessel-class rule itself);
  "write me a poem" → off_topic; "what does a 2 m swell mean" → general_knowledge with a
  short answer; "is it safe tomorrow" → clarify, asking for the harbour in the user's
  language.
- Eight intents: safety, pfz, boundary, conditions, chlorophyll, general_knowledge,
  off_topic, clarify. The task DAG is derived from the intent by `tasks_for` — typed and
  explicit, so parallelism is a property of the plan, not of prompt luck.
- *Finding:* the fast path first mis-filed "what does a 2 metre swell mean" as
  `conditions` → clarify. Fixed: a data intent with no location defers to the model,
  which knows the difference between "explain" and "fetch".
- *Finding:* one planner call took 17 s (free-tier hiccup); the same query then took
  2.9 s twice. Transient; timeout stays 20 s.

**`agents/specialists.py` — three of the four are plain Python.** Ocean & Weather fans
out via the tool belt and summarises worst-of per variable, with a disagreement hook that
names sources rather than averaging them (ready for Copernicus SST/currents). Geospatial
& Boundary does PFZ + position + predictive crossing. Analytics & Causal compares the
latest chlorophyll with a trailing 30-day baseline (z-score, 7-day trend) and names a
*mechanism as a hypothesis* — "consistent with upwelling", "one possible contributor" —
never a cause.

**`graph.py` — LangGraph.** `planner → {ocean_weather, geospatial, analytics} → risk →
synthesis`, with a direct edge to synthesis for clarify / off-topic / knowledge. The
conditional edge returns the list of specialist nodes the DAG needs; they run in the same
superstep, so concurrently. Every node appends a timed event — the API will stream these
as agent progress. A specialist that throws degrades the answer; it never kills it.

**`agents/synthesis.py` — Synthesis & Verify.** `build_brief` packs everything into one
deterministic brief that is *the model's entire world*; the same brief renders the
template answer used with no model. The prompt's rules: verdict first and final; only
numbers from the brief; degradation and gaps must be stated; the user's language; plain
spoken register. `verify()` then scans the draft: every number (Latin or Indic digits)
must match a ledger value, a threshold, a window hour or a count the brief states; dates
and clock times are stripped first. An unsupported number → one corrective retry → else
the template ships. English drafts are also checked for phrases that contradict a DO NOT
SAIL. The verdict badge and the degradation banner in the UI will come from the engine
and the ledger, never from the prose, so prose cannot soften them.
- *Finding:* the verifier flagged dates ("17 Sep", "2026-09-15") as unsupported numbers.
  Fixed by stripping date/time patterns before the scan.
- *Finding:* the model called a fresh cache hit "cached weather data" because the word
  `cache` appeared in the evidence bracket. Fixed: the brief labels provenance as
  `current` / `OLDER CACHED DATA` / `STORED SNAPSHOT`; a fresh cache is current.
- *Decision:* boundary crossing inside the 90 min horizon stays NO_GO; **inside twice the
  horizon is now CAUTION** ("change heading before then"). Trigger: Rameswaram heading 090
  at 8 kt reaches the Sri Lanka line in 94.5 min — a GO by the letter of the horizon, and
  obviously not what a fisherman needs to hear. Test added.
- *Decision:* PFZ search capped at 150 km (was 300). Veraval was being told about
  Maharashtra's zones 237 km away; "no advisory near you today" is the honest answer.

**Tooling finding:** the Bash tool collapses backslash pairs before the shell sees them,
so every `\b` in a regex pushed through a heredoc arrived as a **backspace byte**. Cost an
hour across two files. Rule from now on: code containing backslashes goes through the
Write/Edit tools, never a shell heredoc. A one-off script strips stray `\x08` bytes.

**Phase 3 exit criterion — met.** `scripts/chat.py`:

| Query | Path | Result | Total |
|---|---|---|---|
| "Is it safe to go out from Kochi tomorrow morning?" | fast path | CAUTION (visibility 4.78 km); 10 numbers, all verified | 3.6 s |
| Tamil, Rameswaram, heading 90 at 8 kt, 9 m boat | LLM | CAUTION; crossing in 94.5 min flagged; answer in Tamil, 13 numbers verified | ~8 s |
| Hindi, Veraval, 15 m boat | LLM | CAUTION; answer in Hindi, motorised thresholds, 8 numbers verified | 8.4 s |

Where the time goes on a non-English question: planner ~2.8 s + synthesis ~2.5 s (both
the free model) + live fetch 1.5–2.5 s. English questions skip the planner call. The
2.4 s first-token budget in CLAUDE.md is not met on the free tier for Indic queries;
mitigations for Phase 4: pre-warm the demo harbours' caches in the background (fetch
→ ~30 ms), stream the answer so the first token lands at ~4 s, and show agent progress
events so the wait is legible. Paying for a faster model is not on the table.

`tests/test_agents.py` (22): fast-path intents, DAG shape, verifier (roundings, Indic
digits, dates, contradiction), and the graph end to end with a scripted fake model —
including one that invents "waves 4.7 m, wind 41 kt" and is caught and retried. Total
suite: 104 tests, no network, no model.

**Next:** Phase 4 — `api.py` (FastAPI + SSE streaming of events and answer chunks),
then the React + MapLibre interface: chat, map with PFZ lines / EEZ / IMBL / vessel
position / projected track, and the evidence ledger panel with staleness shown.

---

## Day 3 — 2026-09-18

### Step 17 · Dataset dossier for the project review

Paused Phase 4 to prepare for a review with the supervising professor, whose focus is on
the datasets. Deliverables, all under `docs/`:

- `docs/datasets.md` — the dossier: the idea in one paragraph, the data principle
  (evidence ledger), a catalogue of ten datasets, a card per dataset (publisher, what we
  take, resolution, cadence, access, limits, sample file), a section on datasets
  **evaluated and rejected** with reasons, the data-flow diagram, and three open questions
  to put to the professor (threshold calibration source, coastal chlorophyll product
  choice, IMD access).
- `docs/datasets/*.csv` — 15 extracts of real responses via `scripts/export_datasets.py`:
  Open-Meteo hourly marine + weather for six points (2,160 rows each), the 87 PFZ lines and
  their 42,740 vertices, 1,223 landing centres, 14 sectors, 32 boundary features, VIIRS
  and Argo samples, the fetch manifest, and — pulled live — Copernicus chlorophyll for
  six points (1 Jul → 27 Sep 2026) plus the **five-year daily record at Kochi (1,792
  values)**.
- `docs/datasets/Sagar_Setu_Datasets.xlsx` — 16 sheets: a catalogue plus one sheet per
  extract (`scripts/build_dataset_workbook.py`). No formulas, so it opens identically
  anywhere.
- Two figures (`scripts/plot_datasets.py`): all datasets on one map, and five years of
  chlorophyll off Kochi with the VIIRS coastal pixel overlaid.

- *Finding, from the figure:* the south-west-monsoon upwelling bloom off Kochi recurs
  every June–September in the Copernicus record, and **the 2026 bloom is visibly weaker
  than 2022, 2024 and 2025**. That is the "productivity decline" causal query showing up
  in the data unprompted. Recorded as an observation to test properly in the Analytics
  work, not as a claim.
- *Finding:* VIIRS at the Kochi coastal pixel reads 3–11 mg/m³ while the Copernicus 0.25°
  mean reads ~1 — a 4 km coastal pixel and a 28 km offshore box measure different water.
  The dossier says so and the Ocean agent's disagreement rule (show both, never average)
  now has a concrete case behind it. Raised as a question for the professor.

---

## Day 4 — 2026-09-21/22

### Step 18 · AI practice assignment (side task)

Answered the course's AI practice assignment around Sagar Setu
(`docs/AI_Practice_Assignment_Sagar_Setu.docx`): PEAS table and agent classification
(model-based, goal-based, knowledge-based core — deliberately not utility-based), search
problems in the project, KRR, explainability; plus an A* case study run for real
(`scripts/assignment_q2_astar.py` — admissibility and consistency checked, A* vs UCS vs
greedy; greedy is lured into the S4 trap exactly as the question hints), a CSP
formulation, medical-agent architectures, and Rock-Paper-Scissors.

### Step 19 · Phase 4 — API and interface

**`src/marine/api.py` — FastAPI + SSE.** `POST /ask` streams `agent` events as each node
finishes, `chunk` events as the answer is written, then one `result` with everything the
interface renders (verdict, ledger, degradation, PFZ and boundary geometry, projected
track), then `done`. `GET /geo/static` serves the EEZ outline and IMBL lines simplified to
~1 km (228 KB instead of 3 MB). On startup a background task pre-warms the PFZ advisory
and the five harbours' forecasts so the first demo question is warm.
- The graph got `ask_streaming()` (LangGraph `astream` with `stream_mode="updates"`) so
  node events reach the client before the answer exists, and request-level `overrides`
  (vessel class from the UI selector; GPS position/heading/speed if a device supplies
  them) that fill gaps the question left.

**`web/` — React + Vite + TypeScript + MapLibre.** Free OSM raster tiles, no token.
- Chat column: streamed answer, agent trace with per-node timings, the **verdict badge
  rendered from the engine's result, never parsed from the prose**, reasons, all seven
  parameters with evidence ids, a degradation banner driven by the ledger, vessel-class
  selector (persisted — the brief's "ask once at onboarding").
- Map: EEZ, IMBL (dashed), harbours, PFZ lines with rank/distance/compass labels, bearing
  lines from the harbour to each zone, the projected track and the predicted crossing
  point. Labels are HTML markers rather than symbol layers so no glyph server is needed —
  one less network dependency in a demo.
- Evidence ledger panel: every row with id, value, valid-for time (IST), a **freshness
  chip** (green < 15 min, amber < 2 h, red older / snapshot), source, grid distance and a
  confidence bar; rows the verdict cited are highlighted and listed first; missing
  variables listed with their reason. `show all` expands to the full hourly series.

**Bugs the interface exposed** (all fixed, all with tests):
- *Rule-1 bug:* for a boundary question — no verdict computed — the model's answer began
  "GO." because the prompt said "state the verdict first". Two fixes: a heading question is
  a safety question, so the DAG now runs the ocean fetch and the engine for `boundary`
  intent (Rameswaram heading 090 → CAUTION, "change heading before then"); and the
  verifier rejects verdict words (GO / CAUTION / DO NOT SAIL / safe / unsafe) whenever the
  brief has no verdict. Uppercase-only for the tokens so "go 42 km south-west" still passes.
- *Streaming showed a rejected draft:* the first draft streams to the screen before the
  verifier rejects it. Added a `RESET` sentinel → `reset` SSE event → the UI clears the
  draft before the retry (or the template) streams in.
- *Indic place names:* the Tamil demo question came back from the model as
  `இராமேஸ்வரத்தில்` (Tamil script, locative suffix) instead of "Rameswaram"; the resolver
  could not match it and the system asked "which harbour?". Fixed with a deterministic
  `INDIC_STEMS` table (Tamil / Hindi / Malayalam stems for the known harbours, suffix-
  insensitive) plus a firmer planner instruction. The demo no longer depends on the model
  transliterating correctly.
- *NOAA VIIRS timing out:* it takes 1–3 s, so under the 2 s budget it fell to the snapshot
  on most requests and the banner said "not current". Added a per-source `timeout_s`;
  chlorophyll is not a safety input, so it gets 6 s. Safety inputs keep 2 s.
- CSS: the ledger table forced horizontal page scroll; grid tracks now `minmax(0, 1fr)`.

**Tooling:** the Bash tool's backslash collapse struck again twice (`\b` → backspace,
`\x00` → NUL byte in source). Both caught by tests; both fixed with a byte-level script.
Rule stands: regex and escape sequences go through Write/Edit only.

**Verified in the browser** (Vite dev server + uvicorn `--reload`):
- English Kochi safety question: fast path, CAUTION, verified, 6.2 s.
- English Rameswaram heading 090 at 8 kt: CAUTION with steepness, convective proxy and
  the 94.5 min crossing; track and crossing marker on the map.
- PFZ question at Paradip: "no PFZ advisory near Paradip today" (true for the 21 Sep
  advisory), chlorophyll anomaly z = 1.52 shown; the model's first draft was rejected and
  the retry took 29 s — free-tier variance, hidden by the reset event but noted.
- **Tamil Rameswaram heading question through the UI: CAUTION badge, Tamil answer with
  every number verified, track + crossing on the map, ledger with cited rows first.
  7.9 s.** All five demo items from the brief on one screen.

Suite: 111 tests. Next: Phase 5 — Bhashini when keys arrive (Gemini covers the round
trip today), then the stretch items the user asked for (multi-turn, A* route suggestion,
spoken input), then Phase 6 hardening and the offline rehearsal.

### Step 20 · Evaluation: "how often are we right?"

The professor asked for an accuracy figure — if the system says "do not go out tomorrow",
how often is it right, because a false alarm wastes a fisherman's day. We had no number,
and said so. Then built the harness.

- *Decision:* report a **contingency table, not one accuracy number**, because the two
  errors are not equal: a miss (said go, was rough) is the dangerous one; a false alarm
  (said don't go, was fine) is the wasted day. Hit rate (POD) and false-alarm ratio (FAR)
  are reported separately, plus CSI, accuracy, the full 3×3 confusion matrix, and the
  wave-height error (MAE / RMSE / bias).
- *Finding:* Open-Meteo exposes **the forecast as it was issued 1, 2 and 3 days earlier**
  for every hour (`wave_height_previous_dayN` on the marine API; the previous-runs API for
  wind and gusts), 92 days back. That is exactly the data a backtest needs: the verdict a
  fisherman would have seen the evening before versus the model's final analysis of the
  morning. Visibility has no previous-run archive, so it is held neutral for both series.
- *Finding:* no INCOIS / NIOT buoy or wave-rider feed is publicly reachable (ERDDAP has
  no table datasets beyond Argo; the WRB pages 404). So the truth in this evaluation is
  the model's own analysis, **not the sea** — stated in the report's first paragraph, and
  the numbers are called an upper bound on skill. The harness runs unchanged against buoy
  data if any is obtained (question for the professor).

`src/marine/eval/backtest.py` builds, for every harbour-morning (05:00–12:00 IST) and
each lead, the worst-of inputs from both series, runs the same engine on both, and scores.
`scripts/eval_report.py` writes `docs/evaluation.md`. Results, 92 mornings (22 Jun →
21 Sep 2026, peak south-west monsoon) × 5 harbours = 460 harbour-mornings, traditional
craft:

| lead | DO-NOT-SAIL hit rate / FAR | CAUTION-or-worse hit rate / FAR | 3-way agreement | Hs MAE |
|---|---|---|---|---|
| 1 day | **93.9% / 3.1%** (31 of 33 rough mornings warned; 1 false alarm in 32 warnings) | 90.7% / 3.4% | 93.5% | 0.056 m |
| 2 days | 97.0% / 17.9% | 86.6% / 4.1% | 90.2% | 0.101 m |
| 3 days | 90.9% / 30.2% | 85.2% / 10.2% | 85.0% | 0.121 m |

The two day-ahead misses were graded CAUTION, never GO — the worst-of rule behaving as
designed. Veraval (Gujarat, SW monsoon) is the stress test: a do-not-sail morning one day
in three, hit rate 96%, zero false alarms. Chennai and Port Blair had no do-not-sail
mornings in the period (the Bay's rough season is Oct–Dec). Skill falls with lead mostly
through false alarms — so the interface should treat the day-ahead verdict as the decision
and longer leads as outlook.

**Prospective log started** (`scripts/daily_log.py --log` / `--verify`): each evening the
verdict for the next morning is recorded at all five harbours; the next afternoon the
outcome is scored. These are predictions made before the fact — the strongest evidence a
reviewer can be given — and they accumulate into `docs/evaluation.md` automatically.
First entries 22 Sep: Kochi GO, Chennai GO, Veraval CAUTION (convective proxy), Port Blair
CAUTION (visibility 2.58 km), **Paradip DO NOT SAIL (2.84 m)**. Scheduling instructions
(Windows `schtasks`) are in the script's docstring — the user runs those; I did not
create scheduled tasks on their machine.

Tests: `tests/test_eval.py` pins the contingency arithmetic and the miss / false-alarm
separation. Suite: 115.

**Needs from the user:** ask the professor / department for INCOIS or NIOT buoy data;
run the two `schtasks` commands so the log grows without anyone remembering.

### Step 21 · Architecture submission

A course assignment asked for the project's main proposed architecture, showing the major
components and their interactions. Produced three artefacts, all generated from the real
module layout rather than sketched:

- `scripts/plot_architecture.py` → `docs/architecture/architecture.png` — an eight-layer
  component diagram (client · API · orchestration · decision · tools · geo · data access ·
  sources) with the evidence ledger drawn as a cross-cutting right rail, the LLM provider
  layer and the evaluation harness as side boxes, and **the load-bearing line drawn
  explicitly**: a dashed red rule across the figure separating "models plan and explain"
  above from "ordinary Python fetches and decides" below. Request path downward, result
  path upward, ledger writes as dotted arrows, plus a tool-call lane showing that all data
  access funnels through the tool belt.
- `docs/architecture/request_flow_detailed.png` — the eight steps of one Tamil question with
  measured timings and a per-step badge marking model vs code vs "code · no model".
- `docs/architecture.md` and `docs/Sagar_Setu_Architecture.docx` (2 300 words, 8 tables,
  both figures embedded) — component catalogue per layer, the interaction narrative, the
  `Observation` schema, key design decisions with the alternatives rejected, and the
  non-functional properties.

- *Finding:* DejaVu Sans has no Tamil glyphs, so the Tamil example question rendered as
  boxes. Windows ships Nirmala UI, which covers Tamil and Devanagari; the script now
  locates it via `font_manager` and uses it for Indic strings, falling back silently.
- *Finding:* drawing the diagram surfaced a genuine layout problem in my own first attempt —
  an arrow from the tool belt to the data-access layer ran straight through the
  `geodesy.py` box, and the specialist→tools arrows crossed the risk-engine box. Both were
  rerouted (a lane at x = 67.5 for tool calls, a gap between the geo boxes). Worth noting
  because the exercise of drawing the real dependencies is what exposed them.
- Layout was iterated against the rendered PNG four times — overlapping labels, text
  overflowing boxes, and a heading colliding with a flow lane were each fixed by reading
  the image, not by guessing.

### Step 22 · Rewriting the architecture submission for a non-technical reader

Feedback on Step 21: *"This document needs to be simple. So that it is easy for professor
to understand. Don't make such complex diagrams that nobody will understand or read."*

Fair, and worth recording as a lesson rather than just a fix. The Step 21 diagram was
accurate — eight layers, every module named, real dependency arrows — and that is exactly
what made it unreadable. It was a diagram for someone who already knew the system. The
submission needs a diagram for someone deciding whether the system is sensible.

What changed:

- New `scripts/plot_architecture_simple.py` → `docs/architecture/architecture.png` and
  `flow.png`. Five numbered steps down the page instead of eight layers: understand the
  question → collect the data → decide if it is safe → write the answer → check every
  number. Each box carries an **AI** or **NO AI** badge, so the one thing the reader must
  take away — that no model decides safety — is visible without reading a word of prose.
  The red dashed line survived the redraw, relabelled in plain English: *"Below this line
  there is no AI — only fixed rules."* The evidence ledger stays as a right-hand rail,
  with one solid arrow in and three dotted arrows out.
- The Step 21 figures are kept as `architecture_detailed.png` and
  `request_flow_detailed.png` — still correct, still in the repo, now the appendix rather
  than the submission.
- `docs/architecture.md` cut from 2 300 words and 8 tables to ~900 words and 2 tables; the
  long version preserved verbatim as `docs/architecture-detailed.md` and linked from the
  top of the short one. `docs/Sagar_Setu_Architecture.docx` rebuilt from the same text:
  7 short sections, both simple figures, 0.33 MB (was 0.90 MB).
- Vocabulary pass over the whole document. "Orchestration layer" → "the server".
  "Deterministic risk engine" → "safety rules (no AI)". "Specialist agents fan out in a
  single superstep" → "three collectors run at the same time, not one after another".
  Nothing was softened or made vaguer — the claims are identical, the words are shorter.

- *Finding:* the simple figure needed two rounds of overlap fixes of its own, read back
  off the rendered PNG each time. Titles were overlapping their subtitles (fixed by
  anchoring the title with `va="top"` near the box top and the subtitle at a fixed offset
  below, instead of centring both); the AI badges collided with the titles (moved outside
  the box, to its left); the red line ran through the ledger text (line shortened to stop
  before the rail); and the last line of three subtitles spilled below their boxes (box
  heights now derived from the line count: 7.5 / 9.5 / 12.0).
- *Finding worth keeping:* every diagram in this project has now been debugged by reading
  the rendered image back, never by trusting the layout code. Four iterations on the
  detailed figure, two on the simple one. Matplotlib will happily draw text outside a box.

- *Follow-up:* still too busy. Stripped it again — the question and answer became plain
  captions rather than boxes, the separate "Data sources" box folded into one line inside
  step 2, and the evidence ledger's six lines of explanation cut to two. Five boxes, one
  or two short lines each, one red line. Rule adopted for this figure: anything needing a
  third line of text belongs in the document, not the picture. 0.24 MB, down from 0.90.


### Step 23 · Mid-term review: literature, research gap, synopsis and deck

A mid-term presentation (13 Oct 2026) marked on four criteria: comprehensiveness of the
literature review (10), research gap (5), objective / problem definition (5), proposed
methodology including tools and dataset (5). Fifteen of the twenty-five visible marks sit
in literature and gap — the two things the project had never written down.

- `docs/synopsis.md` → `docs/Sagar_Setu_Synopsis.docx`, ~3,500 words: abstract, problem
  definition, six numbered objectives, an eleven-part literature review, six enumerated
  research gaps, methodology, the backtest results, remaining work and 15 references.
- `docs/Sagar_Setu_MidTerm.pptx`, 10 slides, built by `scripts/build_midterm_deck.js`
  (pptxgenjs, themed, with speaker notes on every slide).

**Every reference was verified against its source** rather than recalled — author lists,
venues, volumes and page numbers fetched from the publisher or repository record. Three
candidate citations were dropped because they could not be confirmed to exist. A fabricated
citation in an academic submission would be worse than a thin bibliography.

- *Finding — the calibration target exists, and we had missed it.* INCOIS publishes
  **Small Vessel Advisory and Forecast Services (SVAS)**, an impact-based advisory giving a
  **Boat Safety Index** for potential vessel-overturning zones ten days ahead. It is
  computed from significant wave height, wave steepness, directional spread and rapid
  wind-sea development, and issued per **beam-width** class (< 4 m, 6 m, 7 m). Three
  consequences: (1) it independently confirms that steepness belongs in our table; (2) we
  are missing directional spread entirely — Open-Meteo does not expose it, Copernicus does;
  (3) our vessel classes key on *length*, but INCOIS keys on *beam*, which is the better
  discriminator for capsizing. Recorded in `src/marine/risk/thresholds.py`. SVAS still
  publishes no numeric thresholds, so `CALIBRATION` stays provisional.
- *Finding:* the closest architectural relative in the literature is ClimSight's XCLIM-AI
  extension, which reports its largest gains in actionability when climate indicators are
  **computed deterministically rather than generated**. That is independent, published
  support for this project's central constraint, arrived at separately.
- *Finding:* no LibreOffice on this machine, so the skill's PDF-render QA path fails.
  PowerPoint COM automation (`$ppt.Presentations.Open(...).Export(dir,"PNG")`) renders with
  the real fonts, which is strictly better QA than LibreOffice substitution. Two defects
  were found that way and fixed: misaligned label/description baselines on the status slide
  (text boxes of differing heights both vertically centring their content), and loose
  vertical gaps on three slides.
- Deck validated clean by the skill's `validate.py`; all ten slides inspected as rendered
  images.

**Needs from the user:** the three asks are now on the closing slide — IMD API key
(institutional letter), INCOIS's numeric small-craft criteria behind the Boat Safety Index,
and INCOIS/NIOT buoy observations to replace model analysis as evaluation truth.

### Step 24 · Presentation script

Spoken script for the 13 Oct mid-term review, generated in two formats from one source so
they cannot drift: `scripts/build_script_doc.js` writes both `docs/presentation-script.md`
and `docs/Sagar_Setu_Presentation_Script.docx`.

Contents: a pre-flight checklist, the four things to land, a slide-by-slide script with
per-slide timings, stage directions and scripted bridge lines, a timing table with explicit
instructions on what to cut if the slot shrinks to eight minutes, twelve anticipated
questions with answers, the three asks, a map of the synopsis, and a table of figures to
know cold.

- Measured 1,559 spoken words — 10.4 to 12.5 minutes depending on pace, against a stated
  13:15 that allows for pauses. The timing claim is checked, not guessed
  (`scratchpad/count_speech.py`).
- The Q&A section answers the uncomfortable questions rather than avoiding them: why not
  let the model decide; is this just an API wrapper; how do you know 93.9 % is real when
  you have no buoy data; and why an ISRO/INCOIS project leans on a European data source.
  That last one is the weakest point in the project's story and the script says so plainly.
- *Note:* the Bash backslash-collapsing problem bit again while counting words with an
  inline regex. Confirms the standing rule — anything containing backslashes goes through
  Write to a file, never a shell heredoc.

### Step 25 · Deck rebuilt around the marking scheme; a citation corrected

Feedback: the Step 23 deck "doesn't cover what we want to cover properly". Correct. It was
a pitch deck — story-led, stat callouts — for a review marked on literature (10), gap (5),
problem/objectives (5) and methodology (5). It gave the 10-mark literature criterion two
narrative slides with no study-by-study survey, put the six gaps only in the synopsis, and
had **no dataset slide** for a supervisor whose focus is datasets.

Rebuilt (`scripts/build_midterm_deck.js`) as 10 slides + references:
problem definition → **three literature-survey tables** (study · contribution · method/data
· finding · *limitation for our problem*) → comparison matrix → **gap → evidence →
objective** table (G1–G6 → O1–O6) → methodology I (steps, technique, AI or not, with the
architecture figure) → **methodology II: dataset table** (9 sources, status incl. the two
that fail) → evaluation and status → references. The red "limitation" column on every
survey row is what makes the gap traceable to the literature instead of asserted.

`scripts/build_script_doc.js` rewritten slide-for-slide to match: 1,330 spoken words
(~10 min) plus table-pointing time; new Q&A on literature selection and on how this differs
from INCOIS SVAS.

- *Correction:* re-reading Pillai & Nair (2010) against its abstract while building the
  survey table showed the synopsis had blended two Kerala studies. The 2010 paper covers
  2006–2010 and reports CPUE higher inside PFZ zones, ~2–6× catch and ~2–7× monetary
  benefit. The claim that benefit decays with delay after the satellite pass belongs to a
  different study and has been removed from `synopsis.md` and the Word build.
- *Not yet done:* visual QA of the rebuilt deck. PowerPoint is running on this machine in
  "Product Activation Failed" mode with the deck open, and in that state COM automation
  refuses to open files (HRESULT 0x80048240). The deck passes `validate.py`. It needs a
  rendered check before presenting — the survey and dataset tables are dense and PowerPoint
  grows rows to fit text.

### Step 26 · Two-page plain-language project brief

`scripts/build_brief_doc.js` → `docs/Sagar_Setu_Project_Brief.docx`, for a non-technical
reader: the idea, why it matters, how it works (and the one rule), what has been done, the
data, the tech stack, future objectives, and honest limitations. 984 words, A4, 10 pt.

- Page count is **estimated** at ~1.6 pages, not measured: Word is also running unactivated
  and refuses COM `Documents.Open` ("This command is not available"). Measure with
  `ComputeStatistics(2)` once Word is closed.

### Step 27 · Literature review rebuilt on eight recent, verified studies

The user supplied a ChatGPT literature review of 20 papers and asked for the synopsis and
deck to be remade around the 7–8 most relevant and recent of them.

**Selection (8 of 20), one or two per system component, half from 2023 or later:**
Kurup et al. 2024 (*Weather*, localised wind forecasts for small-boat fishers) · Sarangi et
al. 2024 (*Environ. Monit. Assess.*, multi-parameter PFZ) · Saka et al. 2021 (*MTSJ*, the
**Thoondil** app run by Tamil Nadu Fisheries) · Anabel et al. 2018 (*CSI Trans. ICT*, Fisher
Friend) · Vincent 2020 (*Maritime Affairs*, Palk Bay / IMBL) · Lewis et al. 2020 (RAG) ·
Niu et al. 2024 (*ACL*, RAGTruth) · Gala et al. 2023 (*TMLR*, IndicTrans2).
INCOIS SVAS and Jolliffe & Stephenson are kept as *methodology* references [9]–[10]; the
threshold calibration and the POD/FAR evaluation depend on them.

**Every one was verified against its DOI record via the Crossref API**, not taken from the
ChatGPT text. Corrections that surfaced:
- Sarangi et al. is vol. 196, issue 1, **article 98** (online Dec 2023), not "pp. 1–14".
- Anabel et al.'s co-authors are S. Velvizhi and D. Suvitha; vol. 6, issue 3–4, pp. 257–267.
- Saka et al. — search engines did not find it; the DOI resolved and Crossref returned the
  title, all 13 authors, pages 50–57, and an abstract describing **Thoondil**, which turns
  out to be the closest operational system to this project.
- Vincent 2020 — not found by search; found via a Crossref bibliographic query (16(2), 71–88).
- Two of ChatGPT's 20 were uncitable as given: "Nair et al. — PFZ advisories, are they
  beneficial" (no year/venue; actually Pillai & Nair 2010, and its fuel/search-time claim is
  not in the abstract) and "Validation of PFZ forecasts from Andaman and Nicobar" (no authors).

**Changes:**
- `synopsis.md` / `build_synopsis_doc.js`: §2 rewritten as seven subsections, each study
  ending in an explicit *limitation for this problem*; new comparison matrix (7 capability
  columns); §3 gaps G1–G6 re-evidenced against the new references, plus a gap → evidence →
  objective table; gap statement softened from "no published system" to **"we found no
  published system"** (the one piece of the ChatGPT advice worth adopting). 12 pages.
- Deck (`build_midterm_deck.js`): 10 slides — the three literature slides became two,
  four studies each; gap matrix, gap → objective table and references rebuilt.
- Script re-synced slide for slide; Q&A gains "How is this different from Thoondil or
  Fisher Friend?" and now argues from RAGTruth rather than the dropped survey.
- Brief: "15 verified papers" → "8 recent, verified studies".

**Rendered QA (PowerPoint and Word finally closed, so COM automation worked again):**
- Brief measured at exactly **2 pages** (`ComputeStatistics`), replacing Step 26's estimate.
- Slide 9: "93.9 %" wrapped, stranding the "%" on its own line. Fixed with a non-breaking
  space and narrower method card; the freed space now holds the 1/2/3-day lead table.
- Slides 3–4: tables left ~1.7 in of dead space; rows now sized to fill, text up to 14 pt.
- Script: 1,285 spoken words, 8.6–10.3 min at speaking pace.
- *Note:* files written through the Write tool store `\uXXXX` escapes as literal
  characters, so string replacements must match the literal glyphs — three Python
  `str.replace` calls silently missed for that reason and were redone with Edit.

### Step 28 · Explaining the non-monotonic hit rate

The day-ahead → 2-day → 3-day hit rates read 93.9 % → 97.0 % → 90.9 %, which looks abnormal
and will be questioned. Recomputed from the contingency counts rather than argued:

| Lead | Warned | Wilson 95 % CI | Warnings | False alarms | CSI |
|---|---|---|---|---|---|
| 1 d | 31 / 33 | 80.4–98.3 % | 32 | 1 | 91.2 % |
| 2 d | 32 / 33 | 84.7–99.5 % | 39 | 7 | 80.0 % |
| 3 d | 30 / 33 | 76.4–96.9 % | 43 | 13 | 65.2 % |

Only 33 of 460 harbour-mornings were do-not-sail, so one morning ≈ 3 points of POD; the
2-day "rise" is one morning, and the intervals overlap almost entirely. The 2-day forecast
bought that extra hit by warning more (39 vs 32 warnings, false alarms 1 → 7). CSI falls
monotonically, tracking wave-height MAE (0.06 → 0.10 → 0.12 m); because the worst parameter
decides, added forecast noise surfaces mostly as false alarms rather than misses.

The numbers were not changed. The presentation was: synopsis §5 and slide 9 now show the
counts (warned of 33, false alarms) and CIs next to the percentages, with a short "reading
the hit rate" note; the script gains a line on slide 9 and a prepared Q&A answer.

- Open-Meteo caps `past_days` at 92, so a larger sample needs the Previous Runs API with
  explicit date ranges — a full year spanning both monsoons would add Bay of Bengal rough
  seasons (Chennai and Port Blair had zero do-not-sail mornings in this window). Noted as
  planned in §5; not started.
- Removed the forced page break before §5 that left page 10 nearly empty.

### Step 29 · The fisherman question bank — and what it found

The supervisor asked for a bank of the questions fishermen actually ask. Built as a test set,
not training data: each entry records the **expected understanding** (type, place, day, time,
boat, language), never a fixed answer — "is it safe tomorrow" has a different right answer
every day, so a model trained on question/answer pairs would memorise stale answers.

- `data/question_bank/bank.json` — 49 questions across all 8 intents, in English, Tamil,
  Hindi and Malayalam, including colloquial, misspelled and code-mixed (romanised Hindi)
  phrasing, plus out-of-scope questions (cricket, phone recharge, fish market price).
- `scripts/run_question_bank.py` — runs each through the full graph, scores understanding
  field by field and the answer's behaviour (verdict where needed, every number verified,
  reply in the asker's language); retries if the model was rate-limited rather than scoring
  a quota error as a misunderstanding. Writes `results.json` and
  `docs/question_bank_results.md`, which doubles as a recorded run for the demo.
- Web: a **Question bank** panel (button in the header) lists all 49 by category with the
  last run's ✓ / ✗ per question; one click asks it. `GET /question-bank` serves it.
- `.claude/launch.json` gains the API server (the page needs both; only the web server was
  configured, which is why "it won't run" — the page loaded with nothing behind it);
  `.vscode/tasks.json` adds a one-click "Sagar Setu: start".

**Result: 49 / 49 understood, 49 / 49 answers behaved** — after the fixes below. The first
pass scored 20 / 24 on the questions it could score, and the misses were all real bugs:

| Question | Bug | Fix |
|---|---|---|
| "I **have** a 15 m boat at Veraval" → *Vashi(Haveli)* | substring match crossed a word boundary ("vash**i have**li"), and the first weak multi-word hit beat the exact "Veraval" later | whole-word substring matching; `_find_location` keeps the best-scoring span, exact match wins |
| "…Mangalore **this afternoon**" → tomorrow | no "this afternoon"; day words matched as substrings ("know" ⊃ "now") | added "this morning/afternoon/evening"; word-boundary matching |
| "which direction should I go … to **find fish**" → safety | "should i go" is a safety keyword, checked first | a find/where/direction…fish pattern is checked before the keyword table |
| "Kal subah Porbandar se boat … hai kya" → English | Latin-script Hindi read as English | ≥ 2 common Hindi words → language hi; kal/aaj/parso/subah/shaam/raat added |
| PFZ and chlorophyll answers with the model down | **the deterministic template failed its own verification**: it prints each observation's grid distance, its age ("0 min ago") and a signed z-score ("-0.62"), none in the allowed set | allowed numbers now include ledger distances and ages, and magnitudes of negative values |
| Tamil "why is the catch falling near Chennai" → general knowledge | planner prompt didn't exclude place-specific "why" questions | prompt: a named place asking what/why needs live data |
| "what does a **2 metre** swell mean" → unverified | the asker's own number counted as invented | for general-knowledge questions only, numbers from the question are allowed; forecasts stay strict (test pins both) |

**Gemini free tier.** The first full run exhausted `gemini-3.6-flash`'s daily quota
(`429 GenerateRequestsPerDayPerProjectPerModel-FreeTier`, retry ≈ 17.6 h), which also
explains every "model unavailable" in the second half. Free-tier quotas are **per model**, so:
- `GeminiLLM` now takes a fallback list (`GEMINI_FALLBACK_MODELS`, default
  `gemini-3.5-flash-lite,gemini-3.1-flash-lite`). A 429 or 503 parks that model for Google's
  `retryDelay` and the request moves on; network errors still fail fast.
- `gemini-3.5-flash-lite` answers `400 INVALID_ARGUMENT` to `thinkingConfig{thinkingBudget:0}`
  (probed: plain 200, json-mode 200, thinking-config 400). The client now learns that per
  model and resends without it.
- All 8 Indian-language questions passed on the lite model.

**Caught by reading the Tamil, not by any check:** the lite model rendered wind speed as
"15.3 நொடிகள்" (seconds) instead of knots. The verifier checks numbers, not units — the
limitation documented in the synopsis. Synthesis rule 8 now pins units and gives the word for
knots in Tamil, Hindi and Malayalam; re-asked live, it wrote "15.3 நாட்".

Tests: 115 → 124 (every bug above has a regression test). `results.json` merges the latest
run of each question; 10 early-run answers are deterministic templates written while the
model was out of quota, and are labelled as such in the report.

### Step 30 · Phase 5 — route optimisation

Bhashini is still blocked on keys, so Phase 5 moved to the next item in the build order:
"route optimisation first (demos best on a map)". A fisherman asks *"what is the best route
from Kochi to the fishing zone?"*; the system routes to the nearest INCOIS zone (or the one
named — "PFZ #2", "second zone"), draws it, and the risk engine grades the whole trip.

**Data first.** Open-Meteo answers a whole grid in one request: 81 points around Palk Bay in
1.6 s (marine) and 1.3 s (weather). Every point gets values — land points snap to the
nearest sea cell — so land and borders must come from our own polygons, not from nulls.
Checked the Palk Bay geometry before relying on it: the IMBL there sits very close to the
Indian coast (8 km east of Rameswaram; the bay's centre at 9.6°N 79.5°E is Sri Lankan
water), and the Indian side of the bay is classed `eez`, so it is navigable.

**`geo/route.py`** (pure, unit-tested): A* over ~2 km cells. Hard constraints: inside India's
EEZ, ≥ 2 km from every IMBL, off land (EEZ + land union, so land near the line is not
mistaken for foreign water). Cost = travel time at speed made good (current along the
heading) × a sea-state penalty that grows with wave height, wind and steepness relative to
the vessel's *caution* thresholds, and more on the bow than astern. Cells at the vessel's
do-not-sail level are avoided when any route avoids them; otherwise the route goes through and
the verdict says so. Path smoothing only takes shortcuts that stay in legal water — a test
samples every 0.5 km of the result. A destination in another state's water is refused.
The case that matters: between two Indian points whose straight line cuts into Sri Lankan
water at the IMBL's corner near 9.67°N 79.38°E, the route bends west, adds 3.2 km, and stays
3.7 km inside.

**Integration.** New intent `route` (route phrases outrank both the find-fish pattern and the
safety keywords; "PFZ #2" / "second zone" → `pfz_index`). The geospatial specialist — which
CLAUDE.md gives A* to — calls `plan_sea_route`, which fetches the grid through the normal
cache → live → stale-cache chain and writes the conditions at every node the route passes as
`route_*` observations. They are kept out of the harbour summary on purpose: the ledger's
`worst()` has no spatial filter, so sharing variable names would have paired the worst wave
with a period from a different node and corrupted the steepness check. Instead
`merge_route_conditions` raises the risk inputs to the route's worst, taking the period from
the same node. Live check: harbour 0.64 m, route 1.04 m — the verdict used 1.04 m.
No grid at all → the harbour forecast is applied to the whole area and the answer says so.
The brief gains route lines (legs as compass + km, time, margin, what the straight line
would have meant) and synthesis rule 9 requires the "not a navigation chart" sentence.
The map draws the route over a dashed straight line, red when that line would cross the IMBL.

**Question bank:** R01–R04 (English, Tamil, Hindi; one asks for zone #2). All pass:
**53 / 53 understood and behaved.**

**Limitations, stated plainly:**
- *Coastline.* Land comes from the Marine Regions EEZ outline, which is coarse at the scale of
  narrow islands and harbour channels. Rameswaram → Gulf of Mannar can slip across the
  Dhanushkodi strip; Kochi's route leaves southward rather than through the port channel.
  A higher-resolution land layer (e.g. Natural Earth 1:10m, public domain) would fix most of
  it — not yet added. Shallow water and sandbanks are not modelled at all.
- *Verifier blind spot, again.* The Tamil route answer wrote "five hours old" as a word
  (ஐந்து); the verifier only reads digits. True here, unchecked in general.
- Current direction is taken as the direction of flow (oceanographic convention) — not yet
  verified against Open-Meteo's documentation; it only affects travel time, not safety.

Tests 131 → 136.

### Step 31 · Saying where each threshold table came from

CLAUDE.md asks for three vessel tables but gives numbers for one. The traditional-craft
limits are the spec's starting values; the motorised and mechanised limits were set in Phase 2
by stepping each limit up for a larger hull (+0.5 m waves, +3–4 kt wind per class) — our
extrapolation, no source. Step 10 recorded that only as "progressively looser", which reads
as more authoritative than it is.

`TABLE_SOURCE` in `risk/thresholds.py` now names the origin of each table, every
`RiskVerdict.calibration` carries it (so the verdict card says "our extrapolation —
unsourced" for a 15 m boat), and `/health` reports it next to the numbers. A parametrised
test pins all three. The 92-day evaluation used only the traditional table, so its figures
are unaffected. Tests 136 → 139.

### Step 32 · Refreshing the offline snapshot — and a dishonest timestamp it exposed

The frozen snapshot (the offline fallback) dated from 2026-09-15. Refreshed for all five
harbours and the Gulf of Mannar: Open-Meteo marine and weather, NOAA chlorophyll and INCOIS
Argo all returned 200.

INCOIS's PFZ WFS did not: a 90 s ReadTimeout, twice. The PFZ file on disk stayed the
September advisory — but the manifest recorded the failed attempt's timestamp as its
`fetched_at`, so offline the system would have labelled a month-old advisory as fetched
today. That is exactly the hidden degradation CLAUDE.md rule 3 forbids.

`scripts/snapshot.py` now handles a failed source in `_keep_or_recover`:
1. if the app's runtime cache holds a newer copy of the same URL, promote it with its **true**
   fetch time and a note ("copied from the runtime cache: the live refresh failed");
2. otherwise keep the previous record untouched;
3. either way, record the failed attempt under `refresh_failed`.

Result: the snapshot's PFZ advisory is now 2026-10-15 (81 zones, Julian day 288), fetched
2026-10-16T04:49Z, with the 2026-10-18 failure recorded beside it.

- *Brittle test found:* `test_no_pfz_near_veraval_in_snapshot_returns_empty_not_a_guess`
  asserted that Gujarat had no advisory on the snapshot day — true in September, false after
  the refresh. Rewritten to build the "nothing in range" case from the data (drop the Gujarat
  zones) instead of assuming a particular day's advisory.

### Step 33 · A real coastline for routes — and the Andaman EEZ that was missing

Route search took "land" from the Marine Regions EEZ outline, which treats narrow islands as
sea: a route from Rameswaram to the Gulf of Mannar cut straight across Rameswaram island and
the Dhanushkodi spit.

- **Land mask:** Natural Earth 1:10m land + minor islands (public domain), clipped to the
  Indian region — `data/static/ne_10m_land_india_region.geojson`, 0.29 MB, loaded by the new
  `geo/land.py`. A grid cell is land if land touches **any part of its 2 km box**, not just
  its centre, so a spit narrower than a cell still blocks. Every smoothed leg is also checked
  against the exact coastline, and `check_line` now samples every 0.1 km.
- **Result:** Rameswaram → Gulf of Mannar PFZ now goes round the east of Dhanushkodi: 81.2 km,
  legs SE / SSW / W, never closer than 5.9 km to the IMBL. The answer says the straight line
  crosses land, which is why it is longer. The straight line is now measured from where the boat
  reaches open water, not from the harbour coordinate.
- **Stated, not invented:** at 1:10m the Pamban channel between Rameswaram island and the
  mainland is closed. We do not draw a passage the data does not show; the no-route reason
  names this limitation.

Testing all five harbours on the new mask found three more problems:

1. **Kochi:** the nearest water to the harbour is the Vembanad backwater, whose mouth is
   narrower than a cell, so the route snapped into a lagoon with no exit. The fix is
   `_snap_pair`: snap the open-sea end first, flood-fill the water connected to it, then
   snap the harbour into *that* water. Kochi now snaps 6.6 km to the open sea.
2. **Rameswaram:** the search window (0.15° pad) was too small to go round the spit. The
   minimum pad is now 0.3°; the forecast grid uses the same box.
3. **Port Blair — an older bug, found by this test:** `india_eez_polygon.geojson` held only
   the mainland EEZ (mrgid 8480). Marine Regions publishes the Andaman & Nicobar EEZ as a
   separate polygon (mrgid 8333). Without it, the sea off Port Blair was classified as
   "land or port", so the geofence never said "inside India's EEZ" there and every route
   failed. Fetched mrgid 8333 (free, no key, 0.36 MB) and appended it; `load_eez()` now
   unions all features.

`_snap` is now vectorised, so Kochi's search fell from about 900 ms to 110 ms.

Tests 140 → 148:
- a Rameswaram leg-by-leg land check;
- Kochi backwater snapping;
- each harbour reaching open sea (four parametrised cases);
- Andaman & Nicobar waters as Indian EEZ (three points).

Bank questions R01–R04 re-run: 4/4 understood and behaved. The bank total is still 53/53.
INCOIS PFZ timed out live during the run, and the answers said they used the stored copy.

*Commit note:* this whole step is in commit `c554538`, which is mislabelled "style: ruff
format". PowerShell 5.1 split the real message at its quote marks, so the first commit failed
and the formatting commit picked up everything that was staged. It was already pushed, so it
was left as it is rather than force-pushing `main`. Commits now take their message from a
file (`git commit -F`).

### Step 34 · Phase 6: the first "wifi off" rehearsal of the whole bank

`scripts/run_question_bank.py --offline` sends every request (data sources and Gemini) to a
dead proxy, and swaps the runtime cache for an empty temp folder, so every source falls to
the frozen snapshot. It writes `data/question_bank/results_offline.json` and
`docs/question_bank_offline.md`, and checks that every verdict answer states it was degraded.

**Result: 20 of 53 questions answered, and all 20 were correct and honest.** Each said
"snapshot" and used the template answer. The other 33 replied "language model unavailable".
Problems found, **not yet fixed**:

1. **Tamil and Hindi have no offline path.** `fast_plan` only handles Latin script, so every
   Tamil and Hindi question needs Gemini. Demo item #4 (a Tamil/Hindi round trip) fails with
   the network down.
   - Fix: Tamil and Hindi keywords and day words in the fast path.
   - Fix: Tamil and Devanagari aliases for the landing centres.
   - Fix: Tamil and Hindi templates for the offline answer, which a native speaker should
     review.
2. **The "model unavailable" message is in English** even for a Tamil question (Q02).
3. **It is slow offline.** On a network that times out rather than refuses, each source waits
   its full timeout (Open-Meteo 2 s, PFZ about 4 s), and Gemini is retried on every question
   (3.7 s). A safety answer took 8.4 s against the 2.4 s budget.
   - Fix: a per-host circuit breaker in `sources/base.py` and `agents/llm.py`. After a
     connection failure, skip that host for about 60 s and go straight to the fallback.
4. General-knowledge and off-topic questions also need the model. Offline, "model
   unavailable" is an acceptable honest answer for them.

### Step 35 · A circuit breaker for a dead network

New `marine/net.py`. After a **connection-level** failure (cannot connect, connect timeout,
proxy refused), that host is skipped for 60 s, and callers go straight to their fallback:
- data sources fall to stale cache, then the snapshot;
- Gemini raises "host unreachable" at once, and the planner and synthesis use their
  deterministic paths.

A slow-but-reachable server (read timeout, HTTP 5xx) does **not** trip it, because that is
per-request trouble rather than "the network is gone". A success clears the host. Both
`sources/base.py` and `agents/llm.py` (complete and stream) use it. A conftest fixture resets
it between tests.

`FORCE_OFFLINE=1` (a setting in `config.py`) refuses every outbound request, as if the wifi
were off, for rehearsals. There is a launch config `api-offline` for it. `/health` now lists
`unreachable` hosts (`["*"]` in forced-offline mode).

Effect on the offline bank: first question 8.4 s (it pays the timeouts once), every later
question ~0.1–0.3 s.

### Step 36 · Tamil, Hindi and Malayalam without the model

**Planner** (`agents/indic.py`). This is the Indic counterpart of the English fast path:
- keyword stems per intent, day/time words, boat words;
- a heading from a compass word or "N டிகிரி / डिग्री", and a speed from "N நாட் / नॉट";
- Indic digits normalised.

When the model is reachable, it still plans Indic questions first: it is more accurate and
gives the English translation. The Indic path is the fallback when the model is down.

Matching is at the **start of a word**. Indic case endings attach to the end, so a prefix
finds இராமேஸ்வரத்தில் from the stem இராமேஸ்வர. A plain substring test was wrong in three
ways the tests now pin:
- रात (night) matched inside गुजरात;
- कल (tomorrow) matched inside निकलना;
- തിര (wave) matched the start of തിരുവനന്തപുരം.

**Harbour names.** `tools/locations.INDIC_NAMES` (about 90 Tamil, Devanagari and Malayalam
spellings) replaces the older 25-entry stem table. Stems are derived automatically, for
example காசிமேடு → காசிமே, so காசிமேட்டில் is found.

**Resolver fixes found while checking that every alias resolves:**
- *Kollam* resolved to a landing centre of that name in **Kozhikode district** (11.45 N), not
  Kollam city (8.88 N). Aliases were applied to the data's own names as well as to the query,
  so no alias could fix it. Exact data names now win over aliases.
- New aliases for everyday names the data spells differently: Alappuzha → AlleppeyBeach,
  Colachel → Kottilpadu, Goa → Panaji (Malim), Thiruvananthapuram → Vizhinjam, Diu,
  Ennore, Malvan, Mandapam, Pamban and others.

**Answers** (`agents/localize.py`). The template answer in ta/hi/ml. Each of the brief's
fixed English line formats is matched and rewritten:
- reasons, conditions, fishing zones, boundary, predicted crossing;
- every route line, chlorophyll lines, degradation notes and gaps.

Numbers are carried across byte for byte, so the verifier treats it exactly like the English
template. An unrecognised line stays in English rather than being paraphrased. Compass
points are written in words with the letters kept, e.g. "மேற்கு-தென்மேற்கு (WSW)". This
template is also used online when the verifier rejects the model's draft twice.

**When the model is needed and unreachable,** the reply is now in the asker's language:
- If the question asks for live data but names no place, it asks which harbour.
- Explanations ("what is a PFZ?", "…என்றால் என்ன?") and small talk get "the model is
  unavailable; this is what I can answer now". Before this fix, they were wrongly asked
  "which harbour?".
- `Plan.model_unavailable` replaces matching on the English message text.

**English fast-path gaps the bank exposed:**
- "take my vallam out", "should my trawler leave" and "greener than usual" now have keywords
  ("take my", "leave", "head out", "greener", "water colour").
- These are general phrasings, added as vocabulary. The bank is still the test set, so the
  new Indic tests use phrasings that are **not** in it.

**⚠ Needs a native speaker.** All Tamil, Hindi and Malayalam phrasing (planner vocabulary
and answer templates) was written for this project and has not been reviewed by a native
speaker. That review is needed before fishermen see it.

**Offline bank: 20/53 → 44/53 answered, all correct; median 5.8 s → 0.14 s.** The 9 left
are general-knowledge and off-topic questions, which need the model. They now say so in the
asker's language.

### Step 37 · A false border alarm on every boundary question from a harbour

Found by reading the offline Tamil answer to B05 ("heading east from Nagapattinam at
10 knots, will I cross the border?"). It said the boat would cross the "India EEZ outer limit
in 0.5 min", and the verdict was **DO NOT SAIL**.

Cause: `predict_crossing` treated every intersection with the EEZ polygon's edge as leaving
India's waters. That edge is also the **coastline**, so stepping off the harbour into the EEZ
counted as crossing its outer limit. It affected **every** heading-and-speed question asked
from a harbour, online too. It did not affect the 92-day evaluation, which uses no heading.

Fix: an EEZ-edge intersection counts only if the water 0.3 km beyond it is outside India's
EEZ-and-land union. Tests:
- leaving Nagapattinam (E), Kochi (W) and Chennai (E) is not a crossing;
- the real 200 nm limit east of Chennai is still found (353 km).

B05 now reports the Sri Lanka line.

### Step 38 · Error states in the interface

Every way a question can fail now ends in exactly one plain-language message. Before, the
page could show a raw browser error, or a turn that silently stopped:
- **Server not running:** "Cannot reach the Sagar Setu server at http://localhost:8000. Start
  it with: uv run uvicorn marine.api:app --port 8000". This shows at once if the page
  already knows the server is down, otherwise when the request fails.
- **HTTP error:** the status code, and where to look.
- **No answer after 60 s:** the request is stopped with a message.
- **Stream cut off mid-answer:** "the answer was cut off … try again".
- **Status line:** the page polls `/health` every 10 s, so it recovers by itself when the
  server comes back (map and question bank load then). It shows green "model: gemini",
  amber "deterministic mode — model unreachable" plus "live data unreachable, using stored
  copy", or red "server not reachable".
- **Answers built without the model** carry a banner. It says the answer was planned and
  written from fixed templates, that the verdict is still the engine's, and that every number
  was still checked.

Verified in the browser: API stopped → red status and the start hint; `api-offline` → amber
status, and the Tamil example answered in Tamil from templates with the banner; API restarted
→ green within 10 s.

### Step 39 · Full bank, online and offline, after Steps 35–38

- **Online (with Gemini): 53/53 understood, 53/53 behaved.**
  - The first full run gave 52/53. The model called P05 ("how far is the fishing zone from
    Rameswaram?") a route question, where the previous run said PFZ. The planner prompt now
    says that asking only how far a zone is, or where it is, is PFZ, not route. A re-run of
    P05, the routes, the border questions and S06 gave 53/53.
  - Answers: 45 written by the model on the first draft; 4 needed the retry, after the
    verifier caught safety words in answers that had no verdict; 1 template fallback;
    3 clarifications.
- **Offline (dead proxy, empty cache): 44/53 answered, all correct, median 0.15 s.** B05 now
  reports the Sri Lanka line 149.8 km away (485 min, beyond the horizon) instead of the false
  0.5 min EEZ crossing.
- **Demo script:** `docs/demo-script.md`, and `docs/Sagar_Setu_Demo_Script.docx` built by
  `scripts/build_demo_doc.js` from the same file. It covers setup, seven one-click steps, what
  to do when something fails, likely questions with honest answers, and the numbers to
  remember.
- Tests 153 → 194.

### Step 40 · Can we check cyclones and lightning without the IMD key? (2026-11-04, tested, not built)

Read-only tests of free sources; no project code changed. Details are in `docs/data-sources.md`.

**Cyclones: yes.** GDACS needs no key and publishes a forecast cone and wind-field polygons for
each advisory, and it keeps past advisories. Replay of the 4 north Indian Ocean storms it lists
since mid-2025 (Murasu, Arnab, One, Ditwah) against 10 harbours (40 harbour-storm pairs):
- 9 pairs affected and warned, 0 affected and missed, 5 warned but not affected (all Ditwah's
  early cone), 26 neither.
- First warning came 24–78 h before closest approach.
- Testing the cone alone is not enough: harbours close to a track were outside it, so the
  wind field must be tested too. A first pass with cone only missed these.
- **Not an independent score.** "Affected" means inside the ≥ 60 km/h wind field in GDACS's own
  last advisory, which can include forecast points. Four storms, all Bay of Bengal. The storms'
  data comes from JTWC (US Navy), not IMD, which is the official centre for this basin. The
  harbour list was hand-picked.
- A first attempt gave wrong lead times: the line features' `polygondate` is the advisory's
  date. Real times are in the `Point_Polygon_Point` labels.

**Lightning: only partly.** SACHET (NDMA) needs no key and carries official lightning warnings
from IMD offices and state authorities, but:
- 40 sampled alerts were valid for 1–3.1 h (median 3 h), so they cannot help a question about
  tomorrow morning;
- areas are land districts and mandals; the CAP files have no polygon (the API gives a centre
  and an area), and no marine-worded alert was in the 100 items checked;
- it reports warnings, not strikes, so the spec's "strike within 50 km" still cannot be computed.

**Finding about what we ship today.** At about 10:00 IST on 2026-11-04, our lightning proxy
(thunderstorm weather code, or CAPE ≥ 2000 J/kg) showed no signal in **any of the 10** areas under
an official lightning or thunderstorm warning. One morning, clustered areas, and the warnings are
forecasts rather than confirmed strikes, but it means a proxy "no signal" is weak evidence.

Ruled out: Open-Meteo `lightning_potential` (all 48 hours empty at Kochi); Blitzortung (forum
posts say raw data is restricted and not for storm warnings). WWLLN access appears to be
controlled and paid; current terms were not found.

### Step 41 · Cyclone and lightning-warning checks, built (2026-11-12 to 13)

Decision (2026-11-12): the IMD key is not coming, so these two free feeds are the cyclone and
lightning sources for the project, not a stop-gap.

**New code**
- `sources/gdacs.py`: active storms in the north Indian Ocean and their latest advisory: cone,
  ≥ 60 km/h wind areas per forecast time, and timed track. If the newest advisory has no
  geometry yet, the previous one is used. A storm with no usable forecast is listed as
  unresolved, and the check is then reported as incomplete.
- `sources/sachet.py`: lightning and thunderstorm warnings in force (rain-only alerts dropped).
- `geo/hazards.py` (pure): `cyclone_threat` (inside cone or wind area, arrival time, closest
  approach, "already passed") and `nearest_lightning_warning` (circle of the stated area, or
  the alert names the harbour's district).
- `tools/hazards.py`: `check_hazards` runs both feeds concurrently with the forecast fetches and
  writes every result to the ledger: `active_cyclones` / `lightning_warnings_in_force` (proof
  that the check was made), `cyclone_cone_hours`, `cyclone_track_distance_km`,
  `lightning_warning_distance_km`.
- **Neither feed is ever served from the snapshot or from an old cache** (6 h for cyclones,
  45 min for warnings). An old "no cyclone" is not evidence, so offline these checks are reported
  as not made.
- Risk engine: cyclone hours use the specification's bands (≤ 48 h no-go, ≤ 120 h caution).
  Lightning warning: covers the harbour → no-go; within 50 km → caution. This is **our own rule**
  (the spec's 50 km band is written for observed strikes; a warning is a forecast placed only
  approximately, so it applies one level lower), marked as such in `thresholds.py`. An official
  warning outranks the weather-model proxy; beyond 50 km the proxy still decides.
- Answers: "cyclone check" and "lightning check" lines in the brief, the English template, the
  model's instructions (rule 9) and the Tamil, Hindi and Malayalam templates. "Not checked"
  now reads "lightning strike locations" rather than a variable name. Ledger labels in the
  interface. Both feeds are pre-warmed at server start.

**A rule tried and rejected.** I widened the storm's wind area by the mariner's "1-2-3" track
error allowance (≈ 185 km per 24 h of lead). Replayed through the real code over the 4 storms
(Murasu, Arnab, One, Ditwah) and 10 harbours, it caught no extra affected harbour and raised
false DO NOT SAILs from 1 to 12, including Kochi, 495 km from a 65 km/h depression. Reverted.
The citation for the rule was also not checked (search unavailable at the time).

**Replay of the shipped rule** (each advisory treated as the latest when a fisherman asks; "hit"
= inside the ≥ 60 km/h area in GDACS's own last advisory, so not an independent truth):
- 9 harbour-storm pairs hit: all 9 got DO NOT SAIL, 24–82 h before closest approach. 0 missed.
- 31 not hit: 1 DO NOT SAIL (Chennai, Ditwah passed 94 km away), 4 CAUTION only (Ditwah's early
  cone), 26 nothing.

**Found while testing**
- A bulk edit to the lightning reason had silently not applied (PowerShell `Replace` and CRLF
  line endings); a new test caught it. Bulk edits are now checked for a match count.
- **INCOIS's fishing-zone feed served stale data on 2026-11-13:** HTTP 200 with 2 zones dated
  2026-09-04. The snapshot refresh replaced our 81-zone 2026-10-15 advisory with it and 7 tests
  failed. `scripts/snapshot.py` now keeps the stored advisory when the served one is older and
  records why (`refresh_failed`). Live answers now flag any advisory more than 3 days old ("Data
  note: incois/pfz: advisory dated 2026-09-04 is 70 days old"), in all four languages.
- Snapshot refreshed 2026-11-13 for every harbour (the 2026-10-18 copy no longer covered
  "tomorrow", so offline answers had lost waves and wind).

Tests 194 → 220 (`tests/test_hazards.py`, fixtures in `tests/fixtures/` trimmed from the real
2026-11-04 responses). Offline bank: 44/53, all correct.

### Step 42 · Final project report (2026-11-17)

`docs/report/Sagar_Setu_Project_Report.docx` (+ `.pdf`), 27 pages, modelled on the department's
sample report. Structure:
- contents page with page numbers;
- introduction (problem, objective, motivation, significance, challenges, novelty);
- literature review [1]–[8] with a comparison table;
- methodology: route planning as a state-space search, the verdict and route legality as a CSP,
  and the Rameswaram → Gulf of Mannar grid as a worked CSP instance; system architecture;
- implementation (six techniques);
- results (verdict verification, cyclone replay, question bank, speed, screens, tests);
- discussion, conclusion and future work, and 16 references.

How it is built (all reproducible):
- `scripts/report_screenshots.py` takes full-resolution screenshots of the running app,
  driving the Edge that ships with Windows through Playwright (`uv run --with playwright`;
  no browser download).
- `scripts/report_figures.py` draws the verification, cyclone-replay and grid-instance figures.
- `scripts/build_report.js` builds the .docx.
- `scripts/report_toc_pages.ps1` renders it in Word, records each heading's page for the
  contents page, and exports the PDF. It runs twice; the second pass confirmed the numbers
  are stable.

Found along the way:
- **INCOIS is publishing again** (17 Nov advisory). Bank re-run of the route and PFZ
  questions: 53/53 understood, 51/53 behaved. The two misses are Chennai and Rameswaram
  routes, whose coasts had no zone within 150 km in that day's advisory.
- **A live cyclone was in the check:** Akvan-26 was active, and answers reported its forecast
  track 1,110 km from Kochi, outside the cone and wind area.
- **Word COM left hidden WINWORD processes** holding the .docx open. The script now closes the
  document and releases every COM object, which was verified to leave no new process.
  Stopping the earlier strays was refused by the permission check, so the report is built
  under `docs/report/`. The first-pass drafts in `docs/` are stale and can be deleted once
  Word is closed.
- The architecture figure's data sources now include GDACS and NDMA.

### Step 43 · The map never drew anything, and PFZ questions never used A* (2026-12-05)

Two problems, reported as one: *"when I ask for the shortest PFZ we don't highlight it or show
the path — so what is the point of all the h\* stuff?"*

**1. No GeoJSON layer had ever rendered in the dev server.** The maps showed only the raster
base map and the HTML labels: no fishing zones, no routes, no EEZ or IMBL lines, no projected
track. Diagnosis: `queryRenderedFeatures` returned 0 for every vector layer while the sources
held data, and `isSourceLoaded` was false for all of them — including a freshly added test
source, so it was not our data. MapLibre parses GeoJSON in a worker loaded with
`new URL('./maplibre-gl-worker.mjs', import.meta.url)`; Vite's dependency pre-bundling
rewrites the import but does not emit that file, so it 404s at
`/node_modules/.vite/deps/maplibre-gl-worker.mjs` and every source stays unparsed —
**silently, with nothing in the console**. Fixed with `optimizeDeps: { exclude: ['maplibre-gl'] }`
in `web/vite.config.ts`. The production build was checked separately and was never affected.

This is why every map in the report and the demo looked bare. All the report screenshots were
regenerated.

**2. A fishing-zone question now routes to the zone.** The A* search only ran for an explicit
route question, so the one question a fisherman actually asks — *where are the fish* — got a
bearing and no path. `geospatial()` now runs the same search for PFZ intent (to the nearest
zone, or a named one), `GeoFinding.route_pfz_rank` records which zone it chose, and the planner
reads "PFZ #2" / "shortest" / "nearest" for PFZ questions as it already did for routes.

**3. The destination zone is highlighted.** The API marks the routed zone `destination: true`;
the map draws it thick and dark (8 px) and the others pale (3.5 px, 55 % opacity), drops the
redundant dashed bearing to it, and labels it with the route distance and time.

Two regressions this caused, both found by checking the answer rather than the tests:
- **Synthesis slowed from 2 s to 13.6 s** and fell back to templates, because the full route
  brief (legs, straight-line comparison) doubled the brief. `_route_brief(compact=True)` for
  PFZ intent keeps the distance, time, margin and caveats and drops the rest — the map shows
  the shape. Back to ~1.9 s via the model.
- **The model invented a data-gap sentence** ("we could not check wind, waves, currents…")
  when the brief had no gaps at all, and later blamed the wrong source for a stored copy.
  Both were prompt faults: rule 3 now forbids naming anything the brief does not list and maps
  each source id to the data it means.

Verified in the browser: zones, route, EEZ, IMBL and track all draw; the Rameswaram border
question shows the Palk Bay boundary and the crossing point for the first time. Bank:
**53/53 understood, 53/53 behaved.** Tests 221 → 223.

*Note:* `scripts/report_toc_pages.ps1` left Word holding the report file open, so the last
caption fix could not be written. The fix is in `scripts/build_report.js`; rebuild it once
Word is closed.

### Step 44 · Lightning: say what we check, not what we lack (2026-12-06)

Every answer carried "not checked: lightning strike locations". That read as a hole in the
project when it is not one: lightning **is** checked, against official warnings, which is this
project's lightning source. The line implied the opposite.

- The unconditional `lightning_strikes` gap is gone from `tools/hazards.py`. A real failure —
  SACHET unreachable — is still recorded as `lightning_warnings` and still reported loudly.
  The distinction now held: a **runtime failure** is reported in the answer; a **property of
  the source** (warnings are district-level forecasts, not observed strikes) belongs in
  `docs/data-sources.md` and the report, not on every reply.
- **Latent bug fixed.** `inputs_from_ledger` set `lightning_data_available=imd.available()`,
  i.e. from whether a key sits in `.env`. With a key present the engine took the "real strike
  feed" branch, found nothing (nothing ever calls `imd.fetch_lightning`), and reported
  lightning as *missing* — so adding the key would have silently switched off the official-
  warning rule and the thunderstorm proxy, making lightning safety worse. It now switches on
  the presence of actual `lightning_distance_km` observations, so a strike feed is used when
  one exists and never before. A test pins this.
- `marine.sources.imd` is now referenced by no code at all. The module is left in place as the
  record of the verified 401, and can be deleted whenever.
- Wording: GDACS is described as the project's cyclone source rather than "interim while the
  IMD key is unavailable"; the demo script and the report's future-work line say the same.
- Report screenshots regenerated: they now read "0 missing".

Verified live: SACHET answered in 19 ms with one warning in force (Jammu & Kashmir SDMA). A
Kochi safety question grades all seven parameters with lightning as
`proxy/GO — no official lightning warning near this area for the window` and no gaps at all.
Tests 223 → 224.

### Step 45 · The walkthrough document for the final presentation (2026-12-06)

`docs/VIVA_WALKTHROUGH.md` — the whole project in one place for the external panel: the
module map with the dependency direction, a **live traced** pipeline for a safety question
and a route question (real timings taken today, not a diagram), where every number comes
from, a feature-to-file table for "which code does this?", the evaluation numbers, and the
likely questions with answers.

Two things it records that were not written down anywhere before:

- **The stack is layered with one-way dependencies**: web → api → graph → agents → tools →
  {risk, geo} → sources → ledger. `risk/` imports nothing but its own thresholds and does not
  know the network exists. That is the answer to "is it all tangled together" and the reason
  the verdict is testable.
- **Why the route distance can read lower than the PFZ bearing distance** (34.8 km vs
  40.1 km at Kochi): the bearing is measured from the harbour coordinate, which is inside the
  backwaters; the route starts at the nearest navigable cell that connects to open water, and
  both route and straight-line figures are quoted from there.

Trace recorded: safety question 1 318 ms end to end deterministic (planner 44 ms, fan-out
793 ms, engine 0.086 ms, template 1 ms), 133 observations, 0 missing, all 7 parameters graded
GO. Route question 311 ms warm, A* search 114 ms over a ~2 km grid, 145 observations.

### Step 46 · Markdown → PDF with no paid tool (2026-12-06)

`scripts/md_to_pdf.py`: renders any markdown file to a real PDF — selectable text, A4, page
numbers — by driving the Microsoft Edge that ships with Windows headless through Playwright
and calling its print function. No LaTeX, no Word, no paid converter, and nothing to install
beyond what the screenshot script already uses.

    uv run --with playwright --with markdown python scripts/md_to_pdf.py docs/VIVA_WALKTHROUGH.md

Print CSS tuned for paper: table headers repeat across page breaks, rows and code blocks are
never split, and headings do not strand at the foot of a page. Code is set at 7.4 pt so the
widest block in the walkthrough — the 103-character module map — stays on one line at A4
width rather than wrapping.

Also fixed two lists in `VIVA_WALKTHROUGH.md` that lacked the blank line python-markdown
needs before a list, so they had been rendering as one run-on paragraph.

Output: `docs/VIVA_WALKTHROUGH.pdf`, 14 pages.

### Step 47 · Four-way split of the presentation (2026-12-06)

`docs/TEAM_SPLIT.md` (+ PDF). The project divided among four people by **layer**, not by file
count, so each person owns a slice they can defend end to end without handing off mid-answer:

- **A · Data & Evidence** — `sources/`, `net.py`, `ledger.py`, `api.py`, the snapshot.
- **B · Safety & Hazards** — `risk/`, `geo/hazards.py`, the GDACS and SACHET feeds, `eval/`.
  B owns the hazard feeds *and* the rules that read them, so the "how do you do cyclones
  without IMD" question has exactly one owner.
- **C · Geospatial & Routing** — all of `geo/`, the spatial and route tools, `MapView.tsx`.
- **D · Agents & Language** — `agents/`, `graph.py`, the question bank, the interface.

Each section carries a one-sentence pitch, the files, a killer fact, the demo slots, and the
three questions that person must answer cold. Plus a minute-by-minute running order and a
what-to-say-if-it-breaks table keyed to who speaks.

Test counts land at 23 / 54 / 32 / 48. Left uneven and flagged in the document rather than
massaged: A's layer is network I/O, exercised through the tools rather than directly.

---

# Part 2 · Semester 2

Work done after the semester 1 submission. The project is the same one, being improved. This page
is the summary; the steps after it hold the details.

## Summary so far

| Step | What we did | State |
|---|---|---|
| 48 | Tested free sources to replace the INCOIS, IMD and buoy data we will not get | done |
| 49 | Compared the wave forecast with satellite measurements over 13 months | done |
| 50 | Found published safety limits, and a mistake in how wind was read | done |
| 51 | Rebuilt the safety engine: new limits, two places checked, wind mistake fixed | done |
| 52 | Offline, stopped using another harbour's forecast from far away | done |
| 53 | Added thunder reported by coastal airports | done |
| 54 | "Now" and "today" are answered for today, not tomorrow | done |
| 55 | Full check of the project: eleven faults found and fixed | done |
| 56 | INCOIS sea warnings count in the verdict | done |
| 57 | Faster replies when a model or a source is slow | done |
| 58 | Follow-up questions: the assistant remembers the conversation | done |
| 59 | Fishing-ban notice: when fishing is against the law, where, and for which boats | done |
| 60 | Ready to go online: fits a small free server, phone layout, limits, security updates | done, online since 1 January 2027 |
| 61 | Old forecasts never give GO; the visitor's browser helps when the server is refused | done |

## The three ideas, in plain words

### Checking the forecast (Steps 48 and 49)

**Forecast of what?** Wave height. When someone asks about tomorrow morning, the app takes
tomorrow's wave height from Open-Meteo, a free weather service. We do not make that forecast
ourselves. If it is wrong, our GO or DO NOT SAIL is wrong too, so we needed to know how good it is.

**How it was checked.** Some satellites measure the real wave height as they pass over the sea.
For each pass near our five harbours, we took two numbers for the same place and time: what the
forecast had said the day before, and what the satellite measured.

**Result.** 1,376 comparisons. On average the forecast was off by 0.14 m, about the width of a
hand. The sea was really 2 m or more 146 times, and the forecast had said so the day before 123
times. The worst miss was Port Blair on 21 August 2026: forecast 1.74 m, measured 2.36 m.

### Two places (Step 51)

**The problem.** The app used to look at the sea at one point, right beside the harbour. That water
is sheltered by the land and is usually calmer. A fisherman does not stay there. The app could say
GO because the harbour was calm while the sea further out was rough.

**The fix.** The app now looks at two points: beside the harbour, and about 30 km out to sea. The
worse one decides. Port Blair, morning of 26 December 2026: near the shore GO, 30 km out CAUTION,
so the answer is CAUTION.

The 30 km is our own choice, not a figure from a document.

### The wind mistake (Steps 50 and 51)

**The problem.** A weather service divides the map into squares and gives one wind value for each.
A harbour sits on the coast, so one square near it is mostly land and the next is mostly sea. We
were being given the land square. Wind is weaker over land, because trees, hills and buildings slow
it down, so the app thought the wind was lighter than it was. Off Veraval, June to August, we were
reading 11.3 knots on average. The satellites measured 16.4.

**The fix.** The app now always asks for the sea square, and the point 30 km out adds the stronger
wind found further from land.

## What comes next

- **Paused on 26 December 2026, to come back to:** a phone app with a border alarm. It must keep
  tracking after the app is closed, which a website cannot do, so it has to be an Android app: our
  web pages inside it, plus a small tracking part that checks the saved border line on the phone
  with no internet. Android Studio is already on the laptop. Before starting: change the "no native
  mobile app" rule in `CLAUDE.md`, and find an Android phone to test on.
- **Every March:** read the new fishing-ban orders and add the year in `geo/closed_season.py` (Step 59).
- **Online:** https://sagar-setu-sku3.onrender.com (Steps 60 and 61). New versions: `docs/deploy.md`.

## The steps in detail

### Step 48 · Ways around the data we will not be given (2026-12-25)

Assumption from here on: INCOIS criteria, IMD feeds and INCOIS/NIOT buoy data will not be
granted. Each open alternative below was called, not just read about.

**Buoys → satellite altimeters. Works.** Copernicus `WAVE_GLO_PHY_SWH_L3_NRT_014_001`, on the
free account from Step 15: measured wave height from about ten satellites, current to the same
day. Pilot over 1 Jun–31 Aug and 1 Oct–20 Dec 2026, passes within 75 km of the five harbours,
against the Open-Meteo forecast issued the day before (pilot file since replaced by Step 49's; one row
per pass; `hs` measured, `d0`–`d3` forecast at 0–3 days' lead):

- 515 passes. Day-ahead mean error 0.14 m, bias −0.03 m.
- Seas measured ≥ 2.5 m: 39 of 49 forecast ≥ 2.5 m, 2 false alarms. The 10 misses were all
  forecast in the CAUTION band, none GO. Those 49 passes are 39 distinct harbour-days.
- A 2.4 m cut-off would have caught 47 of 49 with 9 false alarms. Chosen on the same data, so
  a lead to test on another year, not a result.
- *Limits:* waves only, any hour, offshore (nearest pass 6 km), so not comparable one-to-one
  with the 93.9 % in `evaluation.md`. The wave model probably assimilates these altimeters, so
  lead 0 is not independent; a day-ahead forecast is issued before the pass it is scored on.
- Oct–Dec had only 2 passes ≥ 2.5 m, both Paradip. September and the rest of the year not run.

**Buoys, direct route: closed.** INCOIS lists its wave-rider data as view only, no download, and
the QC paper (doi 10.1007/s10236-026-01772-0) says on request. NDBC carries only tsunami buoys
here. The open IMOS altimeter archive (S3, no login) also exists as a historical back-up.

**Limits → FAO/ILO/IMO.** *Safety Recommendations for Decked Fishing Vessels of Less than 12
metres and Undecked Fishing Vessels* (fao.org/4/i3108e), design categories: B up to 4 m and
Beaufort 8 (19 m/s); C up to 2 m and Beaufort 6 (12 m/s); D up to 0.30 m and Beaufort 4 (7 m/s).
*Finding:* our traditional DO NOT SAIL limit (2.5 m, 27 kt) is looser than category C (2 m,
about 23 kt). Which category a given boat falls in is not settled. Not changed yet.
The SVAS formula was not obtained: publisher returns 403 to automated reading. A "3.0 / 3.5 m
INCOIS alert" figure seen in a search summary was not found in any document read; not used.

**Crossing seas.** Copernicus `GLOBAL_ANALYSISFORECAST_WAV_001_027` returned wind-sea and swell
height and direction at all five harbours. Enough to compute it; no sourced cut-off yet.

**Lightning.** No free strike feed found. Airport METARs (aviationweather.gov, no key) answered
for all 11 coastal airports tried and report observed thunder, wind and visibility. IEM archive,
Jun–Nov 2026, 183 days: thunder on 36 days at Kochi, 59 at Chennai, 76 at Bhubaneswar.
*Discarded test:* day-ahead thunder codes scored 0 hits because the previous-runs archive never
returned a code ≥ 95 at day 1. That is a gap in the archive, not a measure of skill.

**Cyclones.** IBTrACS (NOAA, open) carries IMD's own positions and winds: 37 systems 2023–25, 14
of them named storms. The 2026 storms have no IMD columns yet, so it is for evaluation only;
GDACS stays the live source. Whether GDACS keeps old forecasts for all 14 is unchecked.

**Ruled out: scraping IMD.** Its public pages do expose fishermen's warnings, a cyclone track file
and a lightning layer, but the RSMC copyright policy forbids reproduction without permission.
To check: the same question for the INCOIS PFZ pages.

**Noticed:** `data/eval/verdict_log.jsonl` has 5 entries, all from 22 September. The prospective
daily log was never scheduled.

### Step 49 · Satellite check built and run over 13 months (2026-12-25)

- `src/marine/eval/satellite.py`: groups 1 Hz samples into passes, drops tandem satellites,
  reads the forecast at each pass's own place and time, scores with `backtest.score` and the
  engine's own wave band. `scripts/satellite_eval.py` writes `docs/evaluation-satellite.md`;
  it re-scores offline from `data/eval/satellite_passes.csv`, and `--fetch` downloads again
  (about 5 minutes, paced under Open-Meteo's free limit). 12 new tests, no network.
- Window: 20 Nov 2025 → 19 Dec 2026. Open-Meteo's archive of past forecasts starts there, so
  there is one south-west monsoon in it and an earlier one cannot be added.

**Result, one day ahead: 1376 passes, mean error 0.14 m.** Seas ≥ 2.5 m: 45 of 61 forecast as
such (73.8 %, 95 % interval 55.6–87.3 %), 4 false alarms. All 16 misses were in the CAUTION
band, none GO; 15 of them within 0.2 m of the limit. 51 of 260 CAUTION seas were forecast GO.
This replaces the pilot's 39 of 49.

- *Weak spots:* Paradip caught 6 of 12, Chennai 0 of 3. Small counts.
- *Looked wrong, was not:* the 1-day forecast catches fewer dangerous seas than the 2-day one.
  It is the more accurate (0.17 against 0.20 m in rough seas) but runs 0.07 m low there; the
  2-day forecast catches more by overshooting, with 16 false alarms against 4.
- *The 2.4 m idea from Step 48 is not adopted.* On months not used to find it, it caught 2 of 6
  instead of 1 of 6: too few cases to decide. Engine unchanged.
- *Fixed:* a satellite whose track never crosses a harbour returns an empty table with no
  columns, which was being reported as a failed read. All 7 such reads were re-run: empty.
- *Guarded:* a timestamp with no zone is read as UTC; Python would otherwise use the laptop's
  zone and shift every comparison by 5½ hours.

### Step 50 · Safety limits: sources found, and a wind bug (2026-12-25) — nothing changed yet

**Sourced limits, read in the original documents (PDF page numbers).**

- FAO 2025, *Guidelines for the seaworthiness and safety inspection of small fishing vessels*
  (doi 10.4060/cd4894en), p. 24: most small fishing vessels in coastal waters should be of
  design category C; p. 26: boats of 9–12 m must comply with C. Category C is significant wave
  height up to 2 m and Beaufort 6 (12 m/s, 23.3 kt), same as FAO/ILO/IMO 2012, p. 14.
- IMD cyclone FAQ, question 78, p. 38: a fishermen's warning is issued for wind above 45 km/h
  (24.3 kt), squally weather (> 20 kt with rain), gales, or waves of 4 m and more. The IMD
  Forecasters' Guide, p. 24, gives the same 45 km/h. It makes no exception for larger boats.
- So the traditional limit (2.5 m, 27 kt) is looser than both sources, and the wind limits for
  the larger classes (30 and 34 kt) are looser than IMD's. No source found for our CAUTION
  lines or for the 3.0 / 3.5 m wave limits of larger boats; those fall between category C's
  2 m and category B's 4 m.

**Effect of 2.0 m / 23.3 kt, day-ahead, 1980 mornings, same data points as today:** DO NOT SAIL
37 → 101; 64 of those were CAUTION, none was GO. Against the satellites a 2.0 m line catches 61
of 61 seas ≥ 2.5 m (45 today). 14 of its 137 warnings were for seas measured under 2.0 m, none
under 1.5 m.

**Bug: verdict wind is read from a land cell at all five harbours.** `sources/open_meteo.py`
sends no `cell_selection`, and the forecast API then prefers land. Jun–Aug 2026, mean wind in kt,
all hours for the forecasts and passes within 75 km for the satellites:

| | used now | about 30 km out | satellites |
|---|---|---|---|
| Kochi | 4.8 | 8.9 | 8.0 |
| Veraval | 11.3 | 16.6 | 16.4 |
| Chennai | 6.0 | 12.4 | 12.4 |
| Paradip | 8.5 | 14.1 | 13.6 |
| Port Blair | 9.5 | 16.6 | 15.4 |

`cell_selection=sea` at the harbour closes only part of the gap. Waves come from a sea cell but
beside the harbour, and are 0.3–0.5 m lower than 30 km out.

**Effect on verdicts, Jun–Aug, 460 mornings, wave, steepness and wind only:**

| | GO | CAUTION | DO NOT SAIL |
|---|---|---|---|
| today | 240 | 188 | 32 |
| read 30 km out, today's limits | 149 | 251 | 60 |
| read 30 km out, 2.0 m / 23.3 kt | 149 | 158 | 153 |

91 mornings that say GO today would not, 30 km out. The verdict is right for the water beside
the harbour and too optimistic for a boat that goes further. The published backtest compares
like with like at the harbour point, so it could not show this.

### Step 51 · The safety engine: sourced limits, and two places instead of one (2026-12-25)

The three changes proposed after Step 50, approved and built.

**Limits** (`risk/thresholds.py`, citations with page numbers in its docstring). Small boats: DO
NOT SAIL at 2.0 m or 23.3 kt (was 2.5 m, 27 kt), FAO design category C. Larger boats: DO NOT SAIL
at 24.3 kt (was 30 and 34), IMD's fishermen's warning; CAUTION from 19 kt; wave limits unchanged.
Every verdict now names what is cited and what is our own choice. "Provisional" is gone.

**Two places** (`geo/offshore.py`, `risk/rules.py: worst_of_places`). The engine grades the harbour
point and the sea about 30 km out, and the worse one decides, parameter by parameter.

- *The point* is computed for any position: the open water farthest from land on a 30 km circle,
  inside the Indian EEZ, reachable without crossing land. All 1,244 known harbours and landing
  centres: 1,228 at 30 km, 6 at 20 km, 2 at 60 km (far up creeks), 8 are islands already at sea.
  **30 km is our own choice, not a cited figure.**
- *Each place is evaluated whole*, so a steepness never mixes one place's wave with the other's
  period. Far readings enter the ledger as `offshore_*`.
- *Not knowing is not GO:* no forecast for the far place caps the verdict at CAUTION and says so.
- *A planned route* replaces the 30 km point with the sea it crosses. A boat already 15 km from
  land is graded where it is.
- The answer, the verdict card and the map all show both places, in English, Tamil, Hindi and
  Malayalam. **The new wording needs the same native-speaker review as the rest.**

**Wind bug from Step 50 fixed:** all wind requests now ask for a sea cell.

**Effect, Jun–Aug 2026, day ahead, traditional craft, real engine, 460 mornings** (waves,
steepness, wind and gusts only):

| | GO | CAUTION | DO NOT SAIL |
|---|---|---|---|
| before | 236 | 192 | 32 |
| now | 143 | 154 | 163 |

No morning became milder. 93 of the 236 GO mornings no longer are, 7 of them now DO NOT SAIL.
Veraval goes from 26 to 77 of 92. (Step 50 estimated 149/158/153 with hand-picked points and no
gusts.)

**Satellite check re-scored at 2.0 m** (`docs/evaluation-satellite.md`): 123 of 146 seas ≥ 2.0 m
caught (84.2 %, 95 % interval 76.1–90.9), 14 false alarms, 1 miss forecast as GO. All 61 seas
≥ 2.5 m now get a warning; 45 did before. The 2.4 m trial is dropped, the sourced limit settles it.

**Two gaps in the answer checker, found while testing.**

- *Units.* It accepted "waves 4.7 m, wind 41 kt" because the ledger held a wind of 4.7 kt and a
  zone 41 km away. A number written with m, km, kt or s must now be in the evidence in that unit.
- *Language.* The smaller fallback model answered a Tamil question in Malayalam. A reply containing
  another Indian script is now rejected; the retry, then the built-in answer, take over.

**Offline data** refreshed, with six new offshore points: without their own copy, the far place
would fall back to the harbour's calmer one. The script now fetches side by side: 32 s, was 8 min.

**Left as they were:** `docs/evaluation.md` keeps its submitted figures, with a note that they
belong to the old limits and one place. The semester 1 documents still quote 2.5 m and 27 kt.

**Noticed, not changed**

- Offline at a harbour with no stored copy, the nearest one is used however far: Kakinada was
  answered GO from Chennai's data, 496 km away. The ledger shows the distance; the answer only says
  "snapshot".
- The model can leave out a reason. Asked in Tamil about heading 90° from Rameswaram, it omitted the
  border crossing in 94.5 min. The verdict card showed it, in English.

275 tests pass, lint and type check clean, checked in the browser in English and Tamil.

### Step 52 · Offline: no forecast borrowed from far away (2026-12-26)

With no network, a harbour with no saved copy was answered from the nearest one, however far:
Kakinada got GO from Chennai's sea, 496 km away.

**How far is too far, measured.** 60 landing centres, 15 June to 15 September 2026, waves,
steepness, wind and gusts. Of the mornings that were not GO at a place, the share on which another
place's forecast would have said GO:

| distance between the two | says GO wrongly |
|---|---|
| 0–25 km | 14 % |
| 25–50 km | 24 % |
| 50–75 km | 34 % |
| 100–150 km | 43 % |
| 150–200 km | 50 % |

**Built.** A saved copy now answers only within 25 km (`SNAPSHOT_MAX_KM`; 100 km for the coarse Argo
grid). The 25 km is our choice from this table, and 14 % is not zero. Beyond it the verdict is never
GO, and the answer says why, in all four languages: "the nearest saved copy is for Sassoon Dock,
212 km away, too far to use". One failed forecast is now one item under "Not available", not twenty.

**Every major harbour has its own copy:** 15 more, near and 30 km out. 254 of the 1,223 landing
centres are now covered at both places; the rest get an honest "no forecast" when offline.

- *Fixed:* `scripts/snapshot.py` waited 90 s on a server that did not answer. Now 30 s.
- NOAA's chlorophyll server timed out for all six points today, so those copies stay from 25 December.

### Step 53 · Thunder reported by airports (2026-12-26)

`sources/metar.py`: airport weather reports from aviationweather.gov, no key. One request covers the
whole coast; most airports report every 30 minutes. It is the only *observed* lightning we have;
official warnings are forecasts.

- **Rule.** Thunder reported in the last hour, for a trip starting within 3 hours: DO NOT SAIL within
  50 km of the airport, CAUTION within 100 km. Those are the project's own bands for strikes.
- **Why 3 hours, measured.** 9 coastal airports, June to November 2026: after a report of thunder,
  thunder was reported again in the 1st, 2nd and 3rd hour in 78 %, 48 % and 32 % of cases, against
  3 % of all reports.
- **It can only make the verdict stricter.** A quiet airport is written in the ledger and never in the
  answer. Only 26 % of landing centres have a reporting airport within 50 km, 61 % within 100 km.
- **How often it speaks.** At Kochi, Chennai and Port Blair, for someone asking at 05:00: 1, 7 and 4 of
  182 days. At 15:00: 5, 6 and 7.
- *Caught before building:* a report can end with a short forecast, "TEMPO TSRA" (thunder possible).
  That is cut off first, or a forecast would have counted as thunder heard.

Tested with the real reports of 20 October 2026, when Kochi and Chennai both had thunder from 19:00 to
22:30 IST. **The Tamil, Hindi and Malayalam wording needs a native speaker's check.**

### Step 54 · "Now" was answered with tomorrow (2026-12-26)

Found by trying Step 53 in the app. "Is it safe to go out from Kochi **now**?" was read as "today,
morning"; in the afternoon that has passed, so it rolled on to tomorrow morning. The date was shown,
but it was the wrong day. That afternoon the old answer was GO, for tomorrow; the right one was
CAUTION, for 2.82 km visibility and a forecast thunderstorm.

"Now", and "today" with no part of the day named, are now the next 6 hours (our own choice), in English,
Tamil, Hindi and Malayalam. "This evening" and "tomorrow" work as before.

310 tests pass, lint and type check clean. The offline question bank still understands all 44 questions
that need no model. Checked in the browser, online and offline.

### Step 55 · Full check of the project, and eleven faults fixed (2026-12-26)

The whole project was checked with real data: 116 coastal towns, 50 awkwardly worded questions, a year
of forecasts at five harbours, the real model, the network cut, and the app in a browser. Each fault
below was first made to happen, and each has a test with that exact case (`tests/test_audit.py`).

| | What went wrong | Now |
|---|---|---|
| 1 | With the model, "Surat" was answered for Suratkal in Karnataka, and Vadakara for a village in Maharashtra | Only a very close spelling is accepted. Otherwise it asks "did you mean ...?". 45 coastal towns added |
| 2 | "On Sunday", "in 3 days", "30 December" and "at 4 am" were all answered for tomorrow morning | Read in four languages. The past, beyond 6 days, or several days at once gets a question back |
| 3 | "Head east at 8 knots", or a heading with no speed, gave no border warning, and the card said none was near | Compass words are read. With no speed, 7 kt is assumed and the answer says so |
| 4 | Storm fuel (CAPE) alone turned 490 of 1,780 mornings to CAUTION | See below |
| 5 | The model could leave out or soften DO NOT SAIL | A reply must open with the verdict and may not say "safe" or "you can go" against it, in English, Tamil, Hindi and Malayalam |
| 6 | A 70-day-old fishing zone was listed, drawn and routed to | Zones older than 3 days are not used, counted to the day of the trip |
| 7 | The border lines were missing after a page reload; the sea limit round the Andamans was never drawn | Both drawn |
| 8 | "The wind is 45 knots" or "heading 360" crashed the planner | Wind is not taken as the boat's speed; 360 is north |
| 9 | "Is there a cyclone near Paradip?" was answered with waves and wind | The cyclone and lightning checks come first |
| 10 | When two people asked the same thing and the first closed the page, the second waited for ever | The shared fetch belongs to neither |
| 11 | Offline, a nine-day-old forecast was used although a newer copy covered the trip | The copy that covers the trip is used |

**The morning storm rule (4), agreed with the project owner.** CAPE is energy a storm could use, not a
storm. For trips between 03:00 and 12:00 it now counts from 1000 J/kg, but only in an hour with at least
0.5 mm of rain forecast. A forecast thunderstorm is still always CAUTION. Measured against thunder
reported at 7 coastal airports in 2026:

| mornings | flagged | thunder heard on those | share of all thunder caught |
|---|---|---|---|
| old rule | 43 % | 5 % | 69 % |
| new rule | 20 % | 11 % | 66 % |

In the evening the new rule would catch 72 % instead of 91 %, and at night 48 % instead of 69 %, so the
old rule stays there. The year of mornings goes from GO 494, CAUTION 958, DO NOT SAIL 328 to **GO 910,
CAUTION 542, DO NOT SAIL 328**.

**Our own choices:** 7 kt when no speed is given; "forecasts change, check again the day before" from
3 days ahead; a stored copy beats the cache when it is a day newer. The 3 days for a fishing zone is
sourced ("2-3 days", ICAR Extension Folder No. 70).

**Wording rule with the real model:** 24 replies in five languages. One kind of question went wrong: with
no verdict in its brief, the smaller model opened with "DO NOT SAIL" in 3 of 5 first drafts. The check caught
all three. The brief now says outright that there is no verdict, and none of the next 7 was rejected.

- *Caught by the tests while fixing:* Python counts a Hindi vowel sign as the end of a word, so the
  letters of "किनारे" were read as "not". The Tamil short form for metres had the same fault.
- Clock times in the brief were in the server's own time zone; now always IST.
- **The new Tamil, Hindi and Malayalam wording needs a native speaker's check.**

**Noticed, not changed:** when Gemini is slow the app waits up to 20 s before using the plain answer.

398 tests pass (310 before), lint and type check clean. The offline question bank still understands all
44 questions that need no model. Checked in the browser.

### Step 56 · INCOIS's official sea warnings now count in the verdict (2026-12-26)

INCOIS publishes high wave, swell surge (Kallakkadal) and ocean current warnings for each coastal district.
The app did not read them. It does now, free and without a key, and the engine has an eighth parameter:

| INCOIS says | Verdict |
|---|---|
| WATCH | Shown, verdict unchanged. INCOIS's own words: "no immediate action is required" |
| ALERT | At least CAUTION |
| WARNING | DO NOT SAIL |

These levels are **our own rule**, agreed with the project owner. It can only make a verdict stricter.

**Why it matters.** On 19 and 20 August 2026 INCOIS had a swell surge warning out for Kerala, and wrote "Small
vessels not to ply nearshore" ([notice of 19 August](https://incois.gov.in/documents/Reports/News/news_18082026_20260818203840.pdf)).
For the same mornings our own numbers gave Kochi CAUTION: 1.6 to 1.7 m waves, under the 2 m limit. A long swell
is dangerous at the shore and hardly shows in wave height.

**Whose warning is it?** INCOIS's page also publishes the exact shapes of the 89 areas it warns for. A harbour is
matched by its position, not by comparing spellings (our list still says Junagadh where INCOIS says Gir Somnath).
Within 10 km of the next area, both count. All 1,244 places in our list match one, except three uninhabited reefs
off Lakshadweep.

**What cannot be read is said.** A changed format, an unknown level or area, a list more than 2 days old, or one of
the three kinds not answering is reported as "not checked", never as "no warning". Offline, a copy up to 12 h old
is used. Beyond the 2 days INCOIS covers, the answer says none can exist yet.

"Is there any warning for Kochi?" is now understood in English, Tamil, Hindi and Malayalam, also without the
model, and answered first.

- *Found while building:* the real model put a Russian word into a Tamil reply. Any foreign script is now rejected.
- *Found while building:* one older test failed every evening after 19:03, because it mixed the frozen test
  clock with the real one. Fixed. No test can reach a real server any more.
- **The new Tamil, Hindi and Malayalam wording needs a native speaker's check.**

**Not proven yet:** only WATCH was in force on the day, so ALERT and WARNING were tested on the same rows with
the level changed.

479 tests pass (398 before), lint and type check clean. The offline question bank still understands all 44
questions. Seven replies by the real model in four languages, none rejected, every level right. Checked in the browser.

### Step 57 · Faster replies when something is slow (2026-12-27)

**What was slow, measured:**

| | Seconds |
|---|---|
| Main Gemini model, first word (11 replies) | 5.4 to 19.3, and one refusal |
| Two backup models, first word | mostly 0.4 to 1.4 |
| One call to a backup model | nothing for 30 s; the next call to it took 1 s |
| NOAA plankton data | an error after 2 to 16 s |
| Reading the security certificates | 1.2 to 1.5 for **every** model call, and the whole server stood still meanwhile |

A question waits for the model twice, to plan and to write, so a 20 s limit could mean 40 s. A slow model was
never given up for a quicker one.

**What changed:**

1. **The first model to talk answers.** After 2.5 s of silence the other models are asked too. The winner is asked
   first for the next 5 minutes. If only one model is left, it is asked a second time.
2. **No word from any model in 12 s:** the reply is written without it, and that question does not wait again. A
   reply that stops halfway is given up after 3 s.
3. **The verdict card appears as soon as the engine has decided**, with its warnings about old or missing data. The
   text follows. The engine never needed the model, so nobody should wait for the model to see the verdict.
4. **Certificates are read once.**
5. **A time limit now covers the whole fetch.** The library counted connecting and reading separately, so "6 s" for
   NOAA took 9.5 s. Sources with the plain 2 s limit get 2 s per step and 4 s in all: a good forecast has taken
   2.8 s. A late answer is kept for the next question.
6. **Plankton is not a safety input:** 4 s at most, and after a failure it is left alone for 5 minutes. Safety
   sources are still asked every time.

**The model's share of one reply** (both clients run at the speeds measured today):

| | Before | Now |
|---|---|---|
| Main model slow (9 s) | 18.8 s | 5.1 s |
| Main model at its worst (19 s) | 38.9 s | 5.1 s |
| Main model used up, one backup hangs | 40.0 s, and no model reply | 5.2 s |
| Every model silent | 40.0 s | 12.0 s |
| All healthy | 4.9 s | 4.9 s |
| Only the main model left, slow (9 s) | 18.9 s | 18.9 s |

In the browser, live: verdict after 0.4 s in English and 2.5 s in Hindi, whole reply in 3.9 to 8.5 s. The laptop
was busy with other work at the time.

**Our own choices:** 2.5 s, 12 s, 3 s, 4 s and 5 minutes.

- *Caught by the tests:* Windows' clock moves in steps of about 15 ms, so a wait could end just before its limit, and
  the first version then crashed. It no longer looks at the clock to decide.
- *Caught by the offline question bank:* asking three models read the certificates three times, 3.7 s each with a
  proxy set. That is how the certificate problem was found.
- *Found on the way:* a test from Step 56 mixed the real date with the frozen one and failed from the next day on.
  Fixed; the time-dependent tests also pass with the clock moved 7 hours to 10 days ahead.

**Still slow:** the plan and the text each need one model call. The 2.4 s budget for the first word is met only by
the verdict card.

506 tests pass (479 before), lint and type check clean. Offline question bank 44 of 44.

### Step 58 · Follow-up questions (2026-12-27)

**The problem.** Every question started from nothing. After "Is it safe from Kochi on Tuesday?", the question
"what about Veraval?" got no answer. Even "Kochi", in reply to our own "Which harbour?", was not understood.

**How it works now:**

1. **The page keeps a small note of the conversation** and sends it with the next question: the last question and
   answer, place, date, hours, boat, course. The server stores nothing about anyone.
2. **Plain code fills in what a message leaves out** (`agents/conversation.py`). What the new message says always wins.
   "And in the evening?" keeps the place and the date; "what about Veraval?" keeps the date and the hours.
3. **The model is asked only when a word is unknown to us**, and only for what the new message says. It never fills in
   the place or the day.
4. **The page shows what was carried over**, for example "from your earlier question: Kochi · Mon 28 Dec". There is a
   "New conversation" button. After 3 hours the note is ignored (our own choice).
5. **The writing model is now told what was asked.** Before, it never saw the question. Follow-up replies are short,
   but keep the verdict, its cause, official warnings, and any old or missing data.

It works in English, Hindi (also in Latin letters), Tamil and Malayalam. Ordinary follow-ups need no model to understand.

**The rules still hold:**

- **No verdict is remembered.** Every follow-up fetches the data and runs the engine again.
- **"So I can go then?" always goes to the engine**, even if the model takes it for small talk.
- **An unknown town is asked about, and the old town is forgotten.** After "what about Atlantis?", "and on Friday?" asks
  for the harbour. It does not answer for Kochi.
- **The model does not see the numbers of the last answer**, so it cannot repeat them in an explanation.
- "Tomorrow" is remembered as a date, so it stays the same day after midnight.

**Found by reading real conversations, and fixed:**

- After "any cyclone?", the question "what about Veraval?" lost the verdict. Once someone has asked whether to go, a new
  place, day, boat or course always gets a verdict.
- "What does caution mean?" drifted into the state of the sea at Beypore. Explanations are now general, and use our own
  meaning of the word.
- The model wrote "between 17:00 and 17:00", and called Monday "today". It is now given the hours in words and the day as
  "tomorrow, not today". A repeated hour is refused.
- "Regarding your question about storms", when nobody had asked. That rule is now sent only when it applies.
- "Saturday or Sunday?" was answered for the first day only. It is now asked back.

**Measured live:** follow-ups our own code understands mostly took 1.2 to 3.5 s in all, against 6 to 9 s for a first
question. One took 6.3 s.

**Still open:** the checks on the text cover numbers and verdict words. Except for the repeated hour, a wrong clock time
in the text is not caught; the verdict card always shows the right one.

550 tests pass (506 before), lint and type check clean. Offline question bank 44 of 44. Conversations with the real
model in four languages, and checked in the browser.

### Step 59 · Fishing-ban notice (2026-12-27)

**The problem.** India stops most sea fishing for about two months a year so that the fish can breed. The app did not
know. In June it could have said GO for a day on which going out to fish is against the law.

**What was found by reading the orders.** It is not one rule:

- The **Centre** bans every boat with an engine beyond 12 nautical miles: 15 April to 14 June on the east coast,
  1 June to 31 July on the west coast (order of 16 March 2026). Boats without an engine are exempt.
- Inside 12 miles each **state** decides. Gujarat bans all fishing until 15 August. Kerala bans only trawling.
  Karnataka lets engines up to 10 HP fish.
- **Odisha** also has a turtle season, 1 November to 31 May, around three river mouths. It is in force now, and Paradip
  is one of our five harbours.

**What was built:**

1. A table of the rules with the source of each (`geo/closed_season.py`, sources in `data-sources.md`).
2. A **notice in its own colour beside the verdict**, in the reader's language. It is told when a ban is in force on the
   day of the trip, or starts within 14 days (our own choice). It comes with safety, fishing-zone, route and border
   questions.
3. **"When does the ban start?"** can be asked in English, Hindi, Tamil and Malayalam. The answer takes a few
   milliseconds and no model.

**Decisions:**

- **The ban never changes the verdict.** GO, CAUTION and DO NOT SAIL are about the sea; this is the law. A test runs the
  same question with and without the ban and compares the verdicts.
- **The model does not word the law.** The first sentence is ours and must be in the reply letter for letter, or the
  reply is refused. Told freely, it wrote "fishing is banned in Odisha" and dropped "in part of the sea".
- **The order for 2027 is not out.** The app says "by the usual dates" and to ask the fisheries office. In 2020 the ban
  was cut to 47 days, so the dates cannot be taken for granted.
- **Where no order was found, it says so:** near the coast of West Bengal, the Andamans, Daman and Diu, and Lakshadweep.

**Still open:** most state rules were read in newspapers, not in the orders. The exact limits of the turtle zones were
not found, so the notice is shown for all of Odisha. The Tamil, Hindi and Malayalam sentences need a native speaker,
these more than others.

595 tests pass (550 before), lint and type check clean. Offline question bank 44 of 44. Checked with the real model in
five languages and in the browser.

### Step 60 · Ready to go online (2026-12-30)

**The question:** can Render's free server run it? It has 512 MB of memory and **a tenth of a processor**. A copy with
exactly these limits was run in Docker on the laptop.

| | First try | Now |
|---|---|---|
| Page opens after waking | 38 s | 23 s |
| First question right after waking | 17 s, **without the cyclone check** (it ran out of time) | waits for the warnings, then complete |
| Three visitors at the same moment | 28 s each, while still waking up | 10 s each, once awake |
| Same question again, with the AI | asked the AI again | under 1 s |
| Memory | 134 MB | 125 MB |

**What made it faster, with the same results:**

1. The fishing zones (1 MB) were read again for every question. Now once for each advisory.
2. Every route measured its distance to all 16 800 pieces of the maritime border. An index now finds the nearest one.
3. The outline of India's sea is put together when the server is built, not after every wake-up.
4. The page opens first; LangGraph loads behind it. A first question waits until the warnings are in.

Tests compare old and new for every harbour.

**Reusing the AI's words.** The data is fetched and the engine runs for every question. Only the wording is kept, for an
hour, under the complete facts it was written from. If one number changes it is written anew.

**Limits for visitors.** Past 60 questions an hour from one address, or 400 a day in all, the answer comes without the
AI: same verdict, same numbers. Nobody is refused a verdict because of a quota; only a flood is.

**Security.** 56 known problems in 6 Python packages, and 2 in the page's tools, are fixed. The server now holds 52
packages instead of 126: the research tools stay on the laptop. One update brought in an unknown package,
`meteorjson`. It was checked before installing: it is Trail of Bits' repaired copy of `orjson`, whose serious faults
have no fix, and PyPI's signed record names their repository.

**The page.** On a phone it has three tabs: Answer, Map, Evidence. The question box is always in reach. After asking, the
page goes to the verdict, not to the end of the text. Data sources are credited, with a line that this is not an
official service.

- *Caught by running it:* the setting was first called `PUBLIC`, which Windows uses for a folder. The app would not have
  started on a laptop.
- *Caught by measuring:* the first version of the border shortcut made Paradip five times slower. Its nearest border is
  271 km away and too many pieces stayed in.
- *Seen in the offline question bank:* 40 of 44, because the saved fishing zones of 26 December are too old for a trip on
  the 31st. That is our own rule. **Refresh the saved data just before an offline demo.**

**Still open:** a route question asks Open-Meteo for up to 300 points, twice, of 10 000 free calls a day. Pillow 13.0.0
has a new known problem without a fix; it is only in the research tools.

615 tests pass (595 before), lint, type check and both security checks clean. Not online yet: that needs an account.

### Step 61 · The first day online: an old forecast said GO (2027-01-01)

The app went online at https://sagar-setu-sku3.onrender.com. Page, languages, follow-ups and warnings worked, and answers took
2 to 7 s. A test of the live site then found this:

**The problem.** Open-Meteo refused the server's requests for wind, visibility and storm data (HTTP 429, "too many
requests"). It counts requests by internet address, and a free server most likely shares its address with other people's
programs. So the app used its saved copy, and said **GO for 2 January from a wind forecast saved on 26 December**. It did
say that the data was a stored copy. It should not have said GO. The same could happen offline on a laptop.

**What was done:**

1. **A forecast fetched more than 24 hours ago never gives GO** (`risk/rules.py`, a ninth parameter). It can still say
   DO NOT SAIL: an old forecast may keep a boat in, never send it out. The reason is told in four languages. 24 hours is
   our own rule, agreed with the project owner; the forecast was compared with satellites one day ahead (Step 49), and
   nothing older was ever tested.
2. **When the server is refused, the visitor's browser fetches the forecast** (`sources/relay.py`). Their phone has an
   address, and an allowance, of its own. The server tells the page what to fetch, the page sends it back (about 3 kB), and
   the question goes on. The same forecast, the same engine.
3. **A service that says "too many" is left alone for 10 minutes.**

**What comes from a phone is not trusted further than needed.** Only Open-Meteo's two addresses are ever fetched. What comes
back must be for that place, with every variable, whole hours and proper numbers. It is used for that one answer and
never kept for anyone else, so a false forecast fools only the person who sends it.

**Tested** in Docker with the weather refused, as on Render: the browser fetched it in 0.6 s, the answer used live wind, and
the next question used it again without asking. Without the browser's help the same questions now give CAUTION.

- *Caught by a test:* a place given as "not a number" passed the first version of the check.
- *Seen in a real reply:* "some data is old, naming open_meteo/weather". The model now gets plain words: "wind and weather".

**Still open:** the tests use the saved data of 26 December and its dates. Refreshing the saved data (`scripts/snapshot.py`)
will make some of them fail until they have a copy of their own.

641 tests pass (615 before), lint and type check clean.

### Step 62 · The live site checked, and two faults found there (2027-01-02)

The version of Step 61 went online and was tested at its real address. **It works:** the visitor's browser fetched the wind and
weather (marked "live"), wind, gusts and visibility were exactly what Open-Meteo gives directly, and answers took 1.3 to 3 s in English,
Hindi and Tamil, with a follow-up and a route. The phone layout works. Without a browser's help the same questions give CAUTION,
never GO.

**1. Too few hours checked.** "कल सुबह" (tomorrow morning) was checked from 03:00 to 08:00. In English the same question is
checked from 05:00 to 12:00. Wind that rises at 10:00 would not have counted. The language model fills in "part of the day"
when a question is not in plain English, and it had picked "early morning". It is rare: 12 of 12 were right when tried again.
But a model must not choose the hours of a safety check.
Now **the fisherman's own word decides** (`agents/indic.py`, `own_part`): first the word we know, then its translation. The model's
pick counts only if the question names two parts of the day. Words for "early" and "evening" that were missing are added in
Hindi, Tamil and Malayalam, and "early tomorrow morning" in English now means 03:00 to 08:00.

**2. Warnings told badly in Hindi, Tamil and Malayalam.** Some replies said "INCOIS has issued a (WATCH)" without saying of
what. Some said "there is no lightning warning" when it was only too early for one. The model was translating our English lines.
It now gets the sentences we already had in those languages. Measured with 16 real replies before and 16 after: afterwards
every reply that mentions the warning says what it is for, and none says "no lightning warning".

665 tests pass (641 before), lint clean.
