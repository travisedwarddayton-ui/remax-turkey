"""Faithfulness invariant — downgrade-never-commit.

Mirrors the homework grounding pattern: a verdict may only be COMMITTED (i.e.
shown to the realtor as "this home uses renewable energy") if it is grounded —
its cited text quotes genuinely occur in the description, or it points to
equipment actually described as visible in an image. Fabricated quotes are
dropped; a verdict that loses all its evidence is downgraded, never committed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .lexicon import is_aspirational, is_residential
from .vlm import VlmVerdict

# Only these are marketable as "this HOME uses renewable energy".
COMMITTABLE = {"pv_generation", "solar_thermal", "geothermal"}
MIN_CONFIDENCE = 0.5
# Image "visible" values that are actually negative / not-a-panel.
_NON_VISIBLE = {"", "no", "none", "n/a", "na", "not visible", "yok"}
_NEG_VISIBLE = re.compile(r"\b(no|not|hay[ıi]r|yok|belirsiz|unclear|cannot|can't|"
                          r"air.?condition|klima|tank|skylight|dish|çanak)\b", re.I)
_WS = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS.sub(" ", s or "").strip().lower()


def _real_image(ie: dict) -> bool:
    v = _norm(str(ie.get("visible", "")))
    return v not in _NON_VISIBLE and not _NEG_VISIBLE.search(v)


@dataclass
class GateResult:
    committed: bool
    final_class: str
    confidence: float
    grounded_text: list[str]      # quotes verified present in the description
    grounded_images: list[dict]   # image evidence with real visible content
    reason: str


def verify(verdict: VlmVerdict, description: str, *, category: str | None = None) -> GateResult:
    if verdict.error:
        return GateResult(False, "none", 0.0, [], [], f"vlm_error: {verdict.error}")

    dn = _norm(description)
    # 1. keep only quotes that actually occur in the description (anti-fabrication)
    grounded_text = [q for q in verdict.text_evidence if _norm(q) and _norm(q) in dn]
    # 2. keep only image evidence that names a real panel (not AC/tank/negatives)
    grounded_images = [ie for ie in verdict.image_evidence if _real_image(ie)]

    def fail(reason, klass=None):
        return GateResult(False, klass or verdict.klass, verdict.confidence,
                          grounded_text, grounded_images, reason)

    if verdict.klass == "none" or not verdict.renewable:
        return fail("classified none", "none")
    if verdict.klass not in COMMITTABLE:            # renewable_ready / generic_eco
        return fail("not installed / not a home using renewables")
    # GOAL = HOMES: reject land, commercial, industrial, power-plant parcels.
    if not is_residential(category):
        return fail(f"non-residential category: {category}")
    # USE, not vision-guess: require grounded TEXT (image alone is unreliable —
    # this is where AC units get misread as panels).
    if not grounded_text:
        return fail("no grounded text — image-only, not committed")
    # Trust the VLM's installed judgement; reject only CLEARLY aspirational text
    # (Turkish states presence with possessive adjectives a keyword list can't
    # enumerate, so requiring installed-keywords produced false negatives).
    if is_aspirational(" ".join(grounded_text)):
        return fail("text is suitability/potential (aspirational)")
    if not verdict.installed:
        return fail("vlm: system not installed")
    if verdict.confidence < MIN_CONFIDENCE:
        return fail(f"confidence {verdict.confidence} < {MIN_CONFIDENCE}")
    return GateResult(True, verdict.klass, verdict.confidence, grounded_text,
                      grounded_images, "committed")
