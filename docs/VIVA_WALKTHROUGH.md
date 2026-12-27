# Sagar Setu — complete walkthrough for the final presentation

*Everything about the project in one document: what it is, how it is divided, which file does
what, and the real path a question takes through the code. Written for an external panel
that has never seen the project and may ask anything.*

Read sections 1, 2, 3 and 10. The rest is reference for whatever they actually ask.

---

## 1 · The project in four sentences

A fisherman types a question in his own language — *"is it safe to go out from Kochi
tomorrow morning?"* — and gets an answer in that same language with a map and the source of
every number behind it.

The system fetches live marine data from government and open sources, decides the go/no-go
verdict in **plain deterministic Python** (never in the language model), and uses the model
only to translate the question and to explain the verdict in the asker's language.

Every number that reaches the user is recorded in an **evidence ledger** first — with its
source, the time it is valid for, how far away the nearest data point is, and how fresh it
is — and a verifier pass rejects any number in the generated text that is not in that ledger.

With the network unplugged it still answers, from its stored copy, and says on screen that
it is doing so.

**The one-line version for a judge:** *a language model never decides whether it is safe to
go to sea; it only explains a decision that plain code made, and it cannot state a number
that is not in the evidence ledger.*

---

## 2 · The module map

The project **is** cleanly separable — it is a layered stack, and the dependencies run in
**one direction only**, downward. That is the single most useful thing to be able to say if
someone asks whether it is all tangled together.

```
  ┌──────────────────────────────────────────────────────────┐
  │  7 · DELIVERY       web/  ·  src/marine/api.py           │  React + MapLibre, FastAPI + SSE
  └────────────────────────────┬─────────────────────────────┘
  ┌────────────────────────────▼─────────────────────────────┐
  │  6 · AGENTS         src/marine/agents/  ·  graph.py      │  planner, 4 specialists, LangGraph
  └────────────────────────────┬─────────────────────────────┘
  ┌────────────────────────────▼─────────────────────────────┐
  │  5 · TOOL BELT      src/marine/tools/                    │  17 typed functions, the callable surface
  └──────────┬──────────────────────────────┬────────────────┘
  ┌──────────▼──────────┐   ┌───────────────▼───────────────┐
  │ 4 · RISK ENGINE     │   │ 3 · GEOMETRY                  │  deterministic verdict | spatial maths
  │ src/marine/risk/    │◄──│ src/marine/geo/               │
  └──────────┬──────────┘   └───────────────┬───────────────┘
  ┌──────────▼──────────────────────────────▼───────────────┐
  │  1 · DATA LAYER     src/marine/sources/  ·  net.py       │  fetch, cache, degrade
  └────────────────────────────┬─────────────────────────────┘
  ┌────────────────────────────▼─────────────────────────────┐
  │  2 · EVIDENCE LEDGER        src/marine/ledger.py         │  every number passes through here
  └──────────────────────────────────────────────────────────┘

  Across all of it:  8 · EVALUATION   src/marine/eval/ · tests/ · scripts/
```

**Why this matters:** `risk/` imports nothing but its own thresholds. It has no idea the
internet exists. That is what lets us claim the verdict is deterministic and testable, and
it is why 28 unit tests can pin the safety rules with no network and no model.

### The eight modules, one line each

| # | Module | Files | Owns | Must never |
|---|---|---|---|---|
| 1 | **Data layer** | `sources/*.py`, `net.py`, `data/` | Getting bytes from 7 sources; cache → live → stale cache → snapshot; the per-host circuit breaker | Hide that it served old data |
| 2 | **Evidence ledger** | `ledger.py` (120 lines) | `Observation`, `MissingObservation`, worst-of lookups | Accept a bare float |
| 3 | **Geometry** | `geo/` (1 062 lines) | Point-in-polygon, PFZ bearings, cyclone/lightning geometry, A* routing, land mask | Touch the network or a clock |
| 4 | **Risk engine** | `risk/` (573 lines) | The go/no-go verdict, 7 parameters, 3 vessel classes, worst-of | Average; see a language model |
| 5 | **Tool belt** | `tools/` (1 371 lines) | 17 Pydantic-typed functions that fetch and write to the ledger | Decide safety |
| 6 | **Agents + graph** | `agents/`, `graph.py` (2 779 lines) | Planner, 3 Python specialists, Synthesis & Verify, the state machine | Let an unsupported number through |
| 7 | **Delivery** | `api.py`, `web/` (432 + 1 053 lines) | SSE streaming, map layers, ledger panel, verdict badge | Render a verdict parsed from prose |
| 8 | **Evaluation** | `eval/`, `tests/`, `scripts/` | 157 automated tests, 92-day backtest, 53-question bank | — |

