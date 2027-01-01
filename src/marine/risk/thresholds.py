"""Risk thresholds per vessel class, and where each number comes from.

CALIBRATION STATUS (2026-12-25) — the DO NOT SAIL limits for waves on small boats and for wind on
every boat come from published documents, read in the originals. The CAUTION lines, and the wave
limits for boats over 12 m, are still our own choice. Page numbers are PDF pages.

Small boats (traditional, < 12 m): 2.0 m waves, 23.3 kt wind
    FAO 2025, *Guidelines for the seaworthiness and safety inspection of small fishing vessels*,
    doi 10.4060/cd4894en, p. 24: most small fishing vessels in coastal waters should be of design
    category C; p. 26: boats of 9–12 m must comply with it. Category C is a significant wave
    height up to 2 m and Beaufort 6, 12 m/s = 23.3 kt (also FAO/ILO/IMO 2012, *Safety
    recommendations for decked fishing vessels of less than 12 metres*, p. 14).
    This is the limit for a sound boat built to category C. An open canoe may be good for less.

Larger boats (motorised, mechanised): 24.3 kt wind
    IMD, *Cyclone FAQ*, question 78, p. 38: fishermen are warned not to put out for wind above
    45 km/h (24.3 kt); the IMD *Forecasters' Guide*, p. 24, gives the same figure. IMD makes no
    exception for larger boats, so neither do we.

Our own choice, no source
    - Every CAUTION line. 19 kt sits near the 36 km/h at which IMD calls rain "squally weather".
    - 3.0 m and 3.5 m waves for larger boats. They lie between category C (2 m) and category B
      (4 m); 4 m is also the wave height at which IMD warns all fishermen.
    - Steepness, visibility, lightning and cyclone bands (project specification, CLAUDE.md).

Still missing: INCOIS **Small Vessel Advisory and Forecast Services** publishes a Boat Safety Index
for exactly this problem (https://incois.gov.in/portal/osf/SVA_overview.jsp), built on wave height,
steepness, directional spread and beam width, but gives no formula or limits. Beam (< 4 m, 6 m,
7 m) separates boats that capsize better than the length our classes use.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum, StrEnum

CALIBRATION = "DO NOT SAIL limits from FAO and IMD documents; CAUTION limits are our own choice"

# Shown under every verdict and served by /health, so nobody mistakes our choices for citations.
TABLE_SOURCE: dict[str, str] = {
    "traditional": (
        "DO NOT SAIL at 2 m waves or 23.3 kt wind is FAO design category C for small fishing "
        "boats (FAO 2025). The CAUTION limits are our own choice."
    ),
    "motorised": (
        "DO NOT SAIL at 24.3 kt wind is IMD's fishermen's warning (45 km/h). The wave limits "
        "and CAUTION limits are our own choice."
    ),
    "mechanised": (
        "DO NOT SAIL at 24.3 kt wind is IMD's fishermen's warning (45 km/h). The wave limits "
        "and CAUTION limits are our own choice."
    ),
}


class Level(IntEnum):
    """Ordered so that max() gives the worst. Worst-of wins; never average."""

    GO = 0
    CAUTION = 1
    NO_GO = 2


class VesselClass(StrEnum):
    TRADITIONAL = "traditional"  # < 12 m: canoes, catamarans, small FRP boats
    MOTORISED = "motorised"  # 12–20 m: motorised country craft
    MECHANISED = "mechanised"  # > 20 m: trawlers, gill-netters

    @classmethod
    def from_length_m(cls, length_m: float) -> VesselClass:
        if length_m < 12:
            return cls.TRADITIONAL
        if length_m <= 20:
            return cls.MOTORISED
        return cls.MECHANISED


@dataclass(frozen=True)
class Band:
    """Value < caution → GO; caution ≤ value < no_go → CAUTION; value ≥ no_go → NO_GO.
    For `lower_is_worse` parameters (visibility) the comparison is inverted."""

    caution: float
    no_go: float
    lower_is_worse: bool = False

    def level(self, value: float) -> Level:
        if self.lower_is_worse:
            if value <= self.no_go:
                return Level.NO_GO
            if value <= self.caution:
                return Level.CAUTION
            return Level.GO
        if value >= self.no_go:
            return Level.NO_GO
        if value >= self.caution:
            return Level.CAUTION
        return Level.GO


@dataclass(frozen=True)
class Thresholds:
    wave_height_m: Band
    wind_kt: Band
    # Sea steepness proxy Hs / T² (m/s²). 0.04 ≈ steep short-period chop, 0.06 ≈ breaking regime.
    steepness: Band
    visibility_km: Band
    # Nearest lightning strike distance, km. Any strike inside `no_go` is a no-go.
    lightning_km: Band
    # Hours until the cyclone cone of uncertainty intersects the area. ≤ no_go hours is no-go.
    cyclone_hours: Band


TABLES: dict[VesselClass, Thresholds] = {
    VesselClass.TRADITIONAL: Thresholds(
        wave_height_m=Band(caution=1.5, no_go=2.0),
        wind_kt=Band(caution=19.0, no_go=23.3),
        steepness=Band(caution=0.04, no_go=0.06),
        visibility_km=Band(caution=5.0, no_go=2.0, lower_is_worse=True),
        lightning_km=Band(caution=100.0, no_go=50.0, lower_is_worse=True),
        cyclone_hours=Band(caution=120.0, no_go=48.0, lower_is_worse=True),
    ),
    VesselClass.MOTORISED: Thresholds(
        wave_height_m=Band(caution=2.0, no_go=3.0),
        wind_kt=Band(caution=19.0, no_go=24.3),
        steepness=Band(caution=0.045, no_go=0.07),
        visibility_km=Band(caution=5.0, no_go=2.0, lower_is_worse=True),
        lightning_km=Band(caution=100.0, no_go=50.0, lower_is_worse=True),
        cyclone_hours=Band(caution=120.0, no_go=48.0, lower_is_worse=True),
    ),
    VesselClass.MECHANISED: Thresholds(
        wave_height_m=Band(caution=2.5, no_go=3.5),
        wind_kt=Band(caution=19.0, no_go=24.3),
        steepness=Band(caution=0.05, no_go=0.08),
        visibility_km=Band(caution=5.0, no_go=2.0, lower_is_worse=True),
        lightning_km=Band(caution=100.0, no_go=50.0, lower_is_worse=True),
        cyclone_hours=Band(caution=120.0, no_go=48.0, lower_is_worse=True),
    ),
}

# Official lightning / thunderstorm WARNINGS (NDMA SACHET), used while no strike feed exists.
# A warning whose area covers the point is a no-go; a warned area within this distance is a
# caution. OUR OWN RULE, agreed 2026-11-12: the specification's 50 km band is written for
# observed strikes; a warning is a forecast over a district that we can only place
# approximately, so the same distance is applied one level lower. Not from a cited source.
LIGHTNING_WARNING_CAUTION_KM = 50.0

# Thunder REPORTED by an airport (METAR) is observed lightning, so it takes the specification's
# own bands for strikes (`lightning_km`: 50 and 100 km), measured to the airport. It counts for a
# window that starts within this many hours. Measured at 9 coastal airports, Jun-Nov 2026
# (BUILD_LOG Step 53): after a report of thunder, thunder was reported again during the 1st, 2nd
# and 3rd hour in 78 %, 48 % and 32 % of cases, against 3 % of all reports.
THUNDER_AHEAD_H = 3.0

# INCOIS's own sea warnings (high wave, swell surge, ocean current), as 1 watch, 2 alert,
# 3 warning. OUR OWN RULE, agreed 2026-12-26, for every boat size: INCOIS's words under a watch
# are "no immediate action is required", and under the swell surge warning of 19 August 2026
# "Small vessels not to ply nearshore" (incois.gov.in/documents/Reports/News/
# news_18082026_20260818203840.pdf, p. 1). What it advises under an alert was not found.
SEA_WARNING_LEVELS = {"WATCH": 1, "ALERT": 2, "WARNING": 3}
SEA_WARNING_BAND = Band(caution=2, no_go=3)

# A forecast fetched longer ago than this can never give GO; what it says against going still
# counts. OUR OWN RULE, agreed 2027-01-01, for every boat size: the forecast was compared with
# satellites one day ahead (docs/evaluation-satellite.md), and nothing older was ever tested. That
# day the app, refused by the weather service, had said GO from a saved wind forecast 6 days old.
FORECAST_GOOD_FOR_H = 24.0

# Open-Meteo WMO weather codes that mean thunderstorm — a convective proxy, NOT lightning data.
THUNDERSTORM_CODES = {95, 96, 99}
# CAPE (J/kg) above which convection is likely enough to flag caution when we have no
# lightning feed. Proxy only.
CAPE_CAUTION_JKG = 2000.0
# For a MORNING trip (within these hours, IST) CAPE counts only in an hour that also has rain
# forecast, and from a lower value. CAPE is the energy a storm could use, not a storm: measured on
# 2,485 mornings at 7 coastal airports in 2026 (BUILD_LOG Step 55), the plain rule flagged 43 % of
# mornings, thunder was heard on 5 % of those, and it caught 69 % of the thunder; this one flags
# 20 %, 11 % and 66 %. In the evening it would catch 72 % instead of 91 %, and at night 48 %
# instead of 69 %, so the plain rule stays there. Agreed with the project owner 2026-12-26.
MORNING_HOURS = (3, 12)
CAPE_WITH_RAIN_JKG = 1000.0
RAIN_WITH_CAPE_MM = 0.5  # in that one hour
