from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from venue_arb import collect_perps as cp
from venue_arb.sources.hyperliquid import Label, PerpCtx, PerpLevel
from venue_arb.sources.schwab import Quote, SchwabAuthError

NOW = datetime(2026, 10, 22, 18, 0, tzinfo=UTC)


@dataclass
class Result:  # minimal stand-in for qa.checks.Result (CI has no platform checkout)
    check: str
    passed: bool
    observed: float | None = None
    threshold: float | None = None
    detail: str = ""
    severity: str = "error"
    target: str = ""


FAKE_CHECKS = SimpleNamespace(
    Result=Result,
    expect_rows=lambda n, target: Result("expect_rows", n >= 1, n, 1, target=target),
    expect_schema=lambda rows, contract, target, nullable=frozenset(): Result("expect_schema", True, target=target),
)


def ctx(symbol, mid=100.0, delisted=False):
    return PerpCtx(symbol, 100.0, 100.5, mid, 1e-5, None, 10.0, 1e6, True, 10, delisted)


LABELS = {f"xyz:{s}": Label(f"xyz:{s}", "schwab", s, "NASDAQ", "USD", s) for s in ("NVDA", "AAPL")}
LABELS["xyz:GOLD"] = Label("xyz:GOLD", "none", None, "", "USD", "Gold")
CTXS = [ctx("xyz:NVDA"), ctx("xyz:AAPL", mid=None), ctx("xyz:NEWCO"), ctx("xyz:OLD", delisted=True)]
BOOK = [PerpLevel("bid", 0, 99.9, 5.0), PerpLevel("ask", 0, 100.1, 4.0)]
QUOTES = {s: Quote(s, 99.8, 100.2, 100.0, 200.0, None, NOW - timedelta(seconds=3)) for s in ("NVDA", "AAPL")}


def fresh():
    return ({"books": [], "ctx": [], "refs": [], "crypto": [], "macro": []},
            {"books": [0, 0, 0], "ctx": [0, 0, 0], "refs": [0, 0, 0], "crypto": [0, 0, 0], "macro": [0, 0, 0],
             "schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": []})


def test_tick_fills_three_buffers_and_quotes_once():
    buf, stats = fresh()
    calls = []
    perps = cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW - timedelta(seconds=2), BOOK), lambda syms: calls.append(syms) or QUOTES,
                    buf, stats, NOW)
    assert calls == [["NVDA", "AAPL"]] and len(buf["ctx"]) == 3 and len(buf["books"]) == 3 * len(BOOK)
    assert {r["symbol"] for r in buf["refs"]} == {"xyz:NVDA", "xyz:AAPL"}
    assert buf["refs"][0]["quote_time"] == QUOTES["NVDA"].quote_time and buf["refs"][0]["ts"] == NOW
    assert [p.symbol for p in perps] == ["xyz:NVDA", "xyz:AAPL", "xyz:NEWCO"]  # unlabeled snapshotted, delisted not
    assert stats["unlabeled"] == ["xyz:NEWCO"] and stats["books"] == [3, 0, 0] and stats["ctx"] == [1, 0, 0]
    aapl = next(r for r in buf["ctx"] if r["symbol"] == "xyz:AAPL")
    assert aapl["mid"] is None and aapl["growth_mode"] == 1
    assert {r["ts"] for k in ("books", "ctx", "refs") for r in buf[k]} == {NOW}  # one tick time across the tables
    assert set(buf["books"][0]) == set(cp.CONTRACTS["books"]) and set(buf["ctx"][0]) == set(cp.CONTRACTS["ctx"])
    assert set(buf["refs"][0]) == set(cp.CONTRACTS["refs"])


def test_book_failure_counted_not_raised():
    buf, stats = fresh()

    def book(s):
        if s == "xyz:AAPL":
            raise TimeoutError
        return NOW, BOOK

    cp.tick(None, LABELS, lambda: CTXS, book, lambda syms: QUOTES, buf, stats, NOW)
    assert stats["books"] == [3, 1, 0] and len(buf["books"]) == 2 * len(BOOK)


def test_empty_book_counted():
    buf, stats = fresh()
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, []), lambda syms: QUOTES, buf, stats, NOW)
    assert stats["books"] == [3, 0, 3] and buf["books"] == []


def test_schwab_auth_error_counted_and_perp_side_continues():
    buf, stats = fresh()

    def expired(syms):
        raise SchwabAuthError("401")

    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), expired, buf, stats, NOW)
    assert buf["refs"] == [] and stats["schwab_auth"] == 1 and stats["refs"] == [0, 0, 0]
    assert len(buf["ctx"]) == 3 and len(buf["books"]) == 3 * len(BOOK)


