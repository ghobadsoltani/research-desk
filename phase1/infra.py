"""HTTP access with provenance, throttling, retries and proxy support."""

from __future__ import annotations

import hashlib
import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping

from .util import now_iso


@dataclass
class FetchResult:
    source: str
    url: str
    payload: Any = None
    http_status: int = 0
    observed_ts: str | None = None
    raw_hash: str | None = None
    error: str | None = None
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.payload is not None


class HttpFetcher:
    def __init__(self, config: Any, sleeper: Any = time.sleep, clock: Any = time.monotonic):
        self.config = config
        self.sleep = sleeper
        self.clock = clock
        self.as_of_ts: str | None = None
        self._last_call: dict[str, float] = {}
        proxies: dict[str, str] = {}
        for env_name, scheme in (("HTTP_PROXY", "http"), ("HTTPS_PROXY", "https")):
            value = config.env(env_name)
            if value:
                proxies[scheme] = value
        self.opener = (
            urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
            if proxies else urllib.request.build_opener()
        )

    def _throttle(self, source: str) -> None:
        interval = float(self.config.get(f"sources.{source}.min_interval_s", 0) or 0)
        if interval <= 0:
            return
        last = self._last_call.get(source)
        if last is not None:
            wait = interval - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        self._last_call[source] = self.clock()

    def get_json(
        self,
        url: str,
        *,
        source: str,
        params: Mapping[str, Any] | None = None,
        key_env: str | None = None,
        as_of_ts: str | None = None,
    ) -> FetchResult:
        settings = self.config.get(f"sources.{source}", {}) or {}
        if settings.get("enabled", True) is False:
            return FetchResult(source, url, error="api_error", detail="source disabled")
        self._throttle(source)

        full_url = url
        if params:
            full_url = f"{url}?{urllib.parse.urlencode(params)}"
        accept = "application/json"
        if source == "geckoterminal":
            accept = "application/json;version=20230203"
        headers = {"Accept": accept, "User-Agent": "crypto-manager/phase1"}
        if key_env:
            key = self.config.env(key_env)
            if key:
                headers["Authorization"] = f"Bearer {key}"

        timeout = float(settings.get("timeout_s", 8))
        retries = int(settings.get("retries", 1))
        request = urllib.request.Request(full_url, headers=headers, method="GET")
        last_error: str | None = None

        for attempt in range(retries + 1):
            try:
                with self.opener.open(request, timeout=timeout) as response:
                    raw = response.read()
                    status = int(response.status)
                payload = json.loads(raw.decode("utf-8"))
                observed = now_iso()
                digest = "sha256:" + hashlib.sha256(raw).hexdigest()
                # as_of_ts is the cutoff for timestamped rows (trades, candles),
                # not for the HTTP arrival time: a point-in-time response always
                # lands seconds after the snapshot. Source adapters filter each
                # row's own timestamp against the cutoff before it is used.
                return FetchResult(
                    source, full_url, payload=payload, http_status=status,
                    observed_ts=observed, raw_hash=digest,
                )
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                last_error = "rate_limited" if status == 429 else "api_error"
                detail = f"HTTP {status}"
                if attempt < retries and status in {429, 500, 502, 503, 504}:
                    continue
                return FetchResult(source, full_url, http_status=status, error=last_error, detail=detail)
            except urllib.error.URLError as exc:
                reason = exc.reason
                last_error = (
                    "timeout" if isinstance(reason, (socket.timeout, TimeoutError))
                    or "timed out" in str(reason).lower() else "api_error"
                )
                detail = str(reason)
                if attempt < retries:
                    continue
                return FetchResult(source, full_url, error=last_error, detail=detail)
            except (TimeoutError, socket.timeout) as exc:
                last_error = "timeout"
                detail = str(exc)
                if attempt < retries:
                    continue
                return FetchResult(source, full_url, error=last_error, detail=detail)
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                last_error = "no_data"
                detail = str(exc)
                return FetchResult(source, full_url, error=last_error, detail=detail)
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, http.client.HTTPException, OSError) as exc:
                # A reset/aborted connection while reading the body is a transient
                # network error like a timeout; retry it and never abort the run.
                last_error = "connection_reset" if isinstance(exc, ConnectionError) else "api_error"
                detail = str(exc)
                if attempt < retries:
                    continue
                return FetchResult(source, full_url, error=last_error, detail=detail)
            except Exception as exc:  # defensive: a single source must never stop the pipeline
                return FetchResult(source, full_url, error="api_error", detail=str(exc)[:200])

        return FetchResult(source, full_url, error=last_error or "api_error", detail="retries exhausted")


def make_record(
    run_id: str,
    agent: str,
    token_id: str,
    as_of_ts: str,
    source: str,
    field: str,
    value: Any,
    result: FetchResult | None = None,
    null_reason: str | None = None,
) -> dict[str, Any]:
    """One auditable datapoint. Value is null unless it really came from a source."""
    has_value = value is not None and (result is None or result.ok)
    reason = None
    if not has_value:
        reason = null_reason or (result.error if result and result.error else "no_data")
    return {
        "run_id": run_id,
        "agent": agent,
        "token_id": token_id,
        "as_of_ts": as_of_ts,
        "observed_ts": result.observed_ts if result else None,
        "source": source,
        "source_url": result.url if result else None,
        "field": field,
        "value": value if has_value else None,
        "null_reason": reason,
        "http_status": result.http_status if result else 0,
        "raw_hash": result.raw_hash if result else None,
    }