**Total:** 8 589 lines of Python, 1 053 lines of TypeScript, 2 288 lines of tests.

---

## 3 · The real pipeline — one question, traced

This is a **genuine trace** run today (2026-12-06), not a diagram. Question:
*"Is it safe to go out from Kochi tomorrow morning?"*

```
planner        done       44 ms   fast_path; intent=safety; lang=en; location=Kochi
geospatial     done      458 ms   3 PFZ; zone=land_or_port
ocean_weather  done      793 ms   13 variables; sources {open_meteo/marine: cache, open_meteo/weather: cache}
risk_engine    done       13 ms   GO (verdict); engine 0.086 ms
synthesis      done        1 ms   template; verified=True
total          done     1318 ms
ledger: 133 observations, 0 missing, 24 distinct variables
```

### Step 0 — the browser

`web/src/App.tsx` → `submit()` → `web/src/api.ts` → `askStream()` does a `POST /ask` and
parses the Server-Sent Events stream by hand (`EventSource` is GET-only). The boat class
chosen in the dropdown rides along in the request body.

### Step 1 — the API opens a stream

`src/marine/api.py` → `ask_endpoint()`. It creates an `asyncio.Queue`, starts
`graph.ask_streaming()` as a task, and yields SSE frames as they arrive:
`start` → `agent`× → `chunk`× → `result` → `done`.

A fresh `ToolContext` is created **per request** — that object holds this question's
`EvidenceLedger`. Nothing is shared between questions.

### Step 2 — the Planner (44 ms, no model used)

`src/marine/agents/planner.py` → `make_plan()`.

It tries `fast_plan()` first: the question is Latin script, so

- `KEYWORDS[Intent.SAFETY]` matches "safe" → `intent = safety`
- `_find_location()` tries every 1–3 word span against the resolver and keeps the **best**
  match, not the first — so "kochi" wins over a weak fuzzy hit earlier in the sentence
- `tools/locations.py` → `resolve_location()` finds Kochi in `fixtures.HARBOURS` → (9.97, 76.28)
- `DAY_WORDS` matches "tomorrow", `PART_WORDS` matches "morning"

Result: a typed `Plan` object, in **1 ms of parsing** (44 ms is mostly Python import). No
LLM call, no token cost, no quota risk. **Most demo questions take this path.**

A follow-up ("and in the evening?") comes with a small note of the conversation that the page keeps.
`agents/conversation.py` fills in what the message leaves out, in plain code, and the page shows what
was carried over. No verdict is remembered: the engine runs again for every question.

If the fast path returns `None` (Indic script, odd phrasing), `llm_plan()` makes
**one** Gemini call that does language detection + translation + intent + field extraction in
a single JSON object, validated by Pydantic. If *that* fails too,
`agents/indic.py` → `indic_plan()` plans Tamil/Hindi/Malayalam deterministically from keyword
stems. Three layers, so a planner failure is not an answer failure.

Then `planner.tasks_for(plan)` emits the **typed task DAG**: for `safety` it is
`ocean` ∥ `geo` → `risk` → `synthesis`. Note the parallelism is *typed into the structure*,
not hoped for from a prompt.

### Step 3 — the fan-out (two specialists, concurrently)

`src/marine/graph.py` → `route()` returns `["ocean_weather", "geospatial"]`. LangGraph runs
both in the **same superstep**, so they execute concurrently.

**Ocean & Weather** — `agents/specialists.py` → `ocean_weather()`, 793 ms