def test_quote_failure_counted_and_missing_quote_is_empty():
    buf, stats = fresh()

    def down(syms):
        raise TimeoutError

    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), down, buf, stats, NOW)
    # a Schwab fault is the stock leg's warn, not the refs table's error-severity fetch_errors
    assert stats["refs"] == [0, 0, 0] and stats["schwab_auth"] == 0 and stats["schwab_fetch_errors"] == 1
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), lambda syms: {"NVDA": QUOTES["NVDA"]}, buf, stats, NOW)
    assert stats["refs"] == [1, 0, 1] and [r["symbol"] for r in buf["refs"]] == ["xyz:NVDA"]


def test_ctx_failure_reuses_previous_catalog():
    buf, stats = fresh()
    prev = cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), lambda syms: QUOTES, buf, stats, NOW)
    buf, stats = fresh()

    def down():
        raise TimeoutError

    perps = cp.tick(prev, LABELS, down, lambda s: (NOW, BOOK), lambda syms: QUOTES, buf, stats, NOW)
    assert perps == prev and stats["ctx"] == [1, 1, 0] and buf["ctx"] == [] and len(buf["books"]) == 3 * len(BOOK)


def test_no_schwab_client_skips_quotes():
    buf, stats = fresh()
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), None, buf, stats, NOW)
    assert buf["refs"] == [] and stats["refs"] == [0, 0, 0]


def test_flush_results_warn_day_before_expiry():
    issued = NOW - timedelta(days=6, hours=1)
    res = {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": ["xyz:NEWCO"]}, issued, NOW)}
    assert not res["schwab_token_expires"].passed and res["schwab_token_expires"].severity == "error"  # pushes
    assert not res["unlabelled_perps"].passed and "xyz:NEWCO" in res["unlabelled_perps"].detail
    assert res["schwab_auth"].passed


def test_flush_results_healthy_and_auth_failed():
    issued = NOW - timedelta(days=1)
    res = {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": []}, issued, NOW)}
    assert all(r.passed for r in res.values())
    res = {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 2, "schwab_fetch_errors": 0, "unlabeled": []}, issued, NOW)}
    assert not res["schwab_auth"].passed and res["schwab_auth"].severity == "error"  # pushes


def test_flush_results_without_token_warns_and_skips_expiry():
    res = {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": []}, None, NOW)}
    assert not res["schwab_auth"].passed and res["schwab_auth"].detail == "SCHWAB_REFRESH_TOKEN not set"
    assert "schwab_token_expires" not in res


def test_flush_loads_each_table_and_resets_stats():
    buf, stats = fresh()
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), lambda syms: QUOTES, buf, stats, NOW)
    loaded, recorded = {}, []
    out = cp.flush(buf, lambda key: (lambda rows: loaded.setdefault(key, rows)), recorded.extend, list, FAKE_CHECKS,
                   stats, NOW - timedelta(days=1), NOW)
    assert {k: len(v) for k, v in loaded.items()} == {"books": 6, "ctx": 3, "refs": 2}
    assert {r.target for r in out if r.check == "expect_rows"} == {f"{t}:{k}" for k, t in cp.TABLES.items()
                                                                   if k not in ("crypto", "macro")}  # not tried this tick
    assert recorded == out and buf == {"books": [], "ctx": [], "refs": [], "crypto": [], "macro": []}
    assert stats["books"] == [0, 0, 0] and stats["schwab_auth"] == 0


def test_flush_skips_refs_when_nothing_was_tried():
    buf, stats = fresh()
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), None, buf, stats, NOW)
    out = cp.flush(buf, lambda key: (lambda rows: None), lambda r: None, list, FAKE_CHECKS, stats, None, NOW)
    assert not [r for r in out if r.target.endswith(":refs")]
    assert next(r for r in out if r.check == "schwab_auth").detail == "SCHWAB_REFRESH_TOKEN not set"


def test_schwab_fetch_failure_is_a_warn_and_refs_raise_no_error():
    buf, stats = fresh()

    def down(syms):
        raise TimeoutError

    for _ in range(3):
        cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), down, buf, stats, NOW)
    out = cp.flush(buf, lambda key: (lambda rows: None), lambda r: None, list, FAKE_CHECKS, stats,
                   NOW - timedelta(days=1), NOW)
    [warn] = [r for r in out if r.check == "schwab_fetch_errors"]
    assert not warn.passed and warn.severity == "warn" and warn.observed == 3
    assert not [r for r in out if not r.passed and r.severity == "error"]  # the perp side is healthy
    assert stats["schwab_fetch_errors"] == 0
    cp.tick(None, LABELS, lambda: CTXS, lambda s: (NOW, BOOK), lambda syms: {}, buf, stats, NOW)  # quotes all missing
    out = cp.flush(buf, lambda key: (lambda rows: None), lambda r: None, list, FAKE_CHECKS, stats,
                   NOW - timedelta(days=1), NOW)
    [rows] = [r for r in out if r.check == "expect_rows" and r.target.endswith(":refs")]
    assert not rows.passed and rows.severity == "warn"


