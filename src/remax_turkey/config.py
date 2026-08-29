"""Crawler configuration for the RE/MAX Türkiye raw-zone PoC.

The raw zone is a content-addressed (sha256) bronze layer: every fetched
artifact (listing HTML + listing images) is stored verbatim, deduplicated by
content hash, and indexed in a SQLite catalog. The defining control for this
PoC is a hard global byte cap (100 GB) across *both* text and images.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Project root: .../remax-turkey
ROOT = Path(__file__).resolve().parents[2]

# 100 GB hard cap (binary GiB). Counts physically-stored unique bytes only;
# dedup hits do not consume budget.
GIB = 1024 ** 3
DEFAULT_CAP_BYTES = 100 * GIB

# Honest, self-identifying UA. remax.com.tr robots: `Allow: /`, search=yes.
# We do NOT impersonate a browser or a named AI crawler.
DEFAULT_UA = (
    "RemaxTurkeyResearchBot/0.1 "
    "(+RE/MAX Turkiye raw-zone PoC; contact travisedwarddayton@gmail.com)"
)

BASE = "https://www.remax.com.tr"
IMG_HOST = "i.remax.com.tr"


@dataclass
class CrawlerConfig:
    # --- storage ---
    raw_dir: Path = ROOT / "data" / "raw" / "sha256"
    catalog_db: Path = ROOT / "data" / "catalog.sqlite"
    runs_dir: Path = ROOT / "data" / "crawler-runs"

    # --- the PoC control ---
    cap_bytes: int = DEFAULT_CAP_BYTES

    # --- discovery ---
    # search facet swept for listing codes; page=N paginates.
    search_path: str = "/tr/emlak?countryId=1&sort=13%2Cdesc"
    max_search_pages: int = 0          # 0 = until dry
    discovery_dry_rounds: int = 3      # consecutive *successful* empty pages => stop

    # --- politeness / concurrency ---
    user_agent: str = DEFAULT_UA
    detail_workers: int = 6
    image_workers: int = 16
    # per-host politeness floor (seconds between request starts to that host)
    site_delay_s: float = 0.3          # www.remax.com.tr — be gentle
    cdn_delay_s: float = 0.04          # i.remax.com.tr static images — ~25/s
    request_timeout_s: float = 45.0
    max_retries: int = 3

    # --- budgets / safety ---
    run_budget_minutes: int = 0        # 0 = no wall-clock limit
    max_listings: int = 0              # 0 = unlimited (cap is the real limit)

    # --- image capture ---
    capture_images: bool = True
    image_size: str = "M"              # web-res; S/M/L/orig exist on the CDN

    # --- compliance ---
    compliance_mode: str = "respect"   # respect | proceed (proceed = override, you own it)

    sources: list[str] = field(default_factory=lambda: ["remax"])
