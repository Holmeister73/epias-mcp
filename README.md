# epias-mcp

A small [MCP](https://modelcontextprotocol.io) server that gives LLM agents (Claude Code, Claude Desktop, any MCP client) Turkish electricity market prices from EPİAŞ's Transparency Platform (Şeffaflık Platformu 2.0).

## Tools

| Tool | Market | Returns |
|---|---|---|
| `day_ahead_prices(start, end)` | Day-ahead (GÖP), PTF / MCP | hourly `time`, `price_tl_mwh`, `price_eur_mwh`, `price_usd_mwh` |
| `intraday_prices(start, end)` | Intraday (GİP), weighted average price | hourly `time`, `price_tl_mwh` |
| `balancing_prices(start, end)` | Balancing power market, SMF | hourly `time`, `price_tl_mwh` |
| `spread_summary(start, end)` | SMF − PTF | spread stats (mean, median, std, p5/p95, share of hours short/long), profile by hour of day, largest hour-to-hour jumps (robust z) |

Dates are `YYYY-MM-DD`, both ends inclusive, Turkish time (+03:00).

## Design decisions

**Reactive ticket refresh.** The client requests a new TGT only when a data request comes back unauthenticated (401), instead of tracking the 2-hour expiry. This keeps the client stateless, and the cost is one extra round trip roughly every two hours. It retries exactly once: if a fresh ticket is also rejected, the problem is the credentials, not expiry, and repeated ticket requests can get a client blocked by EPİAŞ's login server.

**One tool per market.** Day-ahead, intraday and balancing prices are set by different mechanisms, so each gets its own tool with a description of what the price means; narrow, self-describing tools are easier for an agent to pick correctly than one `prices(market=...)` tool. Their outputs also differ (PTF carries EUR/USD). The trade-off is more tool definitions in the agent's context, which is negligible at three tools but would favour a single parameterised tool at twenty.

**Simplified rows.** Each tool returns a trimmed table with a common schema (`time`, `price_tl_mwh`) instead of EPİAŞ's raw JSON: fewer tokens, easier to read for both the agent and a human checking its work, and the three markets can be joined directly. Dropped: EPİAŞ's summary block, including volume-weighted averages, which can't be recomputed without volumes. PTF also keeps EUR and USD prices: TL inflation makes multi-year TL comparisons misleading, and imported gas, the main cost driver, is priced in hard currency.

**Analytics on the server.** `spread_summary` computes the statistics most analyses of SMF − PTF start with, so the agent receives a ~1 KB summary instead of ~1,500 hourly rows, and the numbers come from a pure, unit-tested function (including edge cases such as zero MAD) rather than from the model doing arithmetic over hundreds of values. The definitions are fixed (spread sign, z > 3, top 5); anything else, the agent computes from the raw price tools.

**Inner join, visible drops.** PTF and SMF are aligned with an inner join on timestamps rather than interpolating missing hours; the summary reports `n_ptf`, `n_smf` and `n_matched` so any dropped hour is visible (on Oct–Nov 2026 none were). For jump detection, missing hours become gaps (`asfreq`) so they can't create fake two-hour jumps.

**Robust z for jumps.** Hour-to-hour changes are scored with median and MAD instead of mean and std: one large spike inflates the std and masks smaller but meaningful jumps. When more than half the changes are identical (price cap, flat nights) MAD is zero, so the scale falls back to the mean absolute deviation.

## Example analysis: are night spreads negative?

The first `spread_summary` run (5 Nov – 4 Dec 2026) suggested negative SMF − PTF spreads at night, i.e. the system tends to be long. Tested with one value per day (mean night spread), two night windows (one picked after seeing the data, one fixed in advance) and a sign test next to the t-statistic:

| Period | Night window | Days negative | t | Sign test p |
|---|---|---|---|---|
| Nov (already seen) | 00–05, a priori | 16 / 30 | −2.2 | 0.86 |
| Oct (out-of-sample) | 00–05, a priori | 23 / 31 | −3.3 | 0.011 |
| Oct (out-of-sample) | 19–06, data-picked | 24 / 31 | −3.7 | 0.003 |

November alone was inconclusive: a few extreme nights drove the mean while the median day was close to zero. October, which had not been looked at, showed negative night spreads on most days. Limitation: two adjacent autumn months, so seasonality is untested. Reproduce with `.venv\Scripts\python.exe -m analysis.night_spread_test`.

## Setup

1. Create a GİRİŞ.EPİAŞ account, copy `.env.example` to `.env` and fill in `EPIAS_USERNAME` / `EPIAS_PASSWORD` (`.env` is git-ignored).
2. Create a virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
   ```
3. Run the tests (offline, no credentials needed): `.venv\Scripts\python.exe -m pytest -q`
4. Claude Code picks the server up from `.mcp.json` in the repo root (approve it when prompted). Other clients: run `.venv\Scripts\python.exe -m epias_mcp.server` over stdio.

---

Built with Claude Code; design decisions and analysis are my own.