```
specialists.ocean_weather()
├── tools/ocean.py  fan_out()                      ← asyncio.gather, 4 tools at once
│   ├── get_wave_forecast()      → chain "marine"  → sources/open_meteo.py OpenMeteoMarine
│   ├── get_wind_forecast()      → chain "weather" → sources/open_meteo.py OpenMeteoWeather
│   ├── get_visibility_forecast()→ chain "weather" (same URL — deduplicated, see below)
│   └── get_sea_state()          → chain "marine"  (same URL — deduplicated)
└── tools/hazards.py check_hazards()               ← asyncio.gather, 2 feeds at once
    ├── sources/gdacs.py   fetch_active_storms()   → geo/hazards.py cyclone_threat()
    └── sources/sachet.py  fetch_lightning_warnings() → geo/hazards.py nearest_lightning_warning()
```

Inside each source, `sources/base.py` runs the four-step chain:

| Step | What | Confidence | Note shown to user |
|---|---|---|---|
| 1 | Disk cache, within TTL (1 h) | **0.95** | none — this is "current" |
| 2 | Live HTTP, 2 s budget | **1.00** | none |
| 3 | Stale cache, any age | **0.70** | "network failed; serving cached data 4.2 h old" |
| 4 | Frozen snapshot in `data/snapshots/` | **0.50** | "served from frozen snapshot (kochi, 3 km away)" |

Two details worth knowing because they're the kind of thing a sharp panellist spots:

- **Request deduplication.** Wind and visibility are different variables on the *same*
  Open-Meteo URL. `base.try_live()` keeps an `_inflight` dict of futures, so the second
  caller awaits the first request instead of firing a duplicate.
- **Circuit breaker.** `marine/net.py`. On a *connection-level* failure the host is skipped
  for 60 s, so a dead network costs one 2 s timeout, not one per source per question. A slow
  but reachable server (read timeout, HTTP 500) does **not** trip it — that is per-request
  trouble, not "the network is gone".

Every value returned becomes an `Observation` and goes into the ledger. 133 of them for this
question. Nothing returns a bare float.

**Geospatial & Boundary** — `agents/specialists.py` → `geospatial()`, 458 ms

```
tools/spatial.py get_pfz_advisory()  → sources/incois_pfz.py fetch_pfz()   (INCOIS GeoServer WFS)
                                     → geo/pfz.py nearest_zones()          (bearing + distance)
tools/spatial.py check_position()    → geo/boundaries.py position_status()  (point-in-polygon)
tools/spatial.py predict_boundary_crossing() → geo/boundaries.py predict_crossing()
```

Result: 3 fishing zones — 40.1 km WSW, 50.1 km SSW, 61.4 km NW — from the advisory dated
2026-12-05, and "inside Indian waters, nearest boundary …". These geometry numbers go into
the ledger too, so the answer can cite "40 km WSW" with provenance like any forecast value.

### Step 4 — the Risk engine (0.086 ms)

`agents/specialists.py` → `risk()` → `tools/safety.py` → `assess_sailing_risk()` →
`risk/rules.py` → `evaluate()`.

`tools/safety.py` → `inputs_from_ledger()` reads the **worst case over the window** out of
the ledger: max wave height, max wind, max gust, max CAPE, *min* visibility, the wave period
at the hour of the highest wave (so steepness is never computed from two different hours).

`risk/rules.py` → `evaluate()` then grades **7 parameters** against
`risk/thresholds.py → TABLES[vessel_class]`:

| # | Parameter | Source of the number | Today's value | Level |
|---|---|---|---|---|
| 1 | wave height | Open-Meteo marine | 0.34 m | GO (< 1.5 m) |
| 2 | wind (gusts escalate) | Open-Meteo weather | 2.7 kt | GO (< 19 kt) |
| 3 | steepness Hs/T² | computed, 0.34 m / 8.55 s² | 0.0047 m/s² | GO (< 0.04) |
| 4 | visibility | Open-Meteo weather | 9.68 km | GO (> 5 km) |
| 5 | lightning | NDMA SACHET warnings + model proxy | no warning near | GO |
| 6 | cyclone | GDACS cone + wind field | no cone intersects | GO |
| 7 | boundary | Marine Regions EEZ/IMBL | inside Indian waters | GO |

Then: **`worst = max(levels)`. Worst-of wins. Never averaged.** One do-not-sail parameter
makes the whole verdict do-not-sail however benign the other six are. And a missing
*critical* parameter (wave height or wind) can never produce GO — the status becomes
`insufficient_data` and the level is floored at CAUTION.

**0.086 ms against a 50 ms budget.** It is 400 lines of `if` statements over seven floats.
That is the point, not a shortcoming: it is auditable, unit-testable, and identical every
time.

