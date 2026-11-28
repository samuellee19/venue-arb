from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from venue_arb import cex_perps, http
from venue_arb.cex_perps import Quote, hl_coin
from venue_arb.sources import deribit, okx
from venue_arb.sources.hyperliquid import PerpCtx

TS = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).parents[1]


def hl(symbol, mark, mid=None, funding=1e-5):
    return PerpCtx(symbol, mark, mark, mid or mark, funding, 0.0, 10.0, 1e6, False, 20)


def q(symbol, base, quote, mark, usd=1.0, venue="okx"):
    return Quote(venue, symbol, base, quote, usd, mark, mark, mark, 2e-5, None, 1.0, 1.0)


def test_hl_coin_handles_k_coins():
    coins = {"BTC", "kPEPE"}
    assert hl_coin("BTC", coins) == ("BTC", 1.0)
    assert hl_coin("1000PEPE", coins) == ("kPEPE", 1.0)
    assert hl_coin("PEPE", coins) == ("kPEPE", 1000.0)
    assert hl_coin("DOGE", coins) is None


def test_rows_normalize_to_usd_and_hl_units_and_drop_other_coins():
    book = {"BTC": hl("BTC", 60_000.0), "kPEPE": hl("kPEPE", 0.01), "ME": hl("ME", 1.0)}
    quotes = [q("BTC-USDT-SWAP", "BTC", "USDT", 60_100.0, usd=0.998), q("PEPE-USDT-SWAP", "PEPE", "USDT", 0.00001),
              q("ME-USDT-SWAP", "ME", "USDT", 3.0), q("XYZ-USDT-SWAP", "XYZ", "USDT", 1.0)]
    rows, off = cex_perps.rows(quotes, book, TS)
    assert off == ["ME-USDT-SWAP"]  # same ticker, 3x the price: another coin
    btc, pepe = rows
    assert btc["mark"] == pytest.approx(60_100 * 0.998) and btc["usd_per_quote"] == 0.998
    assert pepe["coin"] == "kPEPE" and pepe["px_scale"] == 1000.0 and pepe["mid"] == pytest.approx(0.01)
    assert set(btc) == set(cex_perps.COLUMNS)
    (h,) = cex_perps.hl_rows(book, {"BTC"}, TS)
    assert cex_perps.rows([q("PURR-USDT-SWAP", "PURR", "USDT", 7.8)], {"PURR": hl("PURR", 0.08)}, TS) == ([], [])
    assert h["venue"] == "hyperliquid" and h["index_px"] == 60_000.0 and h["open_interest"] == 600_000.0


def _okx_get(url, params):
    path = url.removeprefix(okx.BASE)
    if path == "/public/mark-price":
        data = [{"instId": "BTC-USDT-SWAP", "markPx": "60000"}, {"instId": "BTC-USD-SWAP", "markPx": "60010"},
                {"instId": "BTC-USDC-SWAP", "markPx": "60000"}]
    elif path == "/market/tickers":
        data = [{"instId": "BTC-USDT-SWAP", "bidPx": "59994", "askPx": "60006", "last": "60000", "volCcy24h": "2"},
                {"instId": "BTC-USD-SWAP", "bidPx": "", "askPx": "60011", "last": "60010", "volCcy24h": "1"}]
    elif path == "/public/funding-rate":
        data = [{"instId": "BTC-USDT-SWAP", "fundingRate": "0.0004", "fundingTime": "28800000",
                 "nextFundingTime": "43200000", "premium": "-0.0001"}]  # a 4-hour period
    elif path == "/public/open-interest":
        data = [{"instId": "BTC-USDT-SWAP", "oiUsd": "5000"}]
    else:
        data = ([{"instId": "BTC-USDT", "idxPx": "60005"}] if params["quoteCcy"] == "USDT"
                else [{"instId": "USDT-USD", "idxPx": "0.999"}, {"instId": "BTC-USD", "idxPx": "60001"}])
    return {"code": "0", "data": data}


def test_okx_fetch():
    lin, inv = okx.fetch(_okx_get)  # the USDC swap has no suffix rule: skipped
    assert (lin.base, lin.quote, lin.usd_per_quote, lin.mid, lin.index_px) == ("BTC", "USDT", 0.999, 60000.0, 60005.0)
    assert lin.funding_h == pytest.approx(0.0001) and lin.premium == -0.0001 and lin.open_interest == 5000.0
    assert lin.day_volume_usd == pytest.approx(2 * 60000 * 0.999) and lin.spread_bps == pytest.approx(2.0)
    assert (inv.quote, inv.usd_per_quote, inv.mid, inv.funding_h, inv.index_px) == ("USD", 1.0, None, None, 60001.0)
    assert inv.spread_bps is None


