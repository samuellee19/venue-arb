"""OKX and Deribit perps against Hyperliquid's main-dex crypto perps: matching, unit normalization and the gap query.

OWNER-ONLY. Both venues' terms restrict US persons and have not been read; Sam allowed their keyless public market-data
endpoints on 2026-11-20 on the condition that nothing from them leaves the box: the publisher, the bundle, the
dashboard, the research note, the terminal and its MCP never read `venue_arb.cex_perp_ctx` (tests/test_cex_perps.py
greps for it). No account, no key, no VPN; a 403/451 or a non-JSON page stops the venue for good (flows/cex_perps.py).

Units. Every stored price is USD per one unit of the Hyperliquid coin, so venues compare directly:
- Contract size never enters: OKX and Deribit quote swap prices per one base coin whatever the contract value
  (OKX ctVal, Deribit contract_size), and open interest / volume come from the venues' own USD figures.
- Hyperliquid's k-coins are 1,000 base units (kPEPE = 1000 PEPE): OKX `PEPE-USDT-SWAP` gets px_scale 1000, Deribit
  `1000PEPE_USDC-PERPETUAL` px_scale 1.
- USDT: OKX USDT-margined prices are converted with OKX's own `USDT-USD` index, fetched in the same tick
  (usd_per_quote). USDC is taken as 1 USD for Hyperliquid and Deribit's USDC perps alike (OKX's USDC-USD index
  read 1 on 2026-11-20, when USDT-USD read 0.998). ponytail: no USDC-USD conversion; add OKX's index if USDC drifts.
Raw venue price = stored / (usd_per_quote * px_scale).

Index basis (dry run 2026-11-20): every venue's mid sat 17 to 24 bps below Hyperliquid's for BTC, ETH and SOL, Deribit's
USDC perps included, which need no conversion. Hyperliquid's oracle follows USDT-quoted spot (USDT-USD was 0.998), the
others' indices follow USD, so a USD-terms gap carries the USDT depeg. The gap query reports both: `mid_gap_med_bps` in
USD and `mid_gap_quote_med_bps` in each venue's own quote currency (USDT left unconverted).

Gaps are gross: venue_arb.fees covers only Hyperliquid's builder dexes, not its main dex, OKX or Deribit.

    secrets uv run python -m venue_arb.cex_perps [--hours 24] [--max-spread 10] [COIN ...]   # gap table
"""

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime

from venue_arb.sources.hyperliquid import PerpCtx

TABLE = "venue_arb.cex_perp_ctx"
COLUMNS = ["ts", "venue", "symbol", "coin", "quote", "px_scale", "usd_per_quote", "mark", "index_px", "mid",
           "funding_h", "premium", "open_interest", "day_volume_usd",
           "spread_bps"]
MAX_DEV = 0.2  # a mark this far off Hyperliquid's (in HL units) is a ticker naming another coin, not a gap
# venue symbols checked by hand to name another coin than HL's same ticker: skipped quietly, so the name_mismatch
# warning is left for new collisions. PURR: OKX 7.81 vs HL 0.0809 on 2026-11-27 (HL's PURR is the Hyperliquid meme)
OTHER_COIN = frozenset({"PURR-USDT-SWAP"})


@dataclass(frozen=True)
class Quote:
    """One venue perp in its own units: prices in `quote` per one `base` coin; OI and volume in USD."""
    venue: str
    symbol: str
    base: str
    quote: str  # USDT | USD | USDC
    usd_per_quote: float
    mark: float
    index_px: float | None
    mid: float | None
    funding_h: float | None  # fraction per hour
    premium: float | None  # the venue's own funding premium, where it publishes one
    open_interest: float | None
    day_volume_usd: float | None
    spread_bps: float | None = None  # top-of-book (ask - bid) / mid; thin books have meaningless mids


def hl_coin(base: str, coins) -> tuple[str, float] | None:
    """(Hyperliquid main-dex coin, price scale from one venue base unit to one HL coin) or None."""
    if base in coins:
        return base, 1.0
    if base.startswith("1000") and f"k{base[4:]}" in coins:
        return f"k{base[4:]}", 1.0
    if f"k{base}" in coins:
        return f"k{base}", 1000.0
    return None


def _x(v: float | None, k: float) -> float | None:
    return None if v is None else v * k


