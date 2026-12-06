"""MCP server exposing EPİAŞ Transparency Platform price data to LLM agents (stdio transport).

Tools (design decisions, 5 Dec):
  - one tool per market (narrow, self-describing tools are easier for the model to pick):
      day_ahead_prices  -> PTF / MCP, day-ahead auction clearing price
      intraday_prices   -> GİP weighted average price
      balancing_prices  -> SMF, balancing power market marginal price
  - simplified rows instead of raw EPİAŞ JSON (fewer tokens, easier to check by eye);
    common columns `time`, `price_tl_mwh`; PTF also keeps EUR/USD (TL inflation makes
    multi-year TL comparisons misleading)
  - frequent analytics in a tool for determinism (spread_summary); ad-hoc questions are left
    to the agent

Logging goes to stderr: stdout is the MCP protocol channel.
"""

from __future__ import annotations

import logging
import sys
from datetime import date

import pandas as pd
from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer

from epias_mcp.client import EpiasClient

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("epias_mcp")

load_dotenv()

server = MCPServer(
    name="epias",
    instructions=(
        "Turkish electricity market data from EPİAŞ's Transparency Platform. Prices are hourly, "
        "in Turkish time (+03:00). Dates are inclusive, format YYYY-MM-DD."
    ),
)

PATHS = {
    "ptf": "/v1/markets/dam/data/mcp",
    "gip": "/v1/markets/idm/data/weighted-average-price",
    "smf": "/v1/markets/bpm/data/system-marginal-price",
}

_client: EpiasClient | None = None


def client() -> EpiasClient:
    """Create the client on first use, so the server can start even before credentials are set."""
    global _client
    if _client is None:
        _client = EpiasClient()
    return _client


def _range_body(start: str, end: str) -> dict:
    """EPİAŞ wants ISO-8601 with the Turkish offset; both ends inclusive (whole days)."""
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    if e < s:
        raise ValueError(f"end ({end}) is before start ({start})")
    return {"startDate": f"{s.isoformat()}T00:00:00+03:00", "endDate": f"{e.isoformat()}T00:00:00+03:00"}


def _rows(raw: dict, fields: dict[str, str]) -> list[dict]:
    """Simplify EPİAŞ items: keep `date` as `time`, rename the price fields given in `fields`
    (raw name -> our name), drop everything else."""
    out = []
    for item in raw.get("items", []):
        row = {"time": item.get("date")}
        for raw_name, name in fields.items():
            row[name] = item.get(raw_name)
        out.append(row)
    return out


def fetch(market: str, start: str, end: str) -> list[dict]:
    fields = {
        "ptf": {"price": "price_tl_mwh", "priceEur": "price_eur_mwh", "priceUsd": "price_usd_mwh"},
        "gip": {"wap": "price_tl_mwh"},
        "smf": {"systemMarginalPrice": "price_tl_mwh"},
    }[market]
    raw = client().post(PATHS[market], _range_body(start, end))
    rows = _rows(raw, fields)
    log.info("%s %s..%s -> %d rows", market, start, end, len(rows))
    return rows

def top_jumps(series: pd.Series, k: int = 5, z_min: float = 3.0) -> list[dict]:
    """Largest hour-to-hour changes with |robust z| > z_min (index = timestamps)."""
    d = series.asfreq("h").diff().dropna()        # missing hours -> NaN -> no fake 2-hour "jumps"
    med = d.median()
    dev = (d - med).abs()
    scale = 1.4826 * dev.median()                 # MAD -> sigma (normal data)
    if scale == 0:                                # >half the changes equal (e.g. price cap, flat nights)
        scale = 1.2533 * dev.mean()               # fallback: mean absolute deviation -> sigma
    if not scale > 0:                             # constant series, or too few points (NaN)
        return []
    z = (d - med) / scale
    z = z[z.abs() > z_min]                        # keep only real outliers
    top = z.abs().nlargest(k).index
    return [{"time": ts.isoformat(), "change_tl_mwh": float(d[ts]), "robust_z": float(z[ts])}
            for ts in top]


@server.tool()
def day_ahead_prices(start: str, end: str) -> list[dict]:
    """Day-ahead market (GÖP) clearing price, PTF / MCP: the single hourly price set by the
    day-ahead auction, which closes around noon the day before delivery. The reference price of
    the Turkish power market. Columns: time, price_tl_mwh, price_eur_mwh, price_usd_mwh.
    start/end: YYYY-MM-DD, inclusive."""
    return fetch("ptf", start, end)


@server.tool()
def intraday_prices(start: str, end: str) -> list[dict]:
    """Intraday market (GİP) weighted average price per hour: continuous trading after the
    day-ahead results, up to about an hour before delivery, used to adjust positions as forecasts
    change. Columns: time, price_tl_mwh. start/end: YYYY-MM-DD, inclusive."""
    return fetch("gip", start, end)


