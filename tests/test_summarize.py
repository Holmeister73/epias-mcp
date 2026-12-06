"""Offline tests for summarize_spread (pure function, no network)."""

import json

import numpy as np
import pandas as pd

from epias_mcp.server import summarize_spread


def frames(hours: int, ptf_fn, smf_fn, start="2026-12-01T00:00:00+03:00"):
    times = pd.date_range(start, periods=hours, freq="h")
    iso = [t.isoformat() for t in times]          # same string format the API returns
    ptf = pd.DataFrame({"time": iso, "price_tl_mwh": [ptf_fn(t) for t in times]})
    smf = pd.DataFrame({"time": iso, "price_tl_mwh": [smf_fn(t) for t in times]})
    return ptf, smf


_NOISE = np.random.default_rng(0).normal(0, 30, size=24 * 31)


def noise(t):
    """Seeded random wiggle (sd 30 TL) so MAD > 0. A periodic pattern is not enough:
    if more than half of the hourly diffs are equal, MAD = 0 and top_jumps returns []."""
    return float(_NOISE[(t.day - 1) * 24 + t.hour])


def test_shape_and_json_safe():
    ptf, smf = frames(48, lambda t: 2000.0, lambda t: 2000.0 + (100 if t.hour == 7 else -50))
    r = summarize_spread(ptf, smf)
    assert set(r) == {"n_ptf", "n_smf", "n_matched", "spread", "by_hour", "jumps"}
    json.dumps(r, allow_nan=False)                 # raises on numpy types or NaN
    assert len(r["by_hour"]) == 24 and all(row["n"] == 2 for row in r["by_hour"])


def test_hour_7_always_positive():
    ptf, smf = frames(72, lambda t: 2000.0, lambda t: 2000.0 + (100 if t.hour == 7 else -50))
    r = summarize_spread(ptf, smf)
    h7 = next(row for row in r["by_hour"] if row["hour"] == 7)
    assert h7["share_positive"] == 1.0 and h7["mean_tl_mwh"] == 100.0
    assert r["spread"]["share_positive"] == 1 / 24
    assert r["spread"]["share_negative"] == 23 / 24


def test_missing_hours_dropped_and_counted():
    ptf, smf = frames(24, lambda t: 2000.0, lambda t: 2100.0)
    smf = smf.drop(index=[5, 6])                   # SMF missing two hours
    r = summarize_spread(ptf, smf)
    assert (r["n_ptf"], r["n_smf"], r["n_matched"]) == (24, 22, 22)
    assert {row["hour"] for row in r["by_hour"]} == set(range(24)) - {5, 6}


def test_gap_is_not_a_jump():
    # PTF jumps 1000 -> 3000 across a missing hour; asfreq must stop that from becoming a diff
    ptf, smf = frames(48, lambda t: 1000.0 + noise(t), lambda t: 1000.0)
    ptf.loc[20:, "price_tl_mwh"] += 2000
    ptf = ptf.drop(index=[19, 20])                 # ... and the jump hour itself is missing
    smf = smf.drop(index=[19, 20])
    r = summarize_spread(ptf, smf)
    assert r["jumps"]["ptf"] == []


def test_known_jump_is_found():
    def ptf_fn(t):
        return 2000.0 + noise(t) + (3000 if t.day == 1 and t.hour == 12 else 0)
    ptf, smf = frames(48, ptf_fn, lambda t: 2000.0 + (t.hour % 2) * 10)
    r = summarize_spread(ptf, smf)
    jumps = r["jumps"]["ptf"]
    assert any(j["time"].startswith("2026-12-01T12:00") and j["change_tl_mwh"] > 2900 for j in jumps)
    assert all(abs(j["robust_z"]) > 3 for j in jumps)


def test_flat_series_falls_back_to_mean_abs_dev():
    # PTF stuck at the cap: almost every hourly change is 0 -> MAD = 0; the jump must still show
    ptf, smf = frames(48, lambda t: 3400.0 - (2400 if t.day == 2 and t.hour == 3 else 0),
                      lambda t: 3400.0)
    r = summarize_spread(ptf, smf)
    assert any(j["time"].startswith("2026-12-02T03:00") for j in r["jumps"]["ptf"])
    assert r["jumps"]["smf"] == []                 # truly constant -> nothing to report


def test_no_overlap_reports_counts():
    ptf, smf = frames(5, lambda t: 1.0, lambda t: 2.0)
    smf["time"] = [t.replace("2026-12-01", "2026-11-01") for t in smf["time"]]
    r = summarize_spread(ptf, smf)
    assert r["n_matched"] == 0 and "error" in r and r["n_ptf"] == 5
