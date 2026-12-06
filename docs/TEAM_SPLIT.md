# Sagar Setu — who owns what, for the final presentation

*Four people, four slices. Each slice is a coherent layer of the stack, not a scattered set
of files — so each person can answer any question about their part without needing to call
on someone else. Read your own section closely; skim the other three.*

**The rule for Q&A: whoever owns it, answers it. Nobody corrects a teammate mid-answer.**
If a question spans two areas, the person who owns the *decision* answers and names who will
add to it. Silence from three people while one answers reads as confidence; three people
jumping in reads as nobody being sure.

---

## The split at a glance

| | Owner | Slice | Files | Tests | Demo slot |
|---|---|---|---|---|---|
| **A** | Data & Evidence | where every number comes from, and how fresh it is | `sources/`, `net.py`, `ledger.py`, `api.py` | 23 | the ledger panel · the offline close |
| **B** | Safety & Hazards | what decides, and how well it works | `risk/`, `geo/hazards.py`, `gdacs.py`, `sachet.py`, `eval/` | 54 | the opening · the safety question |
| **C** | Geospatial & Routing | the map maths | `geo/`, `tools/spatial.py`, `tools/route.py`, `MapView.tsx` | 32 | fishing zones · route · border |
| **D** | Agents & Language | the AI part, and why it is small | `agents/`, `graph.py`, `web/App.tsx` | 48 | the Tamil round trip · question bank |

Test counts are uneven on purpose: A's layer is network I/O, which is tested through the
tools rather than directly. Do not pretend otherwise if asked — say it exactly that way.

---

## Everyone, without exception, must know

1. **The opening two sentences** (below). Any of you may be asked to start.
2. **The five rules.** They are the spine of the project and a panel loves a design
   constraint that is falsifiable.
3. **One sentence on each teammate's slice** — enough to say *"that's C's area, he'll take
   it"* without looking blank.
4. **The headline numbers:** 93.9 % hit rate on DO NOT SAIL a day ahead with a 3.1 % false
   alarm ratio; 224 tests; verdict computed in 0.086 ms; 53/53 question bank with the model,
   44/53 with the network off.

> **The opening:** *"A fisherman asks one question in his own language. The coloured card is
> the verdict — and it comes from a rule engine, plain code with fixed limits, not from the
> AI. The AI only writes the sentence that explains it."*

### The five rules

1. A language model never decides whether it is safe to go to sea. *(B and D own this)*
2. Every number that reaches the user is in the evidence ledger first. *(A owns this)*
3. Cache first, network second, snapshot always available — degrade loudly. *(A owns this)*
4. Four agents, not nine. *(D owns this)*
5. Never reimplement the PFZ product — we consume INCOIS's. *(C owns this)*

---

## A · Data & Evidence

> *"Every number on this screen knows where it came from, when it was measured, how far away
> the nearest data point was, and how old it is. If we could not get it, the answer says so."*

### You own

| Files | What |
|---|---|
| `sources/base.py` | the four-step chain, the disk cache, request deduplication |
| `sources/open_meteo.py` | waves, wind, visibility, SST, currents, CAPE — the reliability floor |
| `sources/incois_pfz.py` | the INCOIS fishing-zone advisory (the fetch; C owns the geometry) |
| `sources/noaa_chl.py`, `incois_erddap.py`, `imd.py` | chlorophyll, the Argo cross-check, the 401 on record |
| `net.py` | the per-host circuit breaker |
| `ledger.py` | `Observation`, `MissingObservation`, worst-of lookups |
| `api.py` | SSE streaming, the `/health` endpoint, the result payload |
| `web/src/components/Ledger.tsx` | the panel, and the freshness colours |
| `data/snapshots/`, `scripts/snapshot.py` | the offline fallback |

### Your killer fact

**Four steps, and the confidence drops at each one: 1.00 live → 0.95 fresh cache → 0.70 stale
cache → 0.50 snapshot.** The number on screen carries that confidence, and the banner names
which data is old. *A forecast fetched six minutes ago and one fetched six hours ago must not
look the same on screen.*

### Your demo slots

**During B's safety question** — point at the ledger panel on the right. "Every number in that
answer is a row here, with its source, the time it is valid for, how far the nearest grid
point is, and how fresh it is. The rows the verdict actually used are highlighted."

**The closing slot (the strongest minute in the demo)** — "Fishermen and demo rooms both have
bad networks. If the internet goes, it still answers, in Tamil and Hindi too. It uses its
stored copy, says so on screen, and plans and writes the answer without the AI. In our
wifi-off rehearsal it answered 44 of 53 questions, all correctly."

