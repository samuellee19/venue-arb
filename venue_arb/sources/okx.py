"""OKX public market data (keyless GET; owner-only, see venue_arb/cex_perps.py). Every live swap in six bulk calls,
one at a time through http.get_public, which stops at the first 429/403/451."""

from venue_arb import http
from venue_arb.cex_perps import Quote

BASE = "https://www.okx.com/api/v5"
SUFFIX = {"-USDT-SWAP": "USDT", "-USD-SWAP": "USD"}  # linear USDT-margined, inverse coin-margined (USD-quoted)


def _data(get, path: str, **params) -> list[dict]:
    r = get(f"{BASE}{path}", params)
    if r.get("code") != "0":
        raise RuntimeError(f"OKX {path} answered code {r.get('code')}")
    return r["data"]


def _f(v) -> float | None:
    return None if v in (None, "") else float(v)


def _funding_h(f: dict) -> float | None:
    """The current period's rate over the period length (OKX swaps fund every 1, 2, 4 or 8 hours)."""
    rate, t0, t1 = _f(f.get("fundingRate")), _f(f.get("fundingTime")), _f(f.get("nextFundingTime"))
    if rate is None or not t0 or not t1 or t1 <= t0:
        return None
    return rate / ((t1 - t0) / 3.6e6)


def fetch(get=http.get_public) -> list[Quote]:
    """Live USDT- and USD-margined swaps. mark-price lists exactly the live instruments, so no instruments call."""
    marks = {m["instId"]: float(m["markPx"]) for m in _data(get, "/public/mark-price", instType="SWAP")}
    ticks = {t["instId"]: t for t in _data(get, "/market/tickers", instType="SWAP")}
    funds = {f["instId"]: f for f in _data(get, "/public/funding-rate", instId="ANY")}
    ois = {o["instId"]: o for o in _data(get, "/public/open-interest", instType="SWAP")}
    idx = {i["instId"]: float(i["idxPx"]) for q in ("USDT", "USD")
           for i in _data(get, "/market/index-tickers", quoteCcy=q)}
    usd = {"USD": 1.0, "USDT": idx["USDT-USD"]}  # KeyError if OKX stops publishing it: never guess the rate
    out = []
    for inst, mark in marks.items():
        quote = next((q for s, q in SUFFIX.items() if inst.endswith(s)), None)
        if quote is None:
            continue
        pair = inst.removesuffix("-SWAP")
        t, f = ticks.get(inst, {}), funds.get(inst, {})
        bid, ask, last, vol = (_f(t.get(k)) for k in ("bidPx", "askPx", "last", "volCcy24h"))
        out.append(Quote(
            venue="okx", symbol=inst, base=pair.removesuffix(f"-{quote}"), quote=quote, usd_per_quote=usd[quote],
            mark=mark, index_px=idx.get(pair), mid=(bid + ask) / 2 if bid and ask else None, funding_h=_funding_h(f),
            premium=_f(f.get("premium")), open_interest=_f(ois.get(inst, {}).get("oiUsd")),
            # volCcy24h is in base coins for linear and inverse swaps alike
            day_volume_usd=vol * last * usd[quote] if vol is not None and last else None,
            spread_bps=(ask - bid) / ((ask + bid) / 2) * 1e4 if bid and ask else None,
        ))
    return out
