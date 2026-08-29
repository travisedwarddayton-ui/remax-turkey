"""RE/MAX Türkiye source driver.

Discovery
  GET {BASE}/tr/emlak?...&page=N  -> SSR HTML carrying ~36 listing codes
  (P########). Paginate until consecutive pages yield no new codes.

Listing capture
  GET {BASE}/tr/portfoy/{code}    -> SSR HTML (Next.js __next_f payload)
  carrying the description text + all image URLs. Stored verbatim as the
  text artifact; image URLs are extracted for the image fetchers.

Images live on  https://i.remax.com.tr/photos/{a}/{folderId}/{SIZE}/{hash}.webp

NB (PoC simplification): a detail page also references thumbnails of "similar"
listings. We capture every distinct i.remax photo URL on the page; global
content-hash dedup means each unique image is stored exactly once regardless,
and the silver layer will resolve precise listing<->image ownership from the
structured __next_f payload.
"""
from __future__ import annotations

import re

from ..config import BASE, IMG_HOST

CODE_RE = re.compile(r"P\d{8}")
_IMG_RE = re.compile(
    r"https://" + re.escape(IMG_HOST) + r"/photos/[^\s\"'\\)<>]+?\.(?:webp|jpe?g|png)",
    re.IGNORECASE,
)


def search_url(search_path: str, page: int) -> str:
    sep = "&" if "?" in search_path else "?"
    return f"{BASE}{search_path}{sep}page={page}"


def listing_url(code: str) -> str:
    return f"{BASE}/tr/portfoy/{code}"


def extract_codes(html: str) -> list[str]:
    """Distinct listing codes in first-seen order."""
    seen, out = set(), []
    for m in CODE_RE.findall(html):
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out


def extract_image_urls(html: str, size: str = "M") -> list[str]:
    """Distinct i.remax photo URLs, normalised to the requested size folder."""
    seen, out = set(), []
    for u in _IMG_RE.findall(html):
        # normalise /<SIZE>/ segment (S|M|L|orig) to the configured size
        u = re.sub(r"/photos/(\d+)/(\d+)/[^/]+/", rf"/photos/\1/\2/{size}/", u)
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out
