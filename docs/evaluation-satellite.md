# Sagar Setu — wave forecast against satellite measurements

*Written by `scripts/satellite_eval.py`. Every pass: `data/eval/satellite_passes.csv`. Raw numbers: `data/eval/satellite.json`.*

## What this adds

[evaluation.md](evaluation.md) scores the forecast against the same model's later analysis. This page scores it against an independent instrument: radar altimeters on satellites, which measure wave height directly. No buoy data is needed.

**Measured:** Copernicus `WAVE_GLO_PHY_SWH_L3_NRT_014_001` (free account), 11 satellites, 20 Nov 2025 to 19 Dec 2026. One case is one satellite pass within 75 km of a harbour, taken as the median of its samples.  
**Forecast:** Open-Meteo wave height issued 1, 2 or 3 days earlier, read at the same place and time.  
**Event:** wave height at or above 2.0 m, the traditional-craft DO NOT SAIL limit. The limit is the one in the risk engine.

## Result, one day ahead

- **1376 passes.** The forecast was off by **0.14 m** on average (bias -0.02 m).
- **Dangerous seas:** 123 of 146 were forecast as dangerous, a hit rate of **84.2%** (95% interval 76.1% to 90.9%), with 14 false alarms.
- **The 23 misses:** 22 were forecast in the CAUTION band and 1 as GO.
- **Largest miss:** Port Blair, 21 Aug 2026: measured 2.36 m, forecast 1.74 m.
- The dangerous passes fall on 109 separate harbour-days. The interval resamples whole harbour-weeks, because passes in one rough spell are not independent.

| measured ↓ / forecast → | GO | CAUTION | DO NOT SAIL |
|---|---|---|---|
| **GO** | 1005 | 50 | 0 |
| **CAUTION** | 50 | 111 | 14 |
| **DO NOT SAIL** | 1 | 22 | 123 |

## By how far ahead

