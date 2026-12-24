"""Score the wave forecast against satellite measurements and write docs/evaluation-satellite.md.

  uv run python scripts/satellite_eval.py            # re-score the saved passes, offline
  uv run python scripts/satellite_eval.py --fetch    # download again (about 5 minutes)

The saved passes are committed: Open-Meteo's archive of past forecasts only reaches back to
20 November 2025, so the sample cannot be assumed to be downloadable for ever.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path
from statistics import fmean

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marine.config import ROOT, settings  # noqa: E402
from marine.eval.backtest import EVAL_DIR, metrics_dict  # noqa: E402
from marine.eval.satellite import (  # noqa: E402
    LEADS,
    PRODUCT,
    RADIUS_KM,
    SATELLITES,
    WAVE_BAND,
    Pass,
    add_forecasts,
    fetch_passes,
    hit_rate_interval,
    load_passes,
    save_passes,
    score_lead,
    to_cases,
)
from marine.fixtures import HARBOURS  # noqa: E402
from marine.risk.thresholds import Band  # noqa: E402

CSV = EVAL_DIR / "satellite_passes.csv"
RAW = EVAL_DIR / "satellite.json"
OUT = ROOT / "docs" / "evaluation-satellite.md"
START, END = "2025-11-20", "2026-12-20"

# The first look at this data (BUILD_LOG Step 48) covered these dates and suggested warning at
# 2.4 m. That idea may only be judged on the other dates.
EXPLORED = ((date(2026, 6, 1), date(2026, 8, 31)), (date(2026, 10, 1), date(2026, 12, 20)))
EARLY_WARNING_M = 2.4


def pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.1f}%"


def explored(p: Pass) -> bool:
    return any(a <= p.time.date() <= b for a, b in EXPLORED)


def fetch() -> dict:
    if not (settings.copernicus_username and settings.copernicus_password):
        sys.exit("COPERNICUS_USERNAME / COPERNICUS_PASSWORD are not set in .env (free account).")
    t = time.perf_counter()
    passes, failures = fetch_passes(HARBOURS, START, END)
    print(f"{len(passes)} passes in {time.perf_counter() - t:.0f} s; {len(failures)} reads failed")
    for f in failures:
        print("  FAILED", f)
    passes = asyncio.run(add_forecasts(passes))
    save_passes(passes, CSV)
    print(f"forecasts added, saved to {CSV.name} after {time.perf_counter() - t:.0f} s")
    return {"from": START, "to": END, "failed_reads": failures}


def event_row(label: str, m: dict) -> str:
    e = m["no_go_event"]
    return (
        f"| {label} | {e['n']} | {e['hits'] + e['misses']} | {e['hits']} | {e['misses']} | "
        f"{e['false_alarms']} | {pct(e['hit_rate_pod'])} | {pct(e['false_alarm_ratio'])} | "
        f"{m['hs_mae_m']:.2f} m | {m['hs_bias_m']:+.2f} m |"
    )


HEAD = [
    "| {} | passes | ≥ 2.5 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |",
    "|---|---|---|---|---|---|---|---|---|---|",
]


def table(title: str, rows: list[tuple[str, list[Pass]]], lead: int = 1) -> list[str]:
    out = [HEAD[0].format(title), HEAD[1]]
    out += [event_row(k, metrics_dict(score_lead(ps, lead))) for k, ps in rows if ps]
    return out


def report(passes: list[Pass], meta: dict) -> None:
    by_lead = {n: metrics_dict(score_lead(passes, n)) for n in LEADS}
    d1 = by_lead[1]
    ev, conf = d1["no_go_event"], d1["confusion_truth_rows_forecast_cols"]
    rough = [p for p in passes if p.hs >= WAVE_BAND.no_go]
    interval = hit_rate_interval(to_cases(passes, 1))
    events = len({(p.harbour, p.time.date()) for p in rough})
    unseen = [p for p in passes if not explored(p)]
    early = Band(caution=WAVE_BAND.caution, no_go=EARLY_WARNING_M)
    trial = {
        name: {
            f"{thr:.1f}": metrics_dict(score_lead(ps, 1, band))["no_go_event"]
            for thr, band in ((WAVE_BAND.no_go, WAVE_BAND), (EARLY_WARNING_M, early))
        }
        for name, ps in (("explored", [p for p in passes if explored(p)]), ("unseen", unseen))
    }
    missed = [p for p in rough if p.forecast.get(1) is not None and p.forecast[1] < WAVE_BAND.no_go]
    worst = max(missed, key=lambda p: p.hs - p.forecast[1], default=None)
    sats = Counter(p.satellite for p in passes)
    months = sorted({p.time.strftime("%Y-%m") for p in passes})

    RAW.write_text(
        json.dumps(
            {
                **meta,
                "truth": f"satellite altimeter wave height, Copernicus {PRODUCT}",
                "radius_km": RADIUS_KM,
                "passes": len(passes),
                "by_lead_days": by_lead,
                "day_ahead_hit_rate_95_interval": interval,
                "harbour_days_at_or_above_limit": events,
                "earlier_warning_trial": trial,
                "passes_by_satellite": dict(sats),
            },
            indent=1,
        ),
        encoding="utf-8",
    )

    span = f"{passes[0].time:%d %b %Y} to {passes[-1].time:%d %b %Y}"
    ci = f" (95% interval {pct(interval[0])} to {pct(interval[1])})" if interval else ""
    L = [
        "# Sagar Setu — wave forecast against satellite measurements",
        "",
        "*Written by `scripts/satellite_eval.py`. Every pass: `data/eval/satellite_passes.csv`. Raw numbers: `data/eval/satellite.json`.*",
        "",
        "## What this adds",
        "",
        "[evaluation.md](evaluation.md) scores the forecast against the same model's later analysis. This page scores it against an independent instrument: radar altimeters on satellites, which measure wave height directly. No buoy data is needed.",
        "",
        f"**Measured:** Copernicus `{PRODUCT}` (free account), {len(sats)} satellites, {span}. One case is one satellite pass within {RADIUS_KM:.0f} km of a harbour, taken as the median of its samples.  ",
        "**Forecast:** Open-Meteo wave height issued 1, 2 or 3 days earlier, read at the same place and time.  ",
        f"**Event:** wave height at or above {WAVE_BAND.no_go} m, the traditional-craft DO NOT SAIL limit. The limit is the one in the risk engine.",
        "",
        "## Result, one day ahead",
        "",
        f"- **{ev['n']} passes.** The forecast was off by **{d1['hs_mae_m']:.2f} m** on average (bias {d1['hs_bias_m']:+.2f} m).",
        f"- **Dangerous seas:** {ev['hits']} of {ev['hits'] + ev['misses']} were forecast as dangerous, a hit rate of **{pct(ev['hit_rate_pod'])}**{ci}, with {ev['false_alarms']} false alarms.",
        f"- **The {ev['misses']} misses:** {conf['NO_GO']['CAUTION']} were forecast in the CAUTION band and {conf['NO_GO']['GO']} as GO.",
    ]
    if worst:
        L.append(
            f"- **Largest miss:** {worst.harbour.replace('_', ' ').title()}, {worst.time:%d %b %Y}: measured {worst.hs:.2f} m, forecast {worst.forecast[1]:.2f} m."
        )
    L += [
        f"- The dangerous passes fall on {events} separate harbour-days. The interval resamples whole harbour-weeks, because passes in one rough spell are not independent.",
        "",
        "| measured ↓ / forecast → | GO | CAUTION | DO NOT SAIL |",
        "|---|---|---|---|",
    ]
    for key, name in (("GO", "GO"), ("CAUTION", "CAUTION"), ("NO_GO", "DO NOT SAIL")):
        c = conf[key]
        L.append(f"| **{name}** | {c['GO']} | {c['CAUTION']} | {c['NO_GO']} |")
    L += ["", "## By how far ahead", "", HEAD[0].format("lead"), HEAD[1]]
    for n in LEADS:
        name = "0 (model's own analysis)" if n == 0 else f"{n} day{'s' if n > 1 else ''}"
        L.append(event_row(name, by_lead[n]))
    high = [p for p in rough if all(p.forecast.get(n) is not None for n in LEADS)]
    near = sum(p.forecast[1] >= WAVE_BAND.no_go - 0.2 for p in missed)
    L += [
        "",
        "### Why the 1-day row misses more than the 2-day row",
        "",
        f"The 1-day forecast is the more accurate of the two, but in rough seas it runs slightly low, and the limit is a hard line. {near} of the {len(missed)} misses were forecast within 0.2 m of it. Longer leads catch more by overshooting, which is why their false alarms are higher.",
        "",
        "| seas measured ≥ 2.5 m | 1 day | 2 days | 3 days |",
        "|---|---|---|---|",
        "| average forecast minus measured | "
        + " | ".join(f"{fmean(p.forecast[n] - p.hs for p in high):+.2f} m" for n in (1, 2, 3))
        + " |",
        "| average size of error | "
        + " | ".join(f"{fmean(abs(p.forecast[n] - p.hs) for p in high):.2f} m" for n in (1, 2, 3))
        + " |",
    ]
    L += ["", "## By harbour, one day ahead", ""]
    L += table(
        "harbour",
        [(h.replace("_", " ").title(), [p for p in passes if p.harbour == h]) for h in HARBOURS],
    )
    L += ["", "## By month, one day ahead", ""]
    L += table("month", [(m, [p for p in passes if p.time.strftime("%Y-%m") == m]) for m in months])
    L += ["", "## By satellite, one day ahead", ""]
    L += table(
        "satellite", [(v, [p for p in passes if p.satellite == k]) for k, v in SATELLITES.items()]
    )
    L += [
        "",
        f"## Would warning at {EARLY_WARNING_M} m be better?",
        "",
        f"A first look at Jun–Aug and Oct–Dec 2026 suggested treating a {EARLY_WARNING_M} m forecast as DO NOT SAIL. An idea found in some months has to be judged on others, so the two are kept apart. The engine has not been changed.",
        "",
        "| dates | forecast limit | caught | missed | false alarms |",
        "|---|---|---|---|---|",
    ]
    for name, label in (
        ("explored", "months that suggested it"),
        ("unseen", "months not looked at before"),
    ):
        for thr, e in trial[name].items():
            L.append(f"| {label} | {thr} m | {e['hits']} | {e['misses']} | {e['false_alarms']} |")
    seen = trial["unseen"][f"{WAVE_BAND.no_go:.1f}"]
    L += [
        "",
        f"The unseen months held only {seen['hits'] + seen['misses']} dangerous passes, too few to settle it either way. The limit stays where it is until there is more evidence or a sourced value.",
    ]
    L += ["", "## Limits of this check", ""]
    if failed := meta.get("failed_reads"):
        L.append(f"- **Incomplete:** {len(failed)} satellite reads failed: {'; '.join(failed)}")
    L += [
        f"- **Few dangerous seas.** {len(rough)} passes in 13 months, most of them at Veraval in July and August. The hit rate for any one other harbour or month rests on a handful of cases.",
        "- **Waves only.** The verdict also uses wind, steepness, visibility, lightning, cyclones and the border. This is not a hit rate for the whole verdict, and is not the same quantity as the figure in `evaluation.md`.",
        "- **Offshore.** An altimeter cannot measure right against the coast, so this describes the sea near the harbour, not the harbour mouth.",
        "- **Any hour.** A satellite passes when it passes, not at 05:00.",
        "- **The lead-0 row is not independent.** Wave models of this kind take in altimeter data to build their analysis. A forecast issued a day or more earlier cannot have used the pass it is scored against.",
        "",
        "Re-score with `uv run python scripts/satellite_eval.py`; add `--fetch` to download again.",
        "",
    ]
    OUT.write_text("\n".join(L), encoding="utf-8")
    print("\n".join(L[12:32]))
    print(json.dumps(trial, indent=0)[:1200])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fetch", action="store_true", help="download passes and forecasts again")
    args = ap.parse_args()
    if args.fetch or not CSV.exists():
        meta = fetch()
    else:
        old = json.loads(RAW.read_text(encoding="utf-8")) if RAW.exists() else {}
        meta = {k: old[k] for k in ("from", "to", "failed_reads") if k in old}
    report(load_passes(CSV), meta)


if __name__ == "__main__":
    main()