### Three questions you must answer cold

**"What happens if INCOIS goes down mid-demo?"**
Fresh cache first, then live with a 2 s budget, then a stale cache of any age, then the frozen
snapshot in `data/snapshots/`. Confidence drops at each step and a yellow banner names which
data is stored. The snapshot covers all five test harbours plus the Gulf of Mannar, four
sources each, taken 13 November.

**"Doesn't a dead network make every question slow?"**
No — `net.py` is a per-host circuit breaker. After a *connection-level* failure the host is
skipped for 60 seconds, so a dead network costs one 2 s timeout, not one per source per
question. A slow-but-reachable server — a read timeout or an HTTP 500 — deliberately does not
trip it, because that is per-request trouble, not "the network is gone".

**"You serve a cached cyclone report from last month and call it safe?"**
No, and this is deliberate. Cyclones and lightning warnings are the two sources that may
**never** come from the snapshot, and never from a cache older than 6 hours and 45 minutes
respectively. *"No cyclone" from last month is not evidence.* Past that age the feed counts as
unavailable and the verdict says the check could not be made.

---

## B · Safety & Hazards

> *"The verdict is 400 lines of plain Python over seven numbers. It runs in under a
> millisecond, it has 54 unit tests behind it, and no language model can see it."*

### You own

| Files | What |
|---|---|
| `risk/rules.py` | `evaluate()` — the seven parameters and worst-of |
| `risk/thresholds.py` | the three vessel tables, and the calibration status |
| `sources/gdacs.py` | tropical cyclones — cone, wind field, track |
| `sources/sachet.py` | NDMA official lightning / thunderstorm warnings |
| `geo/hazards.py` | `cyclone_threat()`, `nearest_lightning_warning()` |
| `tools/hazards.py`, `tools/safety.py` | the checks, and reading worst-case values out of the ledger |
| `eval/backtest.py`, `docs/evaluation.md` | the 92-day backtest |

### Your killer fact

**Worst-of wins. Never averaged.** One do-not-sail parameter makes the whole verdict
do-not-sail however benign the other six look. *Averaging across six parameters is how you
write a system that sends someone out under a thunderhead because the waves were calm.* And a
missing critical parameter — wave height or wind — can never produce GO; the status becomes
`insufficient_data` and the level is floored at CAUTION.

### Your demo slots

**The opening and the first question** (*"Is it safe to go out from Kochi tomorrow morning?"*).
Say the opening two sentences, then walk the verdict card: the badge, the seven parameters
each with the limit it was judged against, the engine time. Then hand to A for the ledger.

### Three questions you must answer cold

**"Where do these thresholds come from?"**
The traditional-craft limits — 2.5 m waves, 27 knots for do-not-sail — are the starting values
in the project specification. **The motorised and mechanised tables are our own extrapolation
and are labelled unsourced on screen and in the code.** Our calibration target is INCOIS's
Small Vessel Advisory Services Boat Safety Index, which we located and which validates our
parameter *choice* — it uses wave height, steepness and directional spread, which is why
steepness is in our table. SVAS publishes no numeric thresholds, so ours stay provisional and
every verdict says the word.

**"How well does the verdict actually work?"**
460 harbour-mornings across five harbours over the peak monsoon. Day-ahead DO NOT SAIL: 93.9 %
hit rate, 3.1 % false-alarm ratio, and **no dangerous morning was ever graded GO** — the two
misses were graded CAUTION. Then volunteer the limit before they ask: truth there is the wave
model's own final analysis, not a buoy, because no public INCOIS or NIOT buoy feed is
accessible to us. The same harness runs unchanged the day one is.

**"How do you check cyclones and lightning without an IMD key?"**
Cyclones from **GDACS**, the UN/EU disaster alert system, which publishes each storm's forecast
cone and its ≥ 60 km/h wind field per forecast hour. Lightning from **NDMA SACHET**, where
IMD's own regional offices and the state disaster authorities publish their thunderstorm
warnings as machine-readable CAP alerts. Both free, both no key. We replayed the four Bay of
Bengal storms since mid-2025: all 9 affected harbours got DO NOT SAIL 24 to 82 hours ahead,
none missed, one false alarm.

### Your bonus card — the rejected experiment

Keep this in your pocket; a panel values it more than another success. *"We tried widening the
cyclone wind field by the mariner's 1-2-3 track-error allowance. Measured over the same four
storms it caught no extra affected harbour and raised false do-not-sails from 5 to 12, one of
them at Kochi, 495 km from a depression. So we rejected it, and the rejection is recorded in
the code and the build log."*