@server.tool()
def balancing_prices(start: str, end: str) -> list[dict]:
    """Balancing power market system marginal price, SMF: the price of the real-time up/down
    instructions TEİAŞ gives to keep the grid balanced. Usually above PTF when the system is short
    of energy, below when it is long. Columns: time, price_tl_mwh. start/end: YYYY-MM-DD, inclusive."""
    return fetch("smf", start, end)


def summarize_spread(ptf: pd.DataFrame, smf: pd.DataFrame) -> dict:
    """Pure function (no I/O), so it can be tested offline.

    Inputs: two frames with columns `time` and `price_tl_mwh` (PTF and SMF), hourly.
    Spread = SMF - PTF (positive: system was short, balancing was more expensive than day-ahead).

    Return a JSON-friendly dict (plain floats/ints/str, no numpy types). Decisions (5 Dec):
      - alignment: inner join on parsed timestamps (pd.to_datetime); report n_ptf, n_smf,
        n_matched so dropped hours are visible
      - spread stats: mean, median, std (TL/MWh, not variance), p5, p95,
        share of hours positive (system short) and negative
      - by hour of day (0-23): mean spread and share of hours positive
      - jumps: hour-to-hour changes (diff) of PTF, SMF and the spread; flag outliers with a
        robust z-score (median / MAD, not mean / std, since spikes inflate the std);
        return the top 5 per series with timestamp and size
    """
    
    ptf = ptf.assign(time=pd.to_datetime(ptf["time"]))
    smf = smf.assign(time=pd.to_datetime(smf["time"]))
    joined_data = pd.merge(ptf, smf, on="time", how="inner", suffixes=("_ptf", "_smf"))
    joined_data = joined_data.sort_values(by = "time")
    n_ptf = len(ptf)
    n_smf = len(smf)
    n_matched = len(joined_data)
    results = {"n_ptf": n_ptf, "n_smf": n_smf, "n_matched": n_matched}
    if n_matched == 0:
        results["error"] = "PTF and SMF timestamps do not overlap; no spread statistics"
        return results

    joined_data["spread"] = joined_data["price_tl_mwh_smf"] - joined_data["price_tl_mwh_ptf"]
    joined_data["hour"] = joined_data["time"].dt.hour
    spread_mean = joined_data["spread"].mean()
    spread_median = joined_data["spread"].median()
    spread_std = joined_data["spread"].std()
    spread_p5 = joined_data["spread"].quantile(q = 0.05)
    spread_p95 = joined_data["spread"].quantile(q = 0.95)
    spread_positive_rate = len(joined_data[joined_data["spread"]>0])/n_matched
    spread_negative_rate = len(joined_data[joined_data["spread"]<0])/n_matched
    
    results["spread"] = {
        "mean_tl_mwh": float(spread_mean),
        "median_tl_mwh": float(spread_median),
        "std_tl_mwh": float(spread_std),          # pandas: ddof=1; NaN if only 1 hour
        "p5_tl_mwh": float(spread_p5),
        "p95_tl_mwh": float(spread_p95),
        "share_positive": float(spread_positive_rate),
        "share_negative": float(spread_negative_rate),
    }

    by_hour = []
    for hour in range(24):
        hourly_data = joined_data[joined_data["hour"] == hour]
        n = len(hourly_data)
        if n == 0:
            continue
        by_hour.append({
            "hour": hour,
            "n": n,
            "mean_tl_mwh": float(hourly_data["spread"].mean()),
            "share_positive": float((hourly_data["spread"] > 0).mean()),   # mean of booleans = share
            "share_negative": float((hourly_data["spread"] < 0).mean()),
        })
    results["by_hour"] = by_hour

    s = joined_data.set_index("time")
    results["jumps"] = {name: top_jumps(s[col]) for name, col in
                        [("ptf", "price_tl_mwh_ptf"), ("smf", "price_tl_mwh_smf"), ("spread", "spread")]}
    return results





@server.tool()
def spread_summary(start: str, end: str) -> dict:
    """SMF - PTF spread over a date range: how far real-time balancing prices deviated from the
    day-ahead price, the share of hours the system was short, and the average spread by hour of
    day. This spread is roughly the cost of being out of balance. start/end: YYYY-MM-DD, inclusive."""
    ptf = pd.DataFrame(fetch("ptf", start, end))
    smf = pd.DataFrame(fetch("smf", start, end))
    return summarize_spread(ptf, smf)


def main() -> None:
    server.run()  # stdio


if __name__ == "__main__":
    main()
