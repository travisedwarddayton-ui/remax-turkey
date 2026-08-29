"""Launch the RE/MAX Türkiye raw-zone crawl.

    python -m remax_turkey.scripts.run_crawl                 # full PoC, 100GB cap
    python -m remax_turkey.scripts.run_crawl --cap-gb 1 --max-listings 30  # smoke
    python -m remax_turkey.scripts.run_crawl --no-images --max-pages 5

Resumable: re-running continues toward the same global byte cap, skipping
listings/images already in the catalog.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone

from ..catalog import Catalog
from ..config import BASE, GIB, IMG_HOST, CrawlerConfig
from ..crawler import Crawler
from ..fetcher import Fetcher
from ..raw_zone import RawZone


def _args():
    p = argparse.ArgumentParser(description="RE/MAX Türkiye raw-zone crawler")
    p.add_argument("--cap-gb", type=float, default=100.0, help="hard byte cap (GiB)")
    p.add_argument("--max-listings", type=int, default=0)
    p.add_argument("--max-pages", type=int, default=0, help="search pages (0=until dry)")
    p.add_argument("--budget-min", type=int, default=0)
    p.add_argument("--detail-workers", type=int, default=6)
    p.add_argument("--image-workers", type=int, default=16)
    p.add_argument("--site-delay", type=float, default=0.3, help="floor for main site (s)")
    p.add_argument("--cdn-delay", type=float, default=0.04, help="floor for image CDN (s)")
    p.add_argument("--no-images", action="store_true")
    return p.parse_args()


async def main_async() -> int:
    a = _args()
    cfg = CrawlerConfig(
        cap_bytes=int(a.cap_gb * GIB),
        max_listings=a.max_listings,
        max_search_pages=a.max_pages,
        run_budget_minutes=a.budget_min,
        detail_workers=a.detail_workers,
        image_workers=a.image_workers,
        site_delay_s=a.site_delay,
        cdn_delay_s=a.cdn_delay,
        capture_images=not a.no_images,
    )
    cfg.raw_dir.mkdir(parents=True, exist_ok=True)
    cfg.runs_dir.mkdir(parents=True, exist_ok=True)

    cat = Catalog(cfg.catalog_db)
    bytes_used = cat.bytes_used()
    zone = RawZone(cfg.raw_dir, cfg.cap_bytes, bytes_used=bytes_used)
    fx = Fetcher(user_agent=cfg.user_agent, timeout_s=cfg.request_timeout_s,
                 max_retries=cfg.max_retries,
                 pace_policy={IMG_HOST: cfg.cdn_delay_s, "www.remax.com.tr": cfg.site_delay_s},
                 default_delay=cfg.site_delay_s)

    run_id = "run-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cat.start_run(run_id, cfg.compliance_mode, cfg.cap_bytes)
    print(f"=== {run_id} ===")
    print(f"  cap={cfg.cap_bytes/GIB:.1f}GiB  resume_bytes={bytes_used/GIB:.2f}GiB  "
          f"images={'on' if cfg.capture_images else 'off'}  "
          f"workers={cfg.detail_workers}d/{cfg.image_workers}i  "
          f"delay=site{cfg.site_delay_s}s/cdn{cfg.cdn_delay_s}s")

    crawler = Crawler(cfg, cat, zone, fx)
    try:
        stats = await crawler.run()
    finally:
        await fx.aclose()

    cat.finish_run(run_id, bytes_used=zone.bytes_used,
                   listings_seen=stats.listings_fetched,
                   html_stored=stats.html_stored, images_stored=stats.images_stored,
                   status="ok", notes=f"stop={stats.stop_reason}")
    s = cat.summary()
    cat.close()

    print("\n=== done ===")
    print(f"  stop reason     : {stats.stop_reason}")
    print(f"  pages swept     : {stats.pages_swept}")
    print(f"  listings stored : {s['listings']}  (this run fetched {stats.listings_fetched})")
    print(f"  html artifacts  : {s['html_artifacts']}  ({s['html_bytes']/GIB:.3f} GiB)")
    print(f"  image artifacts : {s['image_artifacts']}  ({s['image_bytes']/GIB:.3f} GiB)")
    print(f"  image links     : {s['image_links']}  (deduped this run: {stats.images_deduped})")
    print(f"  raw zone total  : {s['bytes_used']/GIB:.3f} / {cfg.cap_bytes/GIB:.0f} GiB")
    print(f"  fetch failures  : {stats.fetch_failures}")
    return 0


def main() -> int:
    return asyncio.run(main_async())


if __name__ == "__main__":
    raise SystemExit(main())