def rows(quotes: list[Quote], hl: dict[str, PerpCtx], ts: datetime) -> tuple[list[dict], list[str]]:
    """(rows for the quotes that match a live HL coin, symbols dropped because their mark is over MAX_DEV off HL's)."""
    out, off = [], []
    for q in quotes:
        if q.symbol in OTHER_COIN:
            continue
        m = hl_coin(q.base, hl)
        if m is None or hl[m[0]].mark <= 0:
            continue
        coin, scale = m
        k = q.usd_per_quote * scale
        if abs(q.mark * k / hl[coin].mark - 1) > MAX_DEV:
            off.append(q.symbol)
            continue
        out.append({"ts": ts, "venue": q.venue, "symbol": q.symbol, "coin": coin, "quote": q.quote, "px_scale": scale,
                    "usd_per_quote": q.usd_per_quote, "mark": q.mark * k, "index_px": _x(q.index_px, k),
                    "mid": _x(q.mid, k), "funding_h": q.funding_h, "premium": q.premium,
                    "open_interest": q.open_interest, "day_volume_usd": q.day_volume_usd,
                    "spread_bps": q.spread_bps})
    return out, off


def hl_rows(hl: dict[str, PerpCtx], coins: set[str], ts: datetime) -> list[dict]:
    """The same-tick Hyperliquid row (venue 'hyperliquid', index = oracle) for each matched coin."""
    return [{"ts": ts, "venue": "hyperliquid", "symbol": c, "coin": c, "quote": "USDC", "px_scale": 1.0,
             "usd_per_quote": 1.0, "mark": hl[c].mark, "index_px": hl[c].oracle, "mid": hl[c].mid,
             "funding_h": hl[c].funding_h, "premium": hl[c].premium,
             "open_interest": hl[c].open_interest * hl[c].mark,  # the venue reports coins
             "day_volume_usd": hl[c].day_volume_usd, "spread_bps": None}
            for c in sorted(coins)]


# Per coin and venue symbol over the window, against the Hyperliquid row of the same tick (one ts per tick; the venues
# are fetched one after another within about 7 s). Gaps in bps, venue minus Hyperliquid. Mark gap (median): marks are
# index-anchored, so it holds on any book. Mid gaps count only ticks whose venue spread is at most {max_spread} bps (thin
# Deribit books quote mids 20% off): median in USD, median in the venue's own quote, mean and p95 of |USD gap|. Hourly
# funding (mean). Premium as mid / index - 1 on each side (mean, same spread filter), one definition for every venue.
GAPS_SQL = f"""
WITH h AS (
    SELECT ts, coin, mark, mid, funding_h, mid / index_px - 1 AS prem FROM {TABLE}
    WHERE venue = 'hyperliquid' AND ts >= now() - toIntervalHour({{hours:UInt32}})
)
SELECT c.coin, c.venue, c.symbol, count() AS n, countIf(ok) AS n_mid,
       round(median((c.mark / h.mark - 1) * 1e4), 2) AS mark_gap_med_bps,
       round(medianIf((c.mid / h.mid - 1) * 1e4, ok), 2) AS mid_gap_med_bps,
       round(medianIf((c.mid / c.usd_per_quote / h.mid - 1) * 1e4, ok), 2) AS mid_gap_quote_med_bps,
       round(avgIf(abs(c.mid / h.mid - 1), ok) * 1e4, 2) AS mid_gap_abs_bps,
       round(quantileIf(0.95)(abs(c.mid / h.mid - 1) * 1e4, ok), 2) AS mid_gap_abs_p95_bps,
       round(avg(c.funding_h - h.funding_h) * 1e4, 3) AS funding_gap_bps_h,
       round(avgIf((c.mid / c.index_px - 1) - h.prem, ok) * 1e4, 2) AS premium_gap_bps
FROM (SELECT *, ifNull(spread_bps <= {{max_spread:Float64}}, 0) AS ok FROM {TABLE}
      WHERE venue != 'hyperliquid' AND ts >= now() - toIntervalHour({{hours:UInt32}})
        AND (empty({{coins:Array(String)}}) OR has({{coins:Array(String)}}, coin))) AS c
INNER JOIN h ON c.ts = h.ts AND c.coin = h.coin
GROUP BY c.coin, c.venue, c.symbol
ORDER BY c.coin, c.venue, c.symbol
"""


def gaps(ch, hours: int = 24, coins: list[str] | None = None, max_spread: float = 10.0):
    return ch.query(GAPS_SQL, parameters={"hours": hours, "coins": coins or [], "max_spread": max_spread})


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m venue_arb.cex_perps")
    ap.add_argument("coins", nargs="*", help="Hyperliquid coins (default: every matched coin)")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--max-spread", type=float, default=10.0, help="bps; wider books are left out of mid gaps")
    a = ap.parse_args(argv)
    from qa import db

    r = gaps(db.ch(), a.hours, a.coins, a.max_spread)
    print("\t".join(r.column_names))
    for row in r.result_rows:
        print("\t".join(str(v) for v in row))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
