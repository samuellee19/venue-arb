"""Every 5 minutes: OKX and Deribit perp contexts for the coins Hyperliquid's main dex also lists, beside the same-tick
Hyperliquid contexts, into venue_arb.cex_perp_ctx. OWNER-ONLY (venue_arb/cex_perps.py says why and how units work).

    secrets uv run python -m venue_arb.flows.cex_perps [--dry-run]   # --dry-run fetches and counts, writes nothing

Cadence: 5 minutes, the crypto_perp_ctx cadence. Funding moves on hourly to 8-hourly settlement cycles and a mid gap
between liquid venues closes in seconds, so neither a 1- nor a 5-minute sample catches an executable gap: this is a
survey of the gap's distribution, and 5 minutes gives 288 samples a coin a day for a fifth of the requests and download
(about 1.3 MB a tick, mostly OKX's bulk lists) of a 1-minute cadence. Ten GETs/POSTs a tick, one at a time.

Stops: a 429 skips the venue for this tick. A 403, 451 or non-JSON page (a geoblock) writes STOPS/<venue> and the venue
is not called again until that file is deleted by hand, after Sam has looked; `<venue>_reachable` fails meanwhile.
"""

import argparse
import sys
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import obs
from prefect import flow, get_run_logger
from qa import checks, db, store

from venue_arb import cex_perps, http
from venue_arb.config import PIPELINE_PREFIX
from venue_arb.sources import deribit, hyperliquid, okx

PIPELINE = f"{PIPELINE_PREFIX}_cex_perps"
TABLE = cex_perps.TABLE
STOPS = Path("data/private/cex_stopped")
VENUES = {"okx": okx.fetch, "deribit": deribit.fetch}
# matched Hyperliquid coins a tick; set 2026-11-20 at about 80% of the dry run's 146 (OKX) and 89 (Deribit)
FLOORS = {"okx": 115, "deribit": 70}


def collect(hl_fetch, venues: dict, ts: datetime, stops: Path = STOPS) -> tuple[list[dict], list[checks.Result]]:
    """(rows, check results). A venue failure is a failed check, never an exception; Hyperliquid's own propagates."""
    hl = {c.symbol: c for c in hl_fetch() if not c.delisted}
    rows, results, coins = [], [], set()
    for venue, fetch in venues.items():
        name = f"{venue}_reachable"
        if (stop := stops / venue).exists():
            results.append(checks.Result(name, False, detail=f"stopped by {stop}: {stop.read_text()}"[:500],
                                         target=TABLE))
            continue
        try:
            quotes = fetch()
        except http.Refused as e:
            if e.blocked:
                stops.mkdir(parents=True, exist_ok=True)
                stop.write_text(f"{ts:%Y-%m-%dT%H:%M}Z {e}\n")
            results.append(checks.Result(name, False, e.status, detail=str(e), target=TABLE))
            continue
        except Exception as e:  # noqa: BLE001 — one venue down must not cost the other
            results.append(checks.Result(name, False, detail=type(e).__name__, target=TABLE))
            continue
        got, off = cex_perps.rows(quotes, hl, ts)
        n = len({r["coin"] for r in got})
        results += [
            checks.Result(name, True, len(quotes), target=TABLE),
            checks.Result(f"{venue}_matched_coins", n >= FLOORS[venue], n, FLOORS[venue], target=TABLE),
            checks.Result(f"{venue}_name_mismatch", not off, len(off), 0, detail=", ".join(off)[:500],
                          severity="warn", target=TABLE),
        ]
        rows += got
        coins |= {r["coin"] for r in got}
    rows += cex_perps.hl_rows(hl, coins, ts)
    return rows, results


@flow(name=PIPELINE)
@obs.job("venue-arb.cex_perps")
def cex_perps_flow(dry_run: bool = False, pipeline: str = PIPELINE) -> dict:
    log = get_run_logger()
    run_id = obs.current().id
    results: list[checks.Result] = []
    try:
        ts = datetime.now(UTC)
        with obs.step("fetch"):
            rows, results = collect(partial(hyperliquid.fetch_ctxs, hyperliquid.post_json, ""), VENUES, ts)
        by_venue = {v: sum(r["venue"] == v for r in rows) for v in (*VENUES, "hyperliquid")}
        if rows and not dry_run:
            with obs.step("insert", rows=len(rows)):
                db.ch().insert(TABLE, [[r[c] for c in cex_perps.COLUMNS] for r in rows], column_names=cex_perps.COLUMNS)
        log.info("cex perps %s: %s", "dry run" if dry_run else "inserted", by_venue)
        checks.enforce(results)
        return by_venue
    except checks.DataQualityError as e:
        log.error("QA failed: %s", e)
        raise
    except Exception as e:
        results.append(checks.Result("flow_exception", False, detail=type(e).__name__, target=pipeline))
        raise
    finally:
        if not dry_run:
            with db.pg() as conn:
                store.record(conn, pipeline, run_id, results)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m venue_arb.flows.cex_perps")
    ap.add_argument("--dry-run", action="store_true", help="fetch and count; no insert, no check record")
    print(cex_perps_flow(dry_run=ap.parse_args(argv).dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
