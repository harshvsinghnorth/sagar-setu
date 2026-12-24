# Sagar Setu — wave forecast against satellite measurements

*Written by `scripts/satellite_eval.py`. Every pass: `data/eval/satellite_passes.csv`. Raw numbers: `data/eval/satellite.json`.*

## What this adds

[evaluation.md](evaluation.md) scores the forecast against the same model's later analysis. This page scores it against an independent instrument: radar altimeters on satellites, which measure wave height directly. No buoy data is needed.

**Measured:** Copernicus `WAVE_GLO_PHY_SWH_L3_NRT_014_001` (free account), 11 satellites, 20 Nov 2025 to 19 Dec 2026. One case is one satellite pass within 75 km of a harbour, taken as the median of its samples.  
**Forecast:** Open-Meteo wave height issued 1, 2 or 3 days earlier, read at the same place and time.  
**Event:** wave height at or above 2.5 m, the traditional-craft DO NOT SAIL limit. The limit is the one in the risk engine.

## Result, one day ahead

- **1376 passes.** The forecast was off by **0.14 m** on average (bias -0.02 m).
- **Dangerous seas:** 45 of 61 were forecast as dangerous, a hit rate of **73.8%** (95% interval 55.6% to 87.3%), with 4 false alarms.
- **The 16 misses:** 16 were forecast in the CAUTION band and 0 as GO.
- **Largest miss:** Paradip, 04 Jul 2026: measured 2.96 m, forecast 2.42 m.
- The dangerous passes fall on 48 separate harbour-days. The interval resamples whole harbour-weeks, because passes in one rough spell are not independent.

| measured ↓ / forecast → | GO | CAUTION | DO NOT SAIL |
|---|---|---|---|
| **GO** | 1005 | 50 | 0 |
| **CAUTION** | 51 | 205 | 4 |
| **DO NOT SAIL** | 0 | 16 | 45 |

## By how far ahead