| lead | passes | ≥ 2.0 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| 0 (model's own analysis) | 1376 | 146 | 136 | 10 | 19 | 93.2% | 12.3% | 0.10 m | +0.03 m |
| 1 day | 1376 | 146 | 123 | 23 | 14 | 84.2% | 10.2% | 0.14 m | -0.02 m |
| 2 days | 1376 | 146 | 127 | 19 | 14 | 87.0% | 9.9% | 0.15 m | -0.02 m |
| 3 days | 1376 | 146 | 123 | 23 | 22 | 84.2% | 15.2% | 0.16 m | -0.02 m |

### Why the 1-day row misses more than the 2-day row

The 1-day forecast is the more accurate of the two, but in rough seas it runs slightly low, and the limit is a hard line. 17 of the 23 misses were forecast within 0.2 m of it. Longer leads catch more by overshooting, which is why their false alarms are higher.

| seas measured ≥ 2.0 m | 1 day | 2 days | 3 days |
|---|---|---|---|
| average forecast minus measured | -0.07 m | +0.01 m | +0.03 m |
| average size of error | 0.17 m | 0.20 m | 0.25 m |

## By harbour, one day ahead

| harbour | passes | ≥ 2.0 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| Kochi | 180 | 6 | 6 | 0 | 4 | 100.0% | 40.0% | 0.15 m | +0.11 m |
| Veraval | 379 | 79 | 72 | 7 | 2 | 91.1% | 2.7% | 0.11 m | -0.06 m |
| Chennai | 215 | 11 | 6 | 5 | 0 | 54.5% | 0.0% | 0.14 m | -0.08 m |
| Paradip | 265 | 28 | 23 | 5 | 5 | 82.1% | 17.9% | 0.13 m | +0.05 m |
| Port Blair | 337 | 22 | 16 | 6 | 3 | 72.7% | 15.8% | 0.16 m | -0.08 m |

## By month, one day ahead

| month | passes | ≥ 2.0 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| 2025-11 | 39 | 0 | 0 | 0 | 0 | — | — | 0.12 m | -0.03 m |
| 2025-12 | 113 | 3 | 3 | 0 | 0 | 100.0% | 0.0% | 0.14 m | -0.04 m |
| 2026-01 | 106 | 2 | 2 | 0 | 0 | 100.0% | 0.0% | 0.13 m | -0.04 m |
| 2026-02 | 98 | 0 | 0 | 0 | 0 | — | — | 0.11 m | -0.02 m |
| 2026-03 | 128 | 0 | 0 | 0 | 0 | — | — | 0.12 m | -0.05 m |
| 2026-04 | 120 | 2 | 2 | 0 | 0 | 100.0% | 0.0% | 0.11 m | -0.00 m |
| 2026-05 | 110 | 2 | 0 | 2 | 1 | 0.0% | 100.0% | 0.15 m | -0.02 m |
| 2026-06 | 103 | 20 | 16 | 4 | 2 | 80.0% | 11.1% | 0.14 m | -0.02 m |
| 2026-07 | 108 | 56 | 51 | 5 | 0 | 91.1% | 0.0% | 0.17 m | -0.02 m |
| 2026-08 | 96 | 41 | 36 | 5 | 10 | 87.8% | 21.7% | 0.17 m | -0.03 m |
| 2026-09 | 102 | 13 | 8 | 5 | 1 | 61.5% | 11.1% | 0.16 m | -0.00 m |
| 2026-10 | 92 | 4 | 3 | 1 | 0 | 75.0% | 0.0% | 0.12 m | -0.01 m |
| 2026-11 | 101 | 3 | 2 | 1 | 0 | 66.7% | 0.0% | 0.12 m | -0.02 m |
| 2026-12 | 60 | 0 | 0 | 0 | 0 | — | — | 0.13 m | -0.04 m |

## By satellite, one day ahead

| satellite | passes | ≥ 2.0 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| SARAL/AltiKa (ISRO–CNES) | 106 | 13 | 12 | 1 | 1 | 92.3% | 7.7% | 0.13 m | -0.01 m |
| CryoSat-2 | 161 | 21 | 17 | 4 | 2 | 81.0% | 10.5% | 0.13 m | -0.02 m |
| CFOSAT | 136 | 15 | 11 | 4 | 1 | 73.3% | 8.3% | 0.16 m | -0.12 m |
| HaiYang-2B | 210 | 22 | 16 | 6 | 2 | 72.7% | 11.1% | 0.12 m | -0.01 m |
| HaiYang-2C | 58 | 0 | 0 | 0 | 0 | — | — | 0.12 m | +0.01 m |
| Jason-3 | 157 | 17 | 13 | 4 | 0 | 76.5% | 0.0% | 0.14 m | +0.02 m |
| Sentinel-3A | 185 | 19 | 17 | 2 | 1 | 89.5% | 5.6% | 0.14 m | -0.02 m |
| Sentinel-3B | 137 | 12 | 11 | 1 | 3 | 91.7% | 21.4% | 0.15 m | -0.04 m |
| Sentinel-6A | 67 | 13 | 12 | 1 | 2 | 92.3% | 14.3% | 0.12 m | -0.03 m |
| Sentinel-6B | 2 | 0 | 0 | 0 | 0 | — | — | 0.21 m | -0.21 m |
| SWOT nadir | 157 | 14 | 14 | 0 | 2 | 100.0% | 12.5% | 0.14 m | -0.02 m |

## What moving the limit changed

The limit was 2.5 m, a starting value with no source. It is now 2.0 m, the wave height that FAO's design category C allows for (sources in `src/marine/risk/thresholds.py`). It was not chosen from this data. The same day-ahead forecasts, judged at both:

| limit | warnings | seas ≥ 2.5 m warned | seas ≥ 2.0 m warned | warned, but measured below 2.0 m | below 1.5 m |
|---|---|---|---|---|---|
| 2.5 m | 49 | 45 of 61 | 49 of 146 | 0 | 0 |
| 2.0 m | 137 | 61 of 61 | 123 of 146 | 14 | 0 |

## Limits of this check

- **Few dangerous seas.** 146 passes in 13 months, most of them at Veraval in July and August. The hit rate for any one other harbour or month rests on a handful of cases.
- **Waves only.** The verdict also uses wind, steepness, visibility, lightning, cyclones and the border. This is not a hit rate for the whole verdict, and is not the same quantity as the figure in `evaluation.md`.
- **Offshore.** An altimeter cannot measure right against the coast, so this describes the sea near the harbour, not the harbour mouth.
- **Any hour.** A satellite passes when it passes, not at 05:00.
- **The lead-0 row is not independent.** Wave models of this kind take in altimeter data to build their analysis. A forecast issued a day or more earlier cannot have used the pass it is scored against.

Re-score with `uv run python scripts/satellite_eval.py`; add `--fetch` to download again.
