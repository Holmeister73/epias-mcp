"""Day-blocked test of "night-hour SMF - PTF spreads are negative" (6 Dec 2026).

Run from the repo root:  .venv\\Scripts\\python.exe -m analysis.night_spread_test

Design:
  - One value per day (mean night spread): hours within a night are strongly dependent,
    so hourly t-stats overstate n. Daily lag-1 autocorrelation is printed to check the
    days themselves are roughly independent.
  - Two night windows: 19-06 was picked after looking at the November hourly profile
    (selection bias); 00-05 is fixed a priori.
  - In-sample = 5 Nov - 4 Dec 2026 (the window we had already looked at);
    out-of-sample = 5 Oct - 4 Nov 2026 (not looked at before running this).
  - Mean-based t plus an exact two-sided sign test: heavy tails let a few extreme
    nights drive the mean, the sign test counts days instead.

Result (6 Dec run): November inconclusive by median / sign test (00-05: 16/30 negative days,
p = 0.86); October negative in both windows (t ~ -3.3 / -3.7, 23-24 of 31 days, sign p <= 0.011).
"""

from math import comb, sqrt

import pandas as pd

from epias_mcp import server  # loads .env on import

NIGHTS = {
    "19-06 (data-picked)": lambda h: (h >= 19) | (h <= 6),
    "00-05 (a priori)": lambda h: h <= 5,
}
PERIODS = {
    "in-sample Nov": ("2026-11-05", "2026-12-04"),
    "out-of-sample Oct": ("2026-10-05", "2026-11-04"),
}


def hourly_spreads(start: str, end: str) -> pd.DataFrame:
    ptf = pd.DataFrame(server.fetch("ptf", start, end))
    smf = pd.DataFrame(server.fetch("smf", start, end))
    d = ptf.merge(smf, on="time", suffixes=("_ptf", "_smf"))
    d["time"] = pd.to_datetime(d["time"])
    d["spread"] = d["price_tl_mwh_smf"] - d["price_tl_mwh_ptf"]
    d["hour"] = d["time"].dt.hour
    d["day"] = d["time"].dt.date
    return d


def sign_test_p(neg: int, n: int) -> float:
    """Exact two-sided binomial test of P(negative day) = 1/2."""
    k = max(neg, n - neg)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k, n + 1)) / 2**n)


def main() -> None:
    for label, (start, end) in PERIODS.items():
        d = hourly_spreads(start, end)
        print(f"\n=== {label}: {start}..{end}, hours={len(d)}")
        for name, is_night in NIGHTS.items():
            daily = d[is_night(d["hour"])].groupby("day")["spread"].mean()
            n = len(daily)
            t = daily.mean() / (daily.std() / sqrt(n))
            neg = int((daily < 0).sum())
            print(f"{name:20s} n={n} mean={daily.mean():7.0f} median={daily.median():7.0f} "
                  f"sd={daily.std():6.0f} t={t:5.2f} | lag1 autocorr={daily.autocorr(1):5.2f} "
                  f"| neg days {neg}/{n} sign-test p={sign_test_p(neg, n):.3f}")


if __name__ == "__main__":
    main()