| lead | passes | ≥ 2.5 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| 0 (model's own analysis) | 1376 | 61 | 55 | 6 | 6 | 90.2% | 9.8% | 0.10 m | +0.03 m |
| 1 day | 1376 | 61 | 45 | 16 | 4 | 73.8% | 8.2% | 0.14 m | -0.02 m |
| 2 days | 1376 | 61 | 52 | 9 | 16 | 85.2% | 23.5% | 0.15 m | -0.02 m |
| 3 days | 1376 | 61 | 49 | 12 | 20 | 80.3% | 29.0% | 0.16 m | -0.02 m |

### Why the 1-day row misses more than the 2-day row

The 1-day forecast is the more accurate of the two, but in rough seas it runs slightly low, and the limit is a hard line. 15 of the 16 misses were forecast within 0.2 m of it. Longer leads catch more by overshooting, which is why their false alarms are higher.

| seas measured ≥ 2.5 m | 1 day | 2 days | 3 days |
|---|---|---|---|
| average forecast minus measured | -0.07 m | +0.03 m | +0.02 m |
| average size of error | 0.17 m | 0.20 m | 0.25 m |

## By harbour, one day ahead

| harbour | passes | ≥ 2.5 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| Kochi | 180 | 0 | 0 | 0 | 0 | — | — | 0.15 m | +0.11 m |
| Veraval | 379 | 40 | 34 | 6 | 2 | 85.0% | 5.6% | 0.11 m | -0.06 m |
| Chennai | 215 | 3 | 0 | 3 | 0 | 0.0% | — | 0.14 m | -0.08 m |
| Paradip | 265 | 12 | 6 | 6 | 1 | 50.0% | 14.3% | 0.13 m | +0.05 m |
| Port Blair | 337 | 6 | 5 | 1 | 1 | 83.3% | 16.7% | 0.16 m | -0.08 m |

## By month, one day ahead

| month | passes | ≥ 2.5 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| 2025-11 | 39 | 0 | 0 | 0 | 0 | — | — | 0.12 m | -0.03 m |
| 2025-12 | 113 | 1 | 0 | 1 | 0 | 0.0% | — | 0.14 m | -0.04 m |
| 2026-01 | 106 | 2 | 0 | 2 | 0 | 0.0% | — | 0.13 m | -0.04 m |
| 2026-02 | 98 | 0 | 0 | 0 | 0 | — | — | 0.11 m | -0.02 m |
| 2026-03 | 128 | 0 | 0 | 0 | 0 | — | — | 0.12 m | -0.05 m |
| 2026-04 | 120 | 1 | 0 | 1 | 0 | 0.0% | — | 0.11 m | -0.00 m |
| 2026-05 | 110 | 0 | 0 | 0 | 0 | — | — | 0.15 m | -0.02 m |
| 2026-06 | 103 | 2 | 1 | 1 | 0 | 50.0% | 0.0% | 0.14 m | -0.02 m |
| 2026-07 | 108 | 34 | 29 | 5 | 0 | 85.3% | 0.0% | 0.17 m | -0.02 m |
| 2026-08 | 96 | 16 | 13 | 3 | 3 | 81.2% | 18.8% | 0.17 m | -0.03 m |
| 2026-09 | 102 | 2 | 1 | 1 | 1 | 50.0% | 50.0% | 0.16 m | -0.00 m |
| 2026-10 | 92 | 3 | 1 | 2 | 0 | 33.3% | 0.0% | 0.12 m | -0.01 m |
| 2026-11 | 101 | 0 | 0 | 0 | 0 | — | — | 0.12 m | -0.02 m |
| 2026-12 | 60 | 0 | 0 | 0 | 0 | — | — | 0.13 m | -0.04 m |

## By satellite, one day ahead

| satellite | passes | ≥ 2.5 m measured | caught | missed | false alarms | hit rate | false-alarm ratio | mean error | bias |
|---|---|---|---|---|---|---|---|---|---|
| SARAL/AltiKa (ISRO–CNES) | 106 | 6 | 2 | 4 | 0 | 33.3% | 0.0% | 0.13 m | -0.01 m |
| CryoSat-2 | 161 | 9 | 8 | 1 | 1 | 88.9% | 11.1% | 0.13 m | -0.02 m |
| CFOSAT | 136 | 5 | 4 | 1 | 0 | 80.0% | 0.0% | 0.16 m | -0.12 m |
| HaiYang-2B | 210 | 9 | 7 | 2 | 1 | 77.8% | 12.5% | 0.12 m | -0.01 m |
| HaiYang-2C | 58 | 0 | 0 | 0 | 0 | — | — | 0.12 m | +0.01 m |
| Jason-3 | 157 | 6 | 3 | 3 | 0 | 50.0% | 0.0% | 0.14 m | +0.02 m |
| Sentinel-3A | 185 | 10 | 8 | 2 | 0 | 80.0% | 0.0% | 0.14 m | -0.02 m |
| Sentinel-3B | 137 | 4 | 2 | 2 | 1 | 50.0% | 33.3% | 0.15 m | -0.04 m |
| Sentinel-6A | 67 | 6 | 5 | 1 | 1 | 83.3% | 16.7% | 0.12 m | -0.03 m |
| Sentinel-6B | 2 | 0 | 0 | 0 | 0 | — | — | 0.21 m | -0.21 m |
| SWOT nadir | 157 | 6 | 6 | 0 | 0 | 100.0% | 0.0% | 0.14 m | -0.02 m |

## Would warning at 2.4 m be better?

A first look at Jun–Aug and Oct–Dec 2026 suggested treating a 2.4 m forecast as DO NOT SAIL. An idea found in some months has to be judged on others, so the two are kept apart. The engine has not been changed.

| dates | forecast limit | caught | missed | false alarms |
|---|---|---|---|---|
| months that suggested it | 2.5 m | 44 | 11 | 3 |
| months that suggested it | 2.4 m | 52 | 3 | 10 |
| months not looked at before | 2.5 m | 1 | 5 | 1 |
| months not looked at before | 2.4 m | 2 | 4 | 2 |

The unseen months held only 6 dangerous passes, too few to settle it either way. The limit stays where it is until there is more evidence or a sourced value.

## Limits of this check

- **Few dangerous seas.** 61 passes in 13 months, most of them at Veraval in July and August. The hit rate for any one other harbour or month rests on a handful of cases.
- **Waves only.** The verdict also uses wind, steepness, visibility, lightning, cyclones and the border. This is not a hit rate for the whole verdict, and is not the same quantity as the figure in `evaluation.md`.
- **Offshore.** An altimeter cannot measure right against the coast, so this describes the sea near the harbour, not the harbour mouth.
- **Any hour.** A satellite passes when it passes, not at 05:00.
- **The lead-0 row is not independent.** Wave models of this kind take in altimeter data to build their analysis. A forecast issued a day or more earlier cannot have used the pass it is scored against.

Re-score with `uv run python scripts/satellite_eval.py`; add `--fetch` to download again.