---

## C · Geospatial & Routing

> *"Everything on the map is computed, not drawn. The bearing to the fishing zone, the
> distance to the Sri Lanka line, the minute you would cross it, and a route that stays
> legal — all of it is geometry over static boundary data."*

### You own

| Files | What |
|---|---|
| `geo/route.py` | the ~2 km grid, A*, the cost function, string-pulling |
| `geo/boundaries.py` | EEZ / IMBL point-in-polygon, `predict_crossing()` |
| `geo/pfz.py` | bearing and distance to INCOIS's fishing-zone lines |
| `geo/land.py`, `geo/geodesy.py` | the Natural Earth land mask, great-circle maths |
| `tools/spatial.py`, `tools/route.py` | the tools, and the forecast grid fetch |
| `tools/locations.py` | 1 223 landing centres, aliases, Indic place names |
| `data/static/` | EEZ polygons, 32 boundary lines, the coastline |
| `web/src/components/MapView.tsx` | the twelve map layers |

### Your killer fact

**The A\* heuristic is provably admissible**, so the route is the *optimal* one, not just a
route. `h` = great-circle distance ÷ (boat speed + strongest current). Every cost penalty in
the cost function is ≥ 1 by construction, so no real path can beat that bound — which is
exactly the condition for A* to return the optimum. Say it in one breath; it is the sharpest
single sentence any of you has.

### Your demo slots

**Fishing zones** — the green lines are INCOIS's official advisory. *"We use it, we don't
predict fish ourselves."* What we add is the bearing and distance from this fisherman's
harbour, and now the way to get there.

**The route** — the purple line and the grey dashed straight line. It stays inside India's
EEZ, at least 2 km off every maritime boundary, off land, and around any water already too
rough for this boat. Then the whole route goes through the risk engine, not just the harbour.

**The border** — *"Fishermen are arrested on this line every year. The system projects his
course forward and warns before the crossing, not after."*

### Three questions you must answer cold

**"Why is the route 34.8 km when the label says the zone is 40.1 km away?"**
The 40.1 km is measured from Kochi's harbour coordinate, which sits inside the backwaters. The
route begins at the nearest navigable cell that actually connects to open water, about 5 km
out, and both the route and the straight-line comparison are quoted from there. *(Know this
cold — it is the most likely "gotcha" in the whole demo.)*

**"How accurate is the coastline? Would you navigate on this?"**
No, and the system says so in its own output: *"advisory only — the coastline is approximate
and shallow water and sandbanks are not modelled; this is not a navigation chart."* It is
Natural Earth at 1:10 million. It is fine enough to route around the Dhanushkodi spit — we
mark a cell as land if land touches *any* part of it, not just its centre, because that spit
is under 1 km wide and a 2 km cell would otherwise step straight over it. It is not fine
enough for the Pamban channel, and the answer says that too.

**"What stops the route cutting the corner across land when you smooth it?"**
String-pulling skips a waypoint only when the straight shortcut is checked against the **exact
coastline geometry**, not against the grid. So smoothing can never shortcut across a strip
narrower than a cell.

---

## D · Agents, Language & Interface

> *"There are four agents, and three of them contain no model at all. The model plans the
> question and writes the answer. It is deliberately the smallest part of the system."*

### You own

| Files | What |
|---|---|
| `agents/planner.py` | the English fast path, the LLM path, the typed task DAG |
| `agents/specialists.py` | the three Python specialists |
| `agents/synthesis.py` | `build_brief()`, `draft()`, **`verify()`** |
| `agents/localize.py` | 931 lines of Tamil / Hindi / Malayalam templates |
| `agents/indic.py` | deterministic Indic planning with no model |
| `agents/llm.py` | the provider interface, model fallback, quota parking |
| `graph.py` | the LangGraph state machine and the parallel fan-out |
| `web/src/App.tsx`, `QuestionBank.tsx`, `AgentTrace.tsx`, `Verdict.tsx` | the interface |
| `data/question_bank/` | the 53-question test set |

### Your killer fact

**`verify()`.** The model's draft is scanned, Indic digits are normalised to Latin, dates and
clock times are stripped because they are not measurements, and **every remaining number must
be in the evidence ledger.** An invented number gets one corrective retry that tells the model
exactly which numbers were rejected; if it persists, the deterministic template answer ships
instead and the interface labels it as a template. The verifier also catches *contradictions* —
the word "safe" when the verdict is DO NOT SAIL, or any verdict word at all when no verdict
was computed.