### Step 5 — Synthesis & Verify

`agents/synthesis.py`. Two halves.

**`build_brief()`** compresses everything the specialists found into one `Brief` object. The
brief is the model's **entire world** — it sees nothing else, no raw ledger, no internet. It
also collects `allowed_numbers`: every ledger value, every threshold, the window hours, the
grid distances, even the fetch ages rounded exactly as printed.

**`draft()`** streams one Gemini call with `SYNTHESIS_SYSTEM`, a 10-rule prompt whose first
two rules are: *the verdict is final, never soften it* and *use only numbers that appear in
the BRIEF*.

**`verify()`** then scans the draft. It normalises Devanagari/Tamil/Malayalam/Telugu/
Kannada/Gujarati/Bengali/Odia digits to Latin, strips dates and clock times (not
measurements), and checks every remaining number against `allowed_numbers`. It also catches
*contradictions*: the word "safe" when the verdict is DO NOT SAIL, or any verdict word at all
when no verdict was computed.

- Draft clean → ship it (`source: "llm"`).
- Draft has an invented number → **one corrective retry**, telling the model exactly which
  numbers were rejected (`source: "llm_retry"`). The UI is sent a `RESET` sentinel so the bad
  draft disappears from the screen.
- Still bad, or no model at all → **the deterministic template ships instead**
  (`source: "template_fallback"`), in Tamil, Hindi or Malayalam if that is what was asked
  (`agents/localize.py`, 931 lines of hand-written localised templates), else English.

In today's trace there was no model (`llm=None`), so the template answered in **1 ms** and
verified clean. With Gemini it is ~700 ms to first token.

### Step 6 — back to the screen

`api.py` → `_result_payload()` assembles one JSON object: the plan, the answer text, the
verdict **from the engine**, the whole ledger, the degradation banners, the gaps, the agent
timings, and the map geometry (PFZ lines, bearings, the projected track, the route).

- `web/src/components/Verdict.tsx` renders the badge from `verdict.label` —
  **never parsed from the answer text**, so prose cannot soften it.
- `web/src/components/Ledger.tsx` renders every observation with its freshness class; the
  rows the verdict actually cited are highlighted.
- `web/src/components/MapView.tsx` sets the GeoJSON on 12 MapLibre layers.
- `web/src/components/AgentTrace.tsx` shows the per-agent timings live as they stream in.

---

## 4 · The second pipeline — the route question

*"What is the best route from Kochi to the fishing zone?"* — traced live today:

```
planner        done       59 ms   fast_path; intent=route
geospatial     done      245 ms   3 PFZ; route 34.8 km to PFZ #1 (114 ms A* search)
ocean_weather  done      164 ms   13 variables (warm cache)
risk_engine    done        1 ms   GO; engine 0.059 ms
total          done      311 ms
ledger: 145 observations, 0 missing
```

What `tools/route.py → plan_sea_route()` does:

1. `geo/route.py → route_bbox()` draws a box around the trip with ≥ 0.3° padding (room to go
   round a headland).
2. **One** Open-Meteo request fetches a **whole grid** of up to 300 forecast nodes at 0.1°
   spacing — not one request per node. Each node is reduced to its worst over the departure
   window.
3. `geo/route.py → build_grid()` builds a **~2 km (0.02°) cell grid** and marks each cell:
   inside India's EEZ? on land? ≥ 2 km from every IMBL? A cell counts as land if land touches
   **any part of it**, not just its centre — otherwise a 2 km cell steps straight over the
   Dhanushkodi spit, which is under 1 km wide.
4. `hazard_mask()` marks cells already at do-not-sail level for this boat.
5. **A\*** (`astar()`), 8-connected:
   - **cost** `g` = travel time × sea penalty. Travel time accounts for the current along the
     heading (helping or hindering). The penalty (≥ 1) grows with wave height, wind and
     steepness *relative to this vessel's caution thresholds*, and grows more when the sea is
     on the bow than astern (`_headness`).
   - **heuristic** `h` = great-circle distance ÷ (boat speed + strongest current). This is
     **admissible** — it can never overestimate, because every penalty multiplier is ≥ 1, so
     no real path can be faster than distance ÷ max possible speed. Admissible ⇒ A* returns
     the optimal path.
