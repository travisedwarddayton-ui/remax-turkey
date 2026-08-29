"""Extract the clean, LLM-ready content of a listing from its raw artifacts.

The listing detail page is Next.js SSR: the human content lives inside the
`self.__next_f.push([n,"<json-string>"])` chunks. Concatenating the decoded
chunks reconstitutes the RSC payload as UTF-8 text. The agent-written
description (the primary renewable signal) is the longest HTML-bulleted string
in that payload.

We deliberately do NOT walk the full RSC component tree (fragile, version-
coupled). We need only three things for classification:
  * description_text  — the agent's free-text (renewable claims live here)
  * energy_class      — A..G energy certificate, stated inline when present
  * image_paths       — on-disk blob paths of the listing's photos (for vision)

Everything semantic is left to the grounded LLM/VL node; extraction just yields
clean Turkish text + real image files. Parser specifics (the __next_f shape) are
remax-driver knowledge; a different site swaps this module, not the graph.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# self.__next_f.push([1,"...."])  — capture the quoted JSON string (2nd element).
_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[\d+,\s*("(?:[^"\\]|\\.)*")\]\)')
# RSC text chunk header:  <id>:T<hexlen>,<exactly hexlen chars of text>.
# The listing description is delivered this way regardless of its inner markup
# (<br>-bulleted OR <div><span> styled) — parsing by declared length handles
# both encodings uniformly with exact boundaries.
_TCHUNK_RE = re.compile(r"[0-9a-fA-F]+:T([0-9a-fA-F]+),")
# Fallback: long inline JSON strings carrying listing-body markup.
_DESC_CAND_RE = re.compile(r'"((?:[^"\\]|\\.){200,}?)"')
# Markup that marks a text block as a human listing body (not a JSON dict).
_HTML_HINT_RE = re.compile(r"<(?:br|div|span|p|strong|b|ul|li)\b", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t ]+")
_NL_RE = re.compile(r"\n{3,}")
# Geo: the listing's own coordinates + province live near the cityName block.
_LATLNG_RE = re.compile(r'"latitude":\s*(-?\d+\.\d+)\s*,\s*"longitude":\s*(-?\d+\.\d+)')
_CITY_RE = re.compile(r'"cityName":\s*"([^"]+)"')
# The listing's OWN property category sits in the coord/date block, e.g.
# ...,"longitude":29.79,"date":"09-06-2026","category":"Villa",...  (NOT the
# "category":"Yapı Tipi" filter-widget label elsewhere on the page).
_CATEGORY_RE = re.compile(r'"longitude":-?\d+\.\d+,"date":"[^"]*","category":"([^"]+)"')
# Turkey bounds — reject stray/out-of-country coordinates.
_TR_BOUNDS = (34.5, 42.5, 25.5, 45.0)  # lat_min, lat_max, lng_min, lng_max (incl. KKTC ~35.1)

# "B sınıfı enerji kimlik belgesi" / "enerji sınıfı: B" etc.
_ENERGY_RE = re.compile(
    r"([A-G])\s*(?:\+|\-)?\s*sınıf[ıi]?\s*enerji\s*kimlik"
    r"|enerji\s*(?:kimlik\s*)?s[ıi]n[ıi]f[ıi]?\s*[:\-]?\s*([A-G])",
    re.IGNORECASE,
)


@dataclass
class ListingContent:
    code: str
    url: str
    description_text: str
    description_html: str
    energy_class: str | None
    lat: float | None = None
    lng: float | None = None
    province_raw: str | None = None
    category: str | None = None
    image_paths: list[str] = field(default_factory=list)
    # diagnostics
    payload_len: int = 0
    n_desc_candidates: int = 0

    @property
    def has_description(self) -> bool:
        return len(self.description_text) >= 40


def decode_payload(html: str) -> str:
    """Reconstitute the RSC payload as UTF-8 text from the __next_f chunks.

    Each chunk is a JSON-encoded string; json.loads restores \\uXXXX and UTF-8
    correctly (unicode_escape would corrupt multi-byte Turkish characters).
    """
    parts = []
    for m in _PUSH_RE.finditer(html):
        try:
            parts.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            continue
    return "".join(parts)


_BLOCK_CLOSE_RE = re.compile(r"</(?:div|p|li|ul|tr|h[1-6])>", re.IGNORECASE)


def _html_to_text(fragment: str) -> str:
    txt = fragment.replace("<br>", "\n").replace("<br/>", "\n").replace("<br />", "\n")
    # Styled listings use <div>/<span> blocks with no <br>; break on block ends
    # so bullets don't run together (better segmentation for the LLM node).
    txt = _BLOCK_CLOSE_RE.sub("\n", txt)
    txt = _TAG_RE.sub("", txt)
    txt = txt.strip().strip('"').strip()
    txt = (txt.replace("&nbsp;", " ").replace("&amp;", "&")
              .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'"))
    txt = _WS_RE.sub(" ", txt)
    txt = "\n".join(line.strip() for line in txt.splitlines())
    txt = _NL_RE.sub("\n\n", txt)
    return txt.strip()


def _pick_description(payload: str) -> tuple[str, int]:
    """Best listing-body text block in the payload.

    Primary: RSC text chunks (`<id>:T<hexlen>,<text>`) — slice by declared
    length and keep those carrying HTML body markup. Fallback: long inline JSON
    strings with markup (older/edge encodings). Returns the longest HTML-bearing
    candidate and the number of candidates considered.
    """
    cands: list[str] = []
    for m in _TCHUNK_RE.finditer(payload):
        start = m.end()
        length = int(m.group(1), 16)
        text = payload[start:start + length]
        if _HTML_HINT_RE.search(text):
            cands.append(text)
    if not cands:
        for m in _DESC_CAND_RE.finditer(payload):
            raw = m.group(1)
            if not (_HTML_HINT_RE.search(raw) or "•" in raw):
                continue
            cands.append(raw.replace('\\"', '"').replace("\\n", "\n").replace("\\/", "/"))
    if not cands:
        return "", 0
    best = max(cands, key=lambda c: len(_html_to_text(c)))
    return best, len(cands)


def parse_geo(payload: str) -> tuple[float | None, float | None, str | None]:
    """Listing's own (lat, lng, province).

    A detail page can carry several coordinate pairs (the listing + a 'nearby'
    map). The listing's own pair sits next to its `cityName`; pick the in-Turkey
    pair closest to the cityName match, else the first in-bounds pair.
    """
    cm = _CITY_RE.search(payload)
    province = cm.group(1) if cm else None
    lo, la_max, lg_min, lg_max = (_TR_BOUNDS[0], _TR_BOUNDS[1], _TR_BOUNDS[2], _TR_BOUNDS[3])
    pairs = []
    for m in _LATLNG_RE.finditer(payload):
        lat, lng = float(m.group(1)), float(m.group(2))
        if lo <= lat <= la_max and lg_min <= lng <= lg_max:
            pairs.append((m.start(), lat, lng))
    if not pairs:
        return None, None, province
    if cm:
        pos = cm.start()
        _, lat, lng = min(pairs, key=lambda p: abs(p[0] - pos))
    else:
        _, lat, lng = pairs[0]
    return lat, lng, province


def extract_content(code: str, url: str, html: str, image_paths: list[str]) -> ListingContent:
    payload = decode_payload(html)
    desc_html, n = _pick_description(payload)
    desc_text = _html_to_text(desc_html)
    em = _ENERGY_RE.search(desc_text)
    energy = None
    if em:
        energy = (em.group(1) or em.group(2) or "").upper() or None
    lat, lng, province = parse_geo(payload)
    cm = _CATEGORY_RE.search(payload)
    category = cm.group(1) if cm else None
    return ListingContent(
        code=code,
        url=url,
        description_text=desc_text,
        description_html=desc_html,
        energy_class=energy,
        lat=lat,
        lng=lng,
        province_raw=province,
        category=category,
        image_paths=image_paths,
        payload_len=len(payload),
        n_desc_candidates=n,
    )