### Your demo slots

**The Tamil question** — *"Same pipeline. The question is in Tamil, the answer comes back in
Tamil, and the verdict was computed in exactly the same way."* Point at the grey meta line:
language detected, intent, whether the plan was deterministic or model, and "all numbers
verified against the ledger".

**The question bank** — 53 questions a fisherman would ask, in five language styles, including
off-topic ones. *"We use it as a test, not as training data."*

### Three questions you must answer cold

**"Why four agents? The problem statement lists nine."**
Those nine are *capabilities, not processes*. Nine sequential LLM agents is about 40 seconds
per answer, which looks broken regardless of quality. We implement four specialists and three
of them contain no model. The missing capabilities live in the tool belt as ordinary Python —
which is where a capability belongs when it does not need to reason. We answer in 1.3 seconds.

**"How does it understand Tamil without a translation API?"**
Three layers. English questions in common shapes are parsed deterministically in about a
millisecond — no model call at all. Anything else goes to one Gemini call that does language
detection, translation, intent and field extraction in a single validated JSON object. If that
is unreachable, `indic.py` plans Tamil, Hindi and Malayalam deterministically from keyword
stems — it matches on *stems* because those languages attach case endings to the word, so
"இராமேஸ்வரத்தில்" still contains "இராமேஸ்வர". A planner failure is never an answer failure.

**"Did you train the model on your question bank?"**
No, deliberately — train on it and we could no longer test with it. The bank checks
*understanding*, meaning place, day, boat and language, and *behaviour*, meaning a verdict was
produced, numbers were verified, and the reply came back in the right language. It does not
check fixed answer text, because tomorrow's sea is different.

### The one you must not fumble

If asked *"so the AI does decide, it just explains afterwards?"* — **no.** The verdict object
is computed before the model is called, and it is passed to the model as a finished fact. The
coloured badge on screen is rendered from the engine's verdict field, **never parsed from the
answer text**, so the prose physically cannot soften it. If the prose contradicts the verdict,
the verifier rejects the prose — not the verdict.

---

## The demo running order

About 8 minutes, then questions. Hand over by name, not by drifting.

| | Minutes | Who | What |
|---|---|---|---|
| 1 | 0:00–1:30 | **B** | The opening two sentences. *"Is it safe to go out from Kochi tomorrow morning?"* The verdict card and the seven parameters. |
| 2 | 1:30–2:15 | **A** | The evidence ledger under that same answer. Freshness, sources, confidence. |
| 3 | 2:15–3:15 | **D** | The same question in Tamil. The meta line. |
| 4 | 3:15–5:15 | **C** | Fishing zones on the map → the route to the nearest one → the border warning from Rameswaram. |
| 5 | 5:15–6:15 | **D** | The question bank, 53 questions. Click one Hindi question live. |
| 6 | 6:15–7:15 | **B** | The evaluation: 460 harbour-mornings, 93.9 %, no rough morning graded GO. The cyclone replay. |
| 7 | 7:15–8:15 | **A** | The network goes down. The offline close. |

**Before the room, 15 minutes ahead:** start both servers, confirm the status dot is green and
reads "model: gemini", ask the first demo question once to warm the INCOIS cache, and open
`docs/question_bank_results.md`, `docs/question_bank_offline.md` and `docs/evaluation.md` in
tabs. Full run sheet in `docs/demo-script.md`.

---

## If something goes wrong on the day

| What you see | Who speaks | What to say |
|---|---|---|
| Red dot, *server not reachable* | **A** | Start it. Meanwhile show the recorded results tab. |
| Amber, *deterministic mode — model unreachable* | **D** | **"Carry on — this is the feature."** Answers come from templates; verdicts are unchanged. |
| *live data unreachable, using stored copy* | **A** | Point at the yellow banner. "It never hides that." |
| First answer takes 10 s+ | **A** | "First fetch of the day; the next comes from cache." Ask the next question. |
| It understood the wrong place | **D** | Show the grey meta line — what it understood — then rephrase with the harbour name. |
| No fishing zones near that harbour | **C** | "INCOIS hasn't issued an advisory near this point today. It shows the date and flags it rather than passing old zones off as today's." |

**The thing that matters most:** if a number on screen looks wrong to you mid-demo, do not
explain it away. Say *"let me check that in the ledger"* and open the panel. The whole design
of this project is that you can. Using it in front of them is a better demonstration than any
slide.
