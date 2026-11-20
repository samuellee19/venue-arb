import time
from urllib.parse import urlparse

import httpx


def get_json(url: str, params: dict | None = None, delay: float = 0.1, tries: int = 4) -> dict | list:
    """Polite GET. Retries 429/5xx/transport errors; {} on 404. Errors name the path only, never the query."""
    r = _get(url, params, delay, tries)
    return {} if r is None else r.json()


def get_bytes(url: str, delay: float = 0.1, tries: int = 4) -> bytes | None:
    """Same polite GET for binary bodies; None on 404."""
    r = _get(url, None, delay, tries)
    return None if r is None else r.content


def _get(url: str, params: dict | None, delay: float, tries: int):
    path = urlparse(url).path
    time.sleep(delay)
    for i in range(tries):
        try:
            r = httpx.get(url, params=params, timeout=30)
            if r.status_code == 404:
                return None
            if r.status_code != 429 and r.status_code < 500:
                r.raise_for_status()
                return r
            why = f"HTTP {r.status_code}"
        except httpx.HTTPStatusError as e:
            raise RuntimeError(f"GET {path} failed: HTTP {e.response.status_code}") from None
        except httpx.TransportError as e:
            why = type(e).__name__
        if i < tries - 1:
            time.sleep(delay + 2**i)
    raise RuntimeError(f"GET {path} failed after {tries} tries: {why}")


class Refused(RuntimeError):
    """The venue said no: 429 (stop for this tick), or 403/451/a non-JSON page (`blocked`: a geoblock, stop for good)."""

    def __init__(self, path: str, status: int, blocked: bool):
        super().__init__(f"GET {path} refused: HTTP {status}{'' if status != 200 else ' non-JSON page'}")
        self.status, self.blocked = status, blocked


def get_public(url: str, params: dict | None = None, delay: float = 0.5, tries: int = 3, get=None) -> dict | list:
    """Paced GET for the owner-only CEX sources (OKX, Deribit), called one at a time. Unlike get_json a 429, 403 or 451
    is never retried: it raises Refused at once, so a rate limit or a geoblock is not hammered. 5xx and transport
    errors are retried. Errors name the path only, never the query."""
    get = get or httpx.get
    path = urlparse(url).path
    why = ""
    for i in range(tries):
        time.sleep(delay if i == 0 else delay + 2**i)
        try:
            r = get(url, params=params, timeout=30)
        except httpx.TransportError as e:
            why = type(e).__name__
            continue
        if r.status_code in (403, 429, 451):
            raise Refused(path, r.status_code, blocked=r.status_code != 429)
        if r.status_code >= 500:
            why = f"HTTP {r.status_code}"
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"GET {path} failed: HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise Refused(path, r.status_code, blocked=True) from None  # an HTML block page answers 200
    raise RuntimeError(f"GET {path} failed after {tries} tries: {why}")