def test_label_reload_keeps_the_last_good_labels(caplog):
    good = (LABELS, {"xyz:SPX"})

    def bad():
        raise ValueError("bad label row 'xyz:FOO'")

    assert cp.reload_labels(good, lambda: {"x": 1}, lambda: set()) == ({"x": 1}, set())
    with caplog.at_level("ERROR"):
        assert cp.reload_labels(good, bad, lambda: set()) == good
    assert "ValueError" in caplog.text
    with pytest.raises(ValueError):
        cp.reload_labels(({}, set()), bad, lambda: set())  # nothing good yet: the cycle fails and retries


def test_token_check_pushes_two_days_ahead():
    # an error-severity failure is what the platform alerter pushes to Telegram; warn only reaches the daily summary
    from venue_arb.sources import schwab

    def results(hours_left):
        issued = NOW - (schwab.refresh_expires_at(NOW) - NOW) + timedelta(hours=hours_left)  # token expires in hours_left
        return {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": []}, issued, NOW)}

    assert results(60)["schwab_token_expires"].passed
    r = results(36)["schwab_token_expires"]
    assert not r.passed and r.severity == "error" and r.threshold == 48
    missing = {r.check: r for r in cp.flush_results(FAKE_CHECKS, {"schwab_auth": 0, "schwab_fetch_errors": 0, "unlabeled": []}, None, NOW)}
    assert missing["schwab_auth"].severity == "error"


def test_crypto_snapshot_keeps_live_perps_and_counts_a_failure():
    """This test would catch a delisted coin in the open-interest record, or a failed main-venue call stopping the tick."""
    buf, stats = fresh()
    cp.snapshot_crypto(lambda: [ctx("BTC"), ctx("ETH"), ctx("OLDCOIN", delisted=True)], buf, stats, NOW)
    assert [r["symbol"] for r in buf["crypto"]] == ["BTC", "ETH"] and buf["crypto"][0]["open_interest"] == 10.0
    assert set(buf["crypto"][0]) == set(cp.CONTRACTS["crypto"])

    def down():
        raise TimeoutError

    cp.snapshot_crypto(down, buf, stats, NOW)
    assert stats["crypto"] == [2, 1, 0] and len(buf["crypto"]) == 2
    loaded = {}
    cp.flush(buf, lambda key: (lambda rows: loaded.setdefault(key, rows)), lambda r: None, list, FAKE_CHECKS, stats,
             NOW - timedelta(days=1), NOW)
    assert len(loaded["crypto"]) == 2 and buf["crypto"] == []


def test_excluded_perps_go_to_macro_contexts_only():
    """This test would catch a macro perp in the stock tables (ctx, books, quotes), a delisted one in the macro record,
    or an excluded name flagged as unlabeled."""
    buf, stats = fresh()
    books = []
    ctxs = [*CTXS, ctx("xyz:SP500"), ctx("xyz:EUR"), ctx("xyz:YMTC", delisted=True)]
    cp.tick(None, LABELS, lambda: ctxs, lambda s: books.append(s) or (NOW, BOOK), lambda syms: QUOTES, buf, stats, NOW,
            excluded={"xyz:SP500", "xyz:EUR", "xyz:YMTC"})
    assert [r["symbol"] for r in buf["macro"]] == ["xyz:SP500", "xyz:EUR"] and stats["macro"][0] == 1
    assert set(buf["macro"][0]) == set(cp.CONTRACTS["macro"])
    assert "xyz:SP500" not in {r["symbol"] for r in buf["ctx"]} | set(books)
    assert stats["unlabeled"] == ["xyz:NEWCO"]
    loaded = {}
    cp.flush(buf, lambda key: (lambda rows: loaded.setdefault(key, rows)), lambda r: None, list, FAKE_CHECKS, stats,
             NOW - timedelta(days=1), NOW)
    assert len(loaded["macro"]) == 2 and buf["macro"] == []


def test_other_deployer_books_only_with_a_trade_xyz_twin():
    """This test would catch io books fetched for a stock trade.xyz does not list, or a pre-IPO book dropped."""
    labels = {**LABELS, "io:NVDA": Label("io:NVDA", "schwab", "NVDA", "NASDAQ", "USD", "NVIDIA"),
              "io:IONQ": Label("io:IONQ", "schwab", "IONQ", "NYSE", "USD", "IonQ"),
              "io:OAI": Label("io:OAI", "none", None, "", "USD", "OpenAI", "pre_ipo")}
    assert cp.wants_book("xyz:NVDA", labels) and cp.wants_book("io:NVDA", labels) and cp.wants_book("io:OAI", labels)
    assert not cp.wants_book("io:IONQ", labels)
    buf, stats = fresh()
    books = []
    cp.tick(None, labels, lambda: [ctx(s) for s in ("xyz:NVDA", "io:NVDA", "io:IONQ")],
            lambda s: books.append(s) or (NOW, BOOK), None, buf, stats, NOW)
    assert sorted(books) == ["io:NVDA", "xyz:NVDA"] and len(buf["ctx"]) == 3