6. `smooth()` does string-pulling: skip waypoints while the straight shortcut stays legal
   water. Each shortcut is checked against the **exact coastline**, not the grid, so smoothing
   can never cut across a spit narrower than a cell.
7. Two attempts: first avoiding hazard cells entirely; if no route exists, through them —
   and then the answer says so and the engine grades it.
8. The conditions at every node the route passes are written to the ledger as `route_*`
   variables, and `tools/safety.py → merge_route_conditions()` raises the verdict's wave and
   wind to the **worst point anywhere on the route** when that is worse than the harbour. So
   the verdict covers the whole trip, not just the departure point.

**If they ask "why is the route 34.8 km when you said the zone is 40.1 km away?"** — the
40.1 km is measured from Kochi's harbour coordinate, which sits inside the backwaters. The
route begins at the nearest *navigable* cell that actually connects to open water, about 5 km
out. Both route and straight-line figures are quoted from that point, which is why they
agree with each other and not with the harbour bearing.

---

## 5 · Where every number comes from

| Source | What we take | Access | Status (verified) |
|---|---|---|---|
| **Open-Meteo** marine + forecast | waves, swell, period, direction, wind, gusts, visibility, SST, currents, CAPE, weather code | free, **no key**, 250–1300 ms | ✅ the reliability floor; backs every chain |
| **INCOIS PFZ** (GeoServer WFS) | the official Potential Fishing Zone advisory as GeoJSON | open, undocumented endpoint, 1–8 s, 1.1 MB | ✅ the only PFZ source — we consume it, never model it |
| **INCOIS landing centres** | 1 223 named landing centres + 14 PFZ sector polygons | static, committed | ✅ the location resolver |
| **Marine Regions (VLIZ)** | India's EEZ polygon (mainland + Lakshadweep + Andaman & Nicobar) and 32 boundary lines | static, committed | ✅ never fetched at runtime |
| **Natural Earth 1:10m** | land + minor islands, clipped to the region | static, public domain, 0.28 MB | ✅ the route land mask |
| **GDACS** (UN/EU) | tropical cyclone forecast cone, ≥ 60 km/h wind field per forecast hour, track | free, **no key** | ✅ the cyclone source |
| **NDMA SACHET** | official lightning / thunderstorm warnings (CAP) from IMD offices and state authorities | free, **no key** | ✅ the lightning source |
| **NOAA CoastWatch VIIRS** | daily chlorophyll-a, ~4 km, gap-filled | free, needs a real User-Agent | ✅ the Copernicus substitute |
| **INCOIS ERDDAP Argo** | 5 m temperature, 1° grid, 10-day | open | ⚠️ coarse and ~6 weeks behind — a weak cross-check, and the ledger says so |
| IMD `api.imd.gov.in` | — | needs a key | ❌ 401 "API key missing"; GDACS + SACHET cover cyclone and lightning instead |
| Copernicus Marine | — | needs a free account | ❌ not wired in; NOAA covers chlorophyll |

**Everything runs on zero budget.** No paid key anywhere, no map token (MapLibre + OSM
raster tiles rather than Mapbox — one less thing that can fail in a demo).

### The offline fallback

`data/snapshots/` holds a frozen copy for all 5 test harbours **plus the Gulf of Mannar**
(4 sources each, all HTTP 200, taken 2026-11-13) and the global PFZ advisory. With the wifi
off the system answers from this and says *"served from frozen snapshot, network
unavailable"*, with confidence dropped to 0.50.

Two sources are **deliberately never served from the snapshot**: cyclones (`MAX_AGE` 6 h) and
lightning warnings (`MAX_AGE` 45 min). *"No cyclone"* from last month is not evidence. Past
that age the feed counts as unavailable and the verdict says the check could not be made.

---

## 6 · "Which code does this?" — feature to file

If they point at the screen during the demo:

| What they point at | File | Function |
|---|---|---|
| The coloured GO / DO NOT SAIL card | `risk/rules.py` → `web/src/components/Verdict.tsx` | `evaluate()` |
| The 7-parameter table inside it | `risk/rules.py` + `risk/thresholds.py` | `_band_verdict()`, `TABLES` |
| The evidence ledger panel | `ledger.py` → `web/src/components/Ledger.tsx` | `EvidenceLedger`, `freshness()` |
| "fetched 4 min ago" vs "stored snapshot" | `web/src/components/Ledger.tsx` | `freshness()` |
| The Tamil / Hindi answer | `agents/synthesis.py`, `agents/localize.py` | `draft()`, `localized_template()` |
| "all numbers verified against the ledger" | `agents/synthesis.py` | `verify()` |
| Green fishing zones on the map | `sources/incois_pfz.py` + `geo/pfz.py` | `fetch_pfz()`, `nearest_zones()` |
| "PFZ #1 · 40 km WSW" label | `geo/pfz.py` | `nearest_zones()` |
| Orange dashed boundary lines | `data/static/india_eez_boundaries.geojson` → `api.py` | `static_geo()` |
| The blue projected track + red crossing dot | `geo/boundaries.py` | `predict_crossing()` |
| The purple route and the grey dashed straight line | `geo/route.py` + `tools/route.py` | `astar()`, `plan_sea_route()` |
| "cyclone check: …" line | `sources/gdacs.py` + `geo/hazards.py` | `fetch_active_storms()`, `cyclone_threat()` |
| "lightning check: …" line | `sources/sachet.py` + `geo/hazards.py` | `fetch_lightning_warnings()`, `nearest_lightning_warning()` |
| The per-agent timings strip | `graph.py` → `AgentTrace.tsx` | `_ev()`, `ask_streaming()` |
| The amber "deterministic mode" banner | `net.py` + `api.py /health` | `down_hosts()` |
| The yellow "data is not current" banner | `ledger.py` | `sources()`, `degraded()` |
| The Question bank panel | `api.py /question-bank` → `QuestionBank.tsx` | — |
| The boat-size dropdown | `risk/thresholds.py` | `VesselClass`, `TABLES` |

---

## 7 · The four agents (and why not nine)

The problem statement lists nine *roles*. Those are **capabilities, not processes**. Nine
sequential LLM agents is roughly 40 s per answer, which looks broken regardless of quality.
We implement four specialists, and three of them contain no model at all.

| Agent | File | Model? | Owns |
|---|---|---|---|
| **Planner** | `agents/planner.py` | the only free-form LLM step | language, translation, intent, location, window, vessel, heading → a typed task DAG |
| **Ocean & Weather** | `agents/specialists.py` → `ocean_weather()` | no | reconciling sources, interpolating to the point, flagging disagreement rather than averaging |
| **Geospatial & Boundary** | `agents/specialists.py` → `geospatial()` | no | point-in-polygon, **predictive** geofencing, A* route search |
| **Analytics & Causal** | `agents/specialists.py` → `analytics()` | no | chlorophyll z-score vs a 30-day baseline, mechanism named as hypothesis, never as cause |
| **Synthesis & Verify** | `agents/synthesis.py` | yes, constrained | draft the answer, then verify every number against the ledger |

The missing capabilities from the nine-role list live in the tool belt as ordinary Python —
which is exactly where a capability belongs when it does not need to reason.

**The load-bearing line** is between the specialists and the risk engine. Above it, models
plan and explain. Below it, ordinary Python fetches and decides. Latency, debuggability and
trustworthiness all follow from keeping that line clean.

---

## 8 · Evaluation — the numbers to quote

### Does the verdict actually work? (`docs/evaluation.md`)

92 mornings × 5 harbours = **460 harbour-mornings**, June–September 2026 (peak south-west
monsoon). Prediction = the verdict from the forecast available the evening before. Truth =
the same model's final analysis for that morning.

| Event | n | base rate | hits | misses | false alarms | hit rate | false-alarm ratio |
|---|---|---|---|---|---|---|---|
| DO NOT SAIL, 1 day ahead | 460 | 7.2 % | 31 | 2 | 1 | **93.9 %** | **3.1 %** |
| CAUTION or worse, 1 day ahead | 460 | 47.0 % | 196 | 20 | 7 | **90.7 %** | **3.4 %** |

Three-way GO/CAUTION/NO-GO agreement at 1 day: **93.5 %**. Wave-height MAE 0.056 m.
**No dangerous morning was ever graded GO** — the two misses were both graded CAUTION. That
is precisely the behaviour the worst-of rule is designed to produce.

