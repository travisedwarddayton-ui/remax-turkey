"""Seismic-risk factor — the concern Murat raised for foreign buyers.

Two dimensions, combined into a per-listing risk tier for agent targeting:
  1. LOCATION HAZARD  — peak ground acceleration (PGA) sampled at the listing's
     coordinate from the GEM Global Seismic Hazard Map (2018, 475-yr return;
     AFAD's official 2018 map uses the same PGA methodology). Test/demo use only
     (GEM data is CC BY-SA-NC).
  2. BUILDING RESILIENCE — construction year (`Bina Yapım Yılı`) + condition
     (`Yapının Durumu`) from the listing. Vintage is the proven survivability
     proxy: ~97% of buildings that collapsed in the 2023 Kahramanmaraş quake
     predated the 1997/2000 code; post-2018 (TBDY-2018) construction performed
     dramatically better.

The location-hazard sampler lives in `hazard.py`; this module owns extraction of
the building signals and the combined tiering.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

# Turkish seismic-code regulatory thresholds:
#   1998/2000 code (post-1999 İzmit), 2018 TBDY (current, strictest).
CODE_MODERN = 2019      # >= built to the current TBDY-2018 code
CODE_OLD = 2000         # < pre-1999-reform construction (highest concern)


@dataclass
class BuildInfo:
    build_year: int | None = None
    condition: str | None = None       # Sıfır (new) / 2.EL (used) / İnşaa Halinde
    resilience: str = "unknown"        # low | medium | high | unknown


def parse_build_info(payload: str) -> BuildInfo:
    """Read Bina Yapım Yılı + Yapının Durumu from the listing's headerAttributes."""
    i = payload.find('"headerAttributes":{')
    if i < 0:
        return BuildInfo()
    j = payload.find("}", i)            # flat string dict → first brace closes it
    try:
        d = json.loads(payload[i + len('"headerAttributes":'):j + 1])
    except json.JSONDecodeError:
        return BuildInfo()
    year = None
    raw = d.get("Bina Yapım Yılı") or d.get("Bina Yaşı")
    if raw:
        m = [int(x) for x in _digits(raw) if 1900 <= int(x) <= 2100]
        year = m[0] if m else None
    cond = d.get("Yapının Durumu")
    return BuildInfo(build_year=year, condition=cond,
                     resilience=_resilience(year, cond))


def _digits(s: str):
    import re
    return re.findall(r"\d{4}", str(s))


def _resilience(year: int | None, condition: str | None) -> str:
    if condition and "İnşaa" in condition:      # under construction => current code
        return "low"
    if year is None:
        # brand-new with no year still implies modern code
        return "low" if (condition and "Sıfır" in condition) else "unknown"
    if year >= CODE_MODERN:
        return "low"
    if year >= CODE_OLD:
        return "medium"
    return "high"


# --- combined risk tier (location hazard × building resilience) ----------
# hazard band from PGA (g): see hazard.pga_band(). Tier is what an agent sorts on.
_TIER = {
    # (hazard_band, resilience) -> tier
    ("very_high", "high"): "critical", ("very_high", "medium"): "high",
    ("very_high", "low"): "moderate", ("very_high", "unknown"): "high",
    ("high", "high"): "high", ("high", "medium"): "high",
    ("high", "low"): "moderate", ("high", "unknown"): "high",
    ("moderate", "high"): "high", ("moderate", "medium"): "moderate",
    ("moderate", "low"): "low", ("moderate", "unknown"): "moderate",
    ("low", "high"): "moderate", ("low", "medium"): "low",
    ("low", "low"): "low", ("low", "unknown"): "low",
}


def risk_tier(hazard_band: str | None, resilience: str) -> str:
    if not hazard_band:
        return "unknown"
    return _TIER.get((hazard_band, resilience), "unknown")
