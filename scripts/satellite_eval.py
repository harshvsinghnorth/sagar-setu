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

CSV = EVAL_DIR / "satellite_passes.csv"
RAW = EVAL_DIR / "satellite.json"
OUT = ROOT / "docs" / "evaluation-satellite.md"
START, END = "2025-11-20", "2026-12-20"

# The limit before 2026-12-25, a starting value with no source (BUILD_LOG Step 51).
OLD_LIMIT_M = 2.5


def pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.1f}%"


def old_and_new(passes: list[Pass]) -> dict[str, dict[str, int]]:
    """What a day-ahead warning at the old limit and at the engine's limit would each have done."""
    ps = [p for p in passes if p.forecast.get(1) is not None]
    out = {}
    for limit in (OLD_LIMIT_M, WAVE_BAND.no_go):
        warned = [p for p in ps if p.forecast[1] >= limit]
        out[f"{limit:.1f}"] = {
            "warnings": len(warned),
            "seas_2_5_m": sum(p.hs >= 2.5 for p in ps),
            "seas_2_5_m_warned": sum(p.hs >= 2.5 for p in warned),
            "seas_2_0_m": sum(p.hs >= 2.0 for p in ps),
            "seas_2_0_m_warned": sum(p.hs >= 2.0 for p in warned),
            "warned_below_2_0_m": sum(p.hs < 2.0 for p in warned),
            "warned_below_1_5_m": sum(p.hs < 1.5 for p in warned),
        }
    return out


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
    f"| {{}} | passes | ≥ {WAVE_BAND.no_go} m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |",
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
    limits = old_and_new(passes)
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
                "old_and_new_limit": limits,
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
        f"| seas measured ≥ {WAVE_BAND.no_go} m | 1 day | 2 days | 3 days |",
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
        "## What moving the limit changed",
        "",
        f"The limit was {OLD_LIMIT_M} m, a starting value with no source. It is now {WAVE_BAND.no_go} m, the wave height that FAO's design category C allows for (sources in `src/marine/risk/thresholds.py`). It was not chosen from this data. The same day-ahead forecasts, judged at both:",
        "",
        "| limit | warnings | seas ≥ 2.5 m warned | seas ≥ 2.0 m warned | warned, but measured below 2.0 m | below 1.5 m |",
        "|---|---|---|---|---|---|",
    ]
    for thr, e in limits.items():
        L.append(
            f"| {thr} m | {e['warnings']} | {e['seas_2_5_m_warned']} of {e['seas_2_5_m']} | "
            f"{e['seas_2_0_m_warned']} of {e['seas_2_0_m']} | {e['warned_below_2_0_m']} | {e['warned_below_1_5_m']} |"
        )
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
    print(json.dumps(limits, indent=0))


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