**Be ready to say what this is not:** truth here is the wave model's own analysis, not a
buoy. No INCOIS/NIOT buoy feed is publicly accessible to us. Against buoys the numbers would
be lower, and the gap is the forecast model's own coastal error. The same harness runs
unchanged the day a buoy feed is obtained. Say this before they ask it — it reads as rigour.

### Cyclone replay

The four north Indian Ocean storms since mid-2025, replayed through `geo/hazards.py`: all
**9 of 9** affected harbours got DO NOT SAIL **24–82 hours ahead**, none missed, one false
DO NOT SAIL.

We also *tried and rejected* widening the wind field by the mariner's 1-2-3 track-error
allowance: it caught no extra affected harbour and raised false DO NOT SAILs from 5 to 12,
one of them at Kochi, 495 km from a 65 km/h depression. That rejection is recorded in the
code comment and in `BUILD_LOG.md` Step 41. **Showing a rejected idea with its measurement is
worth more to a panel than showing only what worked.**

### The question bank

53 questions a fisherman would plausibly ask — English, Tamil, Hindi, Malayalam and
Latin-script Hindi, including deliberately off-topic ones. Used as a **test set, never as
training data**: train on it and you can no longer test with it.

| Run | Result |
|---|---|
| With the model | **53 / 53** understood and answered correctly, median ≈ 6 s |
| With the network blocked | **44 / 53** answered, all correct, median **0.15 s** |

The 9 it cannot answer offline are general explanations and off-topic questions, which
genuinely need a model — and it says so, in the asker's language.

### Tests

**157 test functions, 224 test cases**, all passing:

| File | Tests | Covers |
|---|---|---|
| `test_agents.py` | 36 | planner, specialists, synthesis, verifier |
| `test_risk.py` | 28 | the safety rules — the ones that matter most |
| `test_geo.py` | 22 | boundaries, EEZ, predictive crossing |
| `test_hazards.py` | 22 | cyclone and lightning geometry, with real advisories |
| `test_tools.py` | 17 | the tool belt, ledger writes |
| `test_indic.py` | 12 | deterministic Tamil/Hindi/Malayalam planning |
| `test_route.py` | 10 | A*, grid, smoothing, snapping |
| `test_net.py` | 6 | the circuit breaker |
| `test_eval.py` | 4 | the backtest harness |

---

## 9 · Latency

| Stage | Budget | Measured today |
|---|---|---|
| Language detect + plan | 600 ms | **44 ms** (fast path) |
| Tool fan-out, parallel, warm cache | 800 ms | **793 ms** |
| Risk engine | < 50 ms | **0.086 ms** |
| Synthesis, first token | 700 ms | ~700 ms with Gemini, **1 ms** template |
| **First token on screen** | **≈ 2.4 s** | **1.3 s** deterministic end-to-end |

---

## 10 · Likely panel questions

**"Is the AI deciding whether it's safe?"**
No. The verdict is computed by fixed rules in plain Python — `src/marine/risk/rules.py`, 0.086 ms,
28 unit tests. The model receives the finished verdict and explains it in the fisherman's
language. A second pass then rejects any number in that explanation that is not in the
evidence ledger. And the coloured badge on screen is rendered from the engine's verdict
field, never parsed from the text, so the prose physically cannot soften it.

**"What stops it hallucinating a wave height?"**
Three things, in layers. The model only ever sees the `Brief` — a compressed object of
facts — not the internet and not the raw ledger. `verify()` then scans its draft and matches
every number against the set of allowed values. If an unsupported number survives, one
corrective retry tells the model exactly which numbers were rejected; if it persists, the
deterministic template answer ships instead and the UI labels it as a template.

**"Where do the thresholds come from?"**
The traditional-craft limits — 2.5 m waves, 27 kt wind for do-not-sail — are the starting
values in the project specification. The motorised and mechanised tables are **our own
extrapolation and are labelled as unsourced on screen and in the code**. The calibration
target is INCOIS's Small Vessel Advisory Services Boat Safety Index, which we located and
which confirms our parameter choice — it uses wave height, **steepness** and directional
spread, which is why steepness is in our table. SVAS publishes no numeric thresholds, so
ours remain provisional and every verdict carries that word.