def test_okx_error_code_raises():
    with pytest.raises(RuntimeError, match="code 50011"):
        okx.fetch(lambda url, params: {"code": "50011", "data": []})


def test_deribit_fetch_oi_units():
    def get(url, params):
        rows = {"BTC": [{"instrument_name": "BTC-PERPETUAL", "base_currency": "BTC", "quote_currency": "USD",
                         "mark_price": 60000.0, "open_interest": 9e8, "funding_8h": 8e-5, "mid_price": 60000.5,
                         "estimated_delivery_price": 60001.0, "volume_usd": 1e9},
                        {"instrument_name": "BTC-27NOV26", "base_currency": "BTC", "quote_currency": "USD",
                         "mark_price": 60100.0}],
                "ETH": [],
                "USDC": [{"instrument_name": "1000PEPE_USDC-PERPETUAL", "base_currency": "1000PEPE",
                          "quote_currency": "USDC", "mark_price": 0.01, "open_interest": 1e6, "funding_8h": None,
                          "mid_price": None, "estimated_delivery_price": 0.01, "volume_usd": 5.0}]}
        return {"result": rows[params["currency"]]}
    inv, lin = deribit.fetch(get)
    assert inv.open_interest == 9e8 and inv.funding_h == pytest.approx(1e-5) and inv.index_px == 60001.0
    assert lin.base == "1000PEPE" and lin.open_interest == pytest.approx(1e4) and lin.funding_h is None


class _R:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


@pytest.mark.parametrize(("status", "body", "blocked"), [(429, {}, False), (451, {}, True), (403, {}, True),
                                                         (200, None, True)])
def test_get_public_stops_at_once(status, body, blocked):
    calls = []

    def get(url, **kw):
        calls.append(url)
        return _R(status, body)
    with pytest.raises(http.Refused) as e:
        http.get_public("https://x.test/a?k=v", delay=0, get=get)
    assert len(calls) == 1 and e.value.blocked is blocked and e.value.status == status


def test_get_public_retries_5xx_and_transport(monkeypatch):
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    seq = [httpx.ConnectError("x"), _R(502), _R(200, {"ok": 1})]

    def get(url, **kw):
        x = seq.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    assert http.get_public("https://x.test/a", delay=0, get=get) == {"ok": 1}


def test_collect_stops_a_geoblocked_venue_for_good(tmp_path):
    pytest.importorskip("qa")
    from venue_arb.flows import cex_perps as flow

    calls = []

    def blocked():
        calls.append(1)
        raise http.Refused("/api", 451, blocked=True)

    def fine():
        return [q("BTC-PERPETUAL", "BTC", "USD", 60_000.0, venue="deribit")]
    venues = {"okx": blocked, "deribit": fine}
    hl_fetch = lambda: [hl("BTC", 60_000.0)]
    for _ in range(2):
        rows, results = flow.collect(hl_fetch, venues, TS, tmp_path)
    assert len(calls) == 1 and (tmp_path / "okx").read_text().startswith("2026-11-20T12:00Z")
    by = {r.check: r for r in results}
    assert not by["okx_reachable"].passed and "stopped" in by["okx_reachable"].detail
    assert by["deribit_reachable"].passed and not by["deribit_matched_coins"].passed  # 1 coin < floor
    assert sorted(r["venue"] for r in rows) == ["deribit", "hyperliquid"]


def test_owner_only_nothing_published_reads_the_table():
    """The publisher, bundle, public server and the terminal (friends' site and MCP) never name the table or venues."""
    public = [ROOT / "venue_arb/publish.py", ROOT / "venue_arb/bundle.py", *ROOT.glob("dashboard/**/*.py"),
              *ROOT.glob("deploy/server/**/*.py")]
    terminal = ROOT.parent / "terminal"
    public += [p for p in terminal.rglob("*.py") if ".venv" not in p.parts] if terminal.exists() else []
    hits = [p for p in public if any(s in p.read_text(errors="ignore") for s in ("cex_perp", "sources.okx",
                                                                                   "sources.deribit", "cex_perps"))]
    assert public and not hits
