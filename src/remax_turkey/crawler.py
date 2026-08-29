"""Async crawl orchestrator (OpenClaw-style agent).

    discovery (search pagination)
        │  emits listing codes
        ▼
    detail_q ──► N detail workers
                   │ fetch /tr/portfoy/{code}  -> store HTML (text)
                   │ extract image URLs
                   ▼
                image_q ──► M image workers
                              fetch image -> store bytes

Termination (any of):
  - raw-zone byte cap reached  (THE PoC control)   -> stop_event
  - discovery dry / max pages / max listings        -> discovery ends
  - wall-clock run budget                            -> stop_event
  - natural exhaustion: discovery done & queues drained & workers idle

Idempotent + resumable: seen codes/URLs are seeded from the catalog, dedup is
by content hash, and the byte budget is loaded from prior runs.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from .catalog import Catalog
from .config import CrawlerConfig
from .drivers import remax
from .fetcher import Fetcher
from .raw_zone import RawZone


@dataclass
class Stats:
    started: float = field(default_factory=time.monotonic)
    pages_swept: int = 0
    codes_found: int = 0
    listings_fetched: int = 0
    listings_skipped: int = 0
    html_stored: int = 0
    images_stored: int = 0
    images_deduped: int = 0
    fetch_failures: int = 0
    stop_reason: str = ""

    def elapsed(self) -> float:
        return time.monotonic() - self.started


class Crawler:
    def __init__(self, cfg: CrawlerConfig, catalog: Catalog, zone: RawZone,
                 fetcher: Fetcher):
        self.cfg = cfg
        self.cat = catalog
        self.zone = zone
        self.fx = fetcher
        self.stats = Stats()
        self.stop = asyncio.Event()
        self.detail_q: asyncio.Queue[str] = asyncio.Queue(maxsize=2000)
        self.image_q: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=20000)
        self._discovery_done = asyncio.Event()
        self._details_done = asyncio.Event()
        self._seen_codes = catalog.seen_listing_codes()
        self._deadline = (
            self.stats.started + cfg.run_budget_minutes * 60
            if cfg.run_budget_minutes else None
        )

    # ---- helpers ----
    def _budget_blown(self) -> bool:
        return self._deadline is not None and time.monotonic() >= self._deadline

    def _trip(self, reason: str) -> None:
        if not self.stop.is_set():
            self.stats.stop_reason = reason
            self.stop.set()

    # ---- discovery ----
    async def _discover(self) -> None:
        # Stop only at the TRUE end of pagination (consecutive empty pages) or a
        # safety bound — NOT when a page is merely all-already-seen, which is
        # normal on resume (leading pages = listings already captured).
        page, empty_streak = 1, 0
        page_cap = self.cfg.max_search_pages or 5000  # safety against infinite paging
        try:
            while not self.stop.is_set():
                if page > page_cap:
                    break
                if self._budget_blown():
                    self._trip("run-budget"); break

                # Fetch with bounded re-attempts so a TRANSIENT failure is never
                # mistaken for the end of pagination (the bug that capped the
                # first run at page 239). Only a *successful* fetch that returns
                # zero codes counts toward the empty streak.
                codes = None
                for attempt in range(3):
                    r = await self.fx.get(remax.search_url(self.cfg.search_path, page))
                    if r.ok:
                        codes = remax.extract_codes(r.body.decode("utf-8", "replace"))
                        break
                    await asyncio.sleep(2 * (attempt + 1))
                self.stats.pages_swept += 1
                if codes is None:                     # all attempts failed: skip, NOT end
                    self.stats.fetch_failures += 1
                    page += 1
                    continue
                if not codes:                         # genuine empty page => end
                    empty_streak += 1
                    if empty_streak >= self.cfg.discovery_dry_rounds:
                        break
                    page += 1
                    continue
                empty_streak = 0
                for c in codes:                       # enqueue only unseen (resume-safe)
                    if c in self._seen_codes:
                        continue
                    self._seen_codes.add(c)
                    self.stats.codes_found += 1
                    await self.detail_q.put(c)
                    if self.cfg.max_listings and \
                            self.stats.codes_found >= self.cfg.max_listings:
                        return
                page += 1
        finally:
            self._discovery_done.set()

    # ---- detail workers ----
    async def _detail_worker(self) -> None:
        while not self.stop.is_set():
            try:
                code = await asyncio.wait_for(self.detail_q.get(), timeout=2.0)
            except asyncio.TimeoutError:
                if self._discovery_done.is_set() and self.detail_q.empty():
                    return
                continue
            try:
                await self._handle_listing(code)
            except Exception:
                self.stats.fetch_failures += 1   # one bad listing never kills the worker
            finally:
                self.detail_q.task_done()

    async def _handle_listing(self, code: str) -> None:
        url = remax.listing_url(code)
        r = await self.fx.get(url)
        if not r.ok:
            self.stats.fetch_failures += 1
            return
        res = await self.zone.put(r.body, r.content_type or "text/html", url)
        if res.capped:
            self._trip("cap-reached"); return
        self.cat.record_capture(
            sha256=res.sha256, url=url, kind="html",
            content_type=r.content_type, byte_len=res.byte_len,
            http_status=r.status, blob_path=res.blob_path, deduped=res.deduped,
        )
        self.stats.listings_fetched += 1
        if not res.deduped:
            self.stats.html_stored += 1

        img_urls = (remax.extract_image_urls(r.body.decode("utf-8", "replace"),
                                              self.cfg.image_size)
                    if self.cfg.capture_images else [])
        self.cat.upsert_listing(code=code, url=url, detail_sha256=res.sha256,
                                n_images=len(img_urls))
        for iu in img_urls:
            await self.image_q.put((code, iu))
        if self.stats.listings_fetched % 25 == 0:
            self.cat.commit()
            self._progress()

    # ---- image workers ----
    async def _image_worker(self) -> None:
        while not self.stop.is_set():
            try:
                code, iu = await asyncio.wait_for(self.image_q.get(), timeout=2.0)
            except asyncio.TimeoutError:
                if self._details_done.is_set() and self.image_q.empty():
                    return
                continue
            try:
                await self._handle_image(code, iu)
            except Exception:
                self.stats.fetch_failures += 1   # one bad image never kills the worker
            finally:
                self.image_q.task_done()

    async def _handle_image(self, code: str, iu: str) -> None:
        if not self.cat.has_capture_url(iu):
            r = await self.fx.get(iu)
            if not r.ok or not r.body:
                self.stats.fetch_failures += 1
                return
            res = await self.zone.put(r.body, r.content_type or "image/webp", iu)
            if res.capped:
                self._trip("cap-reached"); return
            self.cat.record_capture(
                sha256=res.sha256, url=iu, kind="image",
                content_type=r.content_type, byte_len=res.byte_len,
                http_status=r.status, blob_path=res.blob_path, deduped=res.deduped,
            )
            if res.deduped:
                self.stats.images_deduped += 1
            else:
                self.stats.images_stored += 1
            self.cat.link_image(code, res.sha256)
        else:
            # already captured this exact URL in a prior run/listing
            self.stats.images_deduped += 1

    # ---- progress ----
    def _progress(self) -> None:
        used = self.zone.bytes_used
        pct = 100 * used / self.zone.cap_bytes
        print(
            f"[crawl] {self.stats.elapsed():6.0f}s  "
            f"listings={self.stats.listings_fetched:>5d}  "
            f"img_stored={self.stats.images_stored:>6d} "
            f"img_dedup={self.stats.images_deduped:>6d}  "
            f"zone={used/1024**3:6.2f}/{self.zone.cap_bytes/1024**3:.0f}GiB "
            f"({pct:4.1f}%)  fails={self.stats.fetch_failures}",
            flush=True,
        )

    # ---- run ----
    async def run(self) -> Stats:
        disc = asyncio.create_task(self._discover())
        details = [asyncio.create_task(self._detail_worker())
                   for _ in range(self.cfg.detail_workers)]
        images = [asyncio.create_task(self._image_worker())
                  for _ in range(self.cfg.image_workers)]

        await disc
        await asyncio.gather(*details)
        self._details_done.set()
        await asyncio.gather(*images)

        if not self.stats.stop_reason:
            self.stats.stop_reason = "exhausted"
        self.cat.commit()
        self._progress()
        return self.stats
