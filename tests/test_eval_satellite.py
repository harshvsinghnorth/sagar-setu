"""The satellite check turns raw tracks into cases. Every step that could quietly inflate or
invent a case is pinned here; nothing touches the network."""

from datetime import UTC, datetime, timedelta

import pytest

from marine.eval.satellite import (
    MIN_SAMPLES,
    WAVE_BAND,
    Pass,
    Sample,
    as_utc,
    drop_tandem,
    group_passes,
    hit_rate_interval,
    interpolate,
    load_passes,
    save_passes,
    score_lead,
    to_cases,
    to_samples,
)
from marine.risk.thresholds import Band, Level

KOCHI = (9.97, 76.28)
T0 = datetime(2026, 7, 1, 6, 0, tzinfo=UTC)


def track(start: datetime, heights: list[float], lat: float = 9.8, lon: float = 76.0):
    """1 Hz samples heading north, about 7 km apart."""
    return [
        Sample(start + timedelta(seconds=i), lat + i * 0.06, lon, h) for i, h in enumerate(heights)
    ]


def make_pass(hs: float, f1: float | None, *, t: datetime = T0, harbour="kochi", sat="s6a", n=5):
    return Pass(harbour, sat, t, 9.9, 76.0, 20.0, n, hs, {0: hs, 1: f1, 2: f1, 3: f1})


def test_two_crossings_become_two_passes_with_the_median_height():
    samples = track(T0, [1.0, 1.1, 9.0]) + track(T0 + timedelta(hours=12), [2.0, 2.2, 2.4])
    passes = group_passes(samples, "kochi", KOCHI, "j3")
    assert [p.hs for p in passes] == [1.1, 2.2]  # one bad spike does not move the median
    assert all(p.samples == 3 and p.nearest_km < 75 for p in passes)


def test_samples_outside_the_circle_and_short_clips_are_dropped():
    assert group_passes(track(T0, [2.0] * 5, lat=12.0), "kochi", KOCHI, "j3") == []
    assert group_passes(track(T0, [2.0] * (MIN_SAMPLES - 1)), "kochi", KOCHI, "j3") == []


def test_tandem_satellites_count_once_but_a_later_satellite_counts():
    a = make_pass(2.0, 2.0, sat="s6a", n=5)
    b = make_pass(2.0, 2.0, sat="s6b", n=8, t=T0 + timedelta(seconds=30))
    later = make_pass(2.0, 2.0, sat="j3", t=T0 + timedelta(hours=1))
    assert [p.satellite for p in drop_tandem([a, b, later])] == ["s6b", "j3"]


def test_same_time_at_another_harbour_is_not_a_tandem():
    a, b = make_pass(2.0, 2.0), make_pass(2.0, 2.0, harbour="chennai", sat="s6b")
    assert len(drop_tandem([a, b])) == 2


def test_interpolation_is_linear_and_never_fills_a_gap():
    ts = [T0, T0 + timedelta(hours=1), T0 + timedelta(hours=2)]
    assert interpolate(ts, [1.0, 2.0, 3.0], T0 + timedelta(minutes=30)) == pytest.approx(1.5)
    assert interpolate(ts, [1.0, None, 3.0], T0 + timedelta(minutes=30)) is None
    assert interpolate(ts, [1.0, 2.0, 3.0], T0 + timedelta(hours=5)) is None


def test_missing_forecast_drops_the_case():
    assert to_cases([make_pass(2.6, None)], lead=1) == []


def test_scoring_uses_the_engines_own_wave_band():
    assert (WAVE_BAND.caution, WAVE_BAND.no_go) == (1.5, 2.5)
    m = score_lead([make_pass(2.6, 2.7), make_pass(2.6, 2.4), make_pass(1.0, 1.0)], lead=1)
    assert (m.no_go.hits, m.no_go.misses, m.no_go.correct_negatives) == (1, 1, 1)
    assert m.confusion["NO_GO"]["CAUTION"] == 1


def test_an_earlier_warning_moves_the_forecast_side_only():
    early = Band(caution=1.5, no_go=2.4)
    (missed,) = to_cases([make_pass(2.6, 2.45)], 1)
    (caught,) = to_cases([make_pass(2.6, 2.45)], 1, early)
    assert (missed.forecast_level, caught.forecast_level) == (Level.CAUTION, Level.NO_GO)
    # A sea measured at 2.45 m is still below the engine's limit: warning on it is a false alarm.
    (calm,) = to_cases([make_pass(2.45, 2.45)], 1, early)
    assert (calm.truth_level, calm.forecast_level) == (Level.CAUTION, Level.NO_GO)


def test_interval_resamples_weeks_and_brackets_the_rate():
    # Four rough weeks: three fully caught, one fully missed.
    ps = [
        make_pass(2.8, 2.2 if w == 3 else 2.8, t=T0 + timedelta(weeks=w, hours=h))
        for w in range(4)
        for h in range(5)
    ]
    lo, hi = hit_rate_interval(to_cases(ps, 1))
    assert lo < 0.75 < hi
    assert lo <= 0.5  # 20 passes, but only four independent weeks: the interval must stay wide
    assert hit_rate_interval(to_cases([make_pass(1.0, 1.0)], 1)) is None


def test_round_trip_through_csv(tmp_path):
    p = make_pass(2.61, None)
    save_passes([p], tmp_path / "p.csv")
    (back,) = load_passes(tmp_path / "p.csv")
    assert (back.time, back.hs, back.forecast[1], back.forecast[0]) == (p.time, 2.61, None, 2.61)


def test_a_track_that_never_crosses_the_area_is_empty_not_an_error():
    pd = pytest.importorskip("pandas")
    assert to_samples(pd.DataFrame()) == []
    row = {"time": "2026-07-01T06:00:00Z", "latitude": 9.9, "longitude": 76.0}
    frame = pd.DataFrame([{**row, "value": 2.0}, {**row, "value": float("nan")}])
    assert to_samples(frame) == [Sample(T0, 9.9, 76.0, 2.0)]


def test_timestamps_without_a_zone_are_utc_not_local_time():
    want = datetime(2026, 7, 1, 6, 0, tzinfo=UTC)
    assert as_utc("2026-07-01T06:00:00") == want
    assert as_utc("2026-07-01T06:00:00Z") == want
    assert as_utc("2026-07-01T11:30:00+05:30") == want
