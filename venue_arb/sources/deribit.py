"""Deribit public market data (keyless GET; owner-only, see venue_arb/cex_perps.py). One book-summary call per
currency, one at a time through http.get_public, which stops at the first 429/403/451."""

from venue_arb import http
from venue_arb.cex_perps import Quote

BASE = "https://www.deribit.com/api/v2/public"
# BTC and ETH hold the inverse (USD-quoted) perpetuals, USDC every linear `<COIN>_USDC-PERPETUAL`. The book summary
# names them, so no get_instruments call: a perpetual is the instrument name ending -PERPETUAL.
CURRENCIES = ("BTC", "ETH", "USDC")


def _f(v) -> float | None:
    return None if v is None else float(v)


def fetch(get=http.get_public) -> list[Quote]:
    out = []
    for cur in CURRENCIES:
        r = get(f"{BASE}/get_book_summary_by_currency", {"currency": cur, "kind": "future"})
        if "result" not in r:
            raise RuntimeError(f"Deribit book summary {cur} answered no result (error code {r.get('error', {}).get('code')})")
        for b in r["result"]:
            if not b["instrument_name"].endswith("-PERPETUAL"):
                continue
            quote, mark, oi = b["quote_currency"], float(b["mark_price"]), _f(b.get("open_interest"))
            f8, bid, ask = _f(b.get("funding_8h")), _f(b.get("bid_price")), _f(b.get("ask_price"))
            out.append(Quote(
                venue="deribit", symbol=b["instrument_name"], base=b["base_currency"], quote=quote, usd_per_quote=1.0,
                mark=mark, index_px=_f(b.get("estimated_delivery_price")),  # the index, for a perpetual
                mid=_f(b.get("mid_price")), funding_h=None if f8 is None else f8 / 8, premium=None,
                # open_interest is USD for the inverse perps, base coins for the linear ones
                open_interest=None if oi is None else (oi if quote == "USD" else oi * mark),
                day_volume_usd=_f(b.get("volume_usd")),
                spread_bps=(ask - bid) / ((ask + bid) / 2) * 1e4 if bid and ask else None,
            ))
    return out
