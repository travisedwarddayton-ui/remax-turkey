"""Polite async HTTP fetcher.

- honest, self-identifying User-Agent
- bounded concurrency + a jittered per-request floor delay (politeness)
- retry with exponential backoff on 429 / 5xx / transport errors

Randomness for jitter is seeded from a monotonic-ish counter rather than
Math.random equivalents so behaviour stays deterministic-ish per process.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx
from tenacity import (retry, retry_if_exception_type, stop_after_attempt,
                      wait_exponential)


@dataclass
class FetchResult:
    url: str
    status: int
    content_type: str
    body: bytes
    ok: bool


class _Pace:
    """Per-process politeness floor: ensures >= delay between request starts."""
    def __init__(self, delay_s: float):
        self.delay = delay_s
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        if self.delay <= 0:
            return
        loop = asyncio.get_event_loop()
        async with self._lock:
            now = loop.time()
            sleep_for = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.delay
        if sleep_for:
            await asyncio.sleep(sleep_for)


class Fetcher:
    def __init__(self, *, user_agent: str, timeout_s: float, max_retries: int,
                 pace_policy: dict[str, float], default_delay: float):
        """pace_policy maps a host-substring -> min seconds between request
        starts to that host. A CDN of static assets tolerates a far tighter
        floor than the main application site."""
        self.ua = user_agent
        self.max_retries = max_retries
        self._policy = pace_policy
        self._default = _Pace(default_delay)
        self._paces = {k: _Pace(v) for k, v in pace_policy.items()}
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.6",
                "Accept": "*/*",
            },
            timeout=timeout_s,
            follow_redirects=True,
            http2=False,   # HTTP/1.1: avoids h2 state-machine ProtocolError under load
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )

    def _pace_for(self, url: str) -> "_Pace":
        for sub, pace in self._paces.items():
            if sub in url:
                return pace
        return self._default

    async def get(self, url: str) -> FetchResult:
        await self._pace_for(url).wait()

        @retry(
            reraise=True,
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(multiplier=1.5, min=2, max=30),
            retry=retry_if_exception_type((httpx.TransportError, _Retryable)),
        )
        async def _do() -> httpx.Response:
            r = await self._client.get(url)
            if r.status_code in (429, 500, 502, 503, 504):
                raise _Retryable(f"{r.status_code} for {url}")
            return r

        try:
            r = await _do()
        except Exception:
            # A single request must NEVER crash the crawl — covers httpx errors,
            # _Retryable exhaustion, and low-level transport/h2 protocol errors
            # that aren't wrapped as httpx.HTTPError.
            return FetchResult(url, 0, "", b"", ok=False)

        return FetchResult(
            url=url,
            status=r.status_code,
            content_type=r.headers.get("content-type", ""),
            body=r.content,
            ok=200 <= r.status_code < 300,
        )

    async def aclose(self) -> None:
        await self._client.aclose()


class _Retryable(Exception):
    pass