**"How is it 2 seconds when agentic systems take 40?"**
Four agents, not nine, and three of them have no model in them. One LLM call for the plan —
often zero, because the English fast path is deterministic — and one for the answer. Both
independent fetches run concurrently in the same LangGraph superstep, and the forecast grid
for a route is **one** HTTP request for 300 nodes rather than 300 requests.

**"What happens if INCOIS or the weather service is down?"**
Four steps: fresh cache, live network with a 2 s budget, stale cache of any age, then the
frozen snapshot. Confidence drops at each step — 0.95, 1.00, 0.70, 0.50 — and the answer
carries a banner naming which data is old. We rehearse with the wifi off. 44 of 53 bank
questions still answer, in 0.15 s.

**"How do you check cyclones and lightning without IMD?"**
Cyclones from **GDACS**, the UN/EU disaster alert system, which publishes each storm's
forecast cone and its ≥ 60 km/h wind field per forecast hour. Lightning from **NDMA
SACHET**, where IMD's own regional offices and the state disaster authorities publish their
thunderstorm warnings as machine-readable CAP alerts. Both free, both no key. If asked
further: GDACS carries JTWC's (US Navy) forecast for this basin rather than IMD's, and the
ledger names that; and SACHET's lightning alerts are official *forecasts* over a district for
the next few hours, so for a next-day window we fall back to the weather model's thunderstorm
signal, clearly labelled "proxy" on the card.

**"Why not train a model to predict fishing zones?"**
Because INCOIS already publishes an operational PFZ advisory validated against two decades of
catch data, and we would be replacing a validated product with an unvalidated one. Our
contribution is reasoning *over* it — bearing and distance from this fisherman's harbour, a
legal route to it, and whether the sea on the way is safe for his boat.

**"How do you know the Tamil is correct?"**
With the model, Gemini writes it and our checker verifies every number in it. Offline, the
Tamil comes from templates we wrote by hand — 931 lines in `agents/localize.py`. **A native
speaker still has to review those templates, and that is on our list.** (Say this plainly;
it is the honest answer and it is a small, bounded gap.)

**"Did you train on the question bank?"**
No, deliberately. If we trained on it we could no longer test with it. The bank checks
*understanding* — place, day, boat, language — and *behaviour* — that a verdict was produced,
that numbers were verified, that the reply came back in the right language. It does not check
fixed answer text, because tomorrow's sea is different.

**"What does it not do yet?"** *(only if asked — see below)*

- Lightning is official warnings, a district-level forecast for the next few hours, not a
  record of individual strike locations.
- No speech input. The accessibility argument is real, but Tamil ASR over engine noise fails,
  and a failed voice demo costs more than no voice demo.
- The coastline is a 1:10 million map, not a navigation chart — the route says so in its own
  output.
- The larger-boat thresholds are unsourced, and the screen says so.

---

## 11 · The five rules (the design constraints, in case they ask how you kept it coherent)

1. **A language model never decides whether it is safe to go to sea.** Verdicts come from
   `risk/`: plain Python, deterministic, unit-tested, under 50 ms.
2. **Every number that reaches the user is in the evidence ledger first.** No tool returns a
   bare float; the verifier strips anything not in the ledger.
3. **Cache first, network second, snapshot always available.** Degrade loudly — never hide it.
4. **Four agents. Not nine.** A missing capability belongs in the tool belt as ordinary Python.
5. **Never reimplement the PFZ product.** We consume INCOIS's validated advisory.

Each of these is a *falsifiable* claim about the code, which is why they are worth stating:
you can open any file and check.

---

## 12 · Before you walk in

```powershell
uv run pytest
```

```powershell
uv run uvicorn marine.api:app --port 8000
```

```powershell
cd web; npm run dev
```

Then: open http://localhost:5173, check the status dot is **green** and reads "model: gemini",
and ask the first demo question once to warm the cache (INCOIS's PFZ server is slow on the
first fetch of the day). Full run sheet in `docs/demo-script.md`.

**Things to have open in tabs:** `docs/question_bank_results.md` (the 53/53 run),
`docs/question_bank_offline.md` (the wifi-off run), `docs/evaluation.md` (the 92-day backtest).

**The two sentences to open with:** *"A fisherman asks one question in his own language. The
coloured card is the verdict — and it comes from a rule engine, plain code with fixed limits,
not from the AI. The AI only writes the sentence that explains it."*
