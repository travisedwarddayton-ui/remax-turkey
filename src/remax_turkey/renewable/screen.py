"""Deterministic pre-LLM screen — the cheap gate over 36k listings.

Runs the lexicon over the DESCRIPTION TEXT ONLY (never the whole HTML — that is
exactly what produced the 3875 phantom `Solaryum` hits). Emits, per listing:
  * is_candidate      — any renewable cue at all
  * provisional_class — hint only; the grounded LLM/VL node decides
  * matches           — every cue with its original-script source line (citations)
  * energy_class      — corroborating signal (A..G cert), never sole basis

Non-candidates are still returned (is_candidate=False) so the pipeline can keep
honest denominators ("N of 36,153 screened, M candidates").
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import lexicon
from .extract import ListingContent


@dataclass
class ScreenResult:
    code: str
    is_candidate: bool
    provisional_class: str            # PV/THERMAL/GEOTHERMAL/GENERIC/AMBIGUOUS/none
    matches: list[lexicon.Match] = field(default_factory=list)
    energy_class: str | None = None
    excluded_tokens: list[str] = field(default_factory=list)
    has_description: bool = True

    @property
    def strong(self) -> bool:
        return lexicon.is_strong(self.provisional_class)

    def citation_snippets(self) -> list[str]:
        # de-duped, order-preserving source lines for the evidence trail
        seen, out = set(), []
        for m in self.matches:
            if m.snippet not in seen:
                seen.add(m.snippet)
                out.append(m.snippet)
        return out


def screen_content(content: ListingContent) -> ScreenResult:
    text = content.description_text
    if not content.has_description:
        return ScreenResult(
            code=content.code, is_candidate=False, provisional_class="none",
            energy_class=content.energy_class, has_description=False,
        )
    matches = lexicon.find_matches(text)
    prov = lexicon.dominant_class(matches)
    excluded = sorted(lexicon.excluded_tokens_present(lexicon.fold(text)))
    return ScreenResult(
        code=content.code,
        is_candidate=prov != "none",
        provisional_class=prov,
        matches=matches,
        energy_class=content.energy_class,
        excluded_tokens=excluded,
        has_description=True,
    )
