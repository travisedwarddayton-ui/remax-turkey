"""Renewable-energy lexicon — the ONLY market/language-specific knowledge.

This module (plus the site driver) is the whole overfitting surface. The graph,
taxonomy, grounding gate and vision node are market-agnostic; porting to the
Florida realtor = drop in an English lexicon here, nothing in the graph changes.

Design notes
------------
* Turkish is diacritic-heavy and agents type inconsistently (güneş/gunes,
  ısıtma/isitma). We match on a fold-normalised form so `gunes enerjili su`
  hits the same as `güneş enerjili su`.
* Terms are grouped by the taxonomy class they *hint* at — but the screen is a
  GATE, not a judge. An ambiguous bare "güneş enerji sistemi" is flagged
  `ambiguous`; the grounded LLM/VL node makes the final class call. We never let
  a keyword decide PV-vs-thermal.
* Hard exclusions remove the confirmed false-friend (`solaryum` tanning room)
  and are matched as whole tokens so they can't nuke a real word.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Taxonomy classes (kept in sync with DESIGN_renewable_finder.md).
PV = "pv_generation"
THERMAL = "solar_thermal"
GEOTHERMAL = "geothermal"
GENERIC = "generic_eco"
AMBIGUOUS = "ambiguous"        # matched a solar term but PV-vs-thermal unclear


def fold(s: str) -> str:
    """Lowercase + strip Turkish diacritics for tolerant matching.

    NB: Turkish 'ı'/'İ' fold to ascii 'i', 'ş'→'s', 'ğ'→'g', 'ç'→'c', 'ö'→'o',
    'ü'→'u' — so both spellings collide. We keep it ascii-only for the lexicon.
    """
    s = s.replace("ı", "i").replace("İ", "i").replace("I", "i")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower()


# Ordered most-specific → least-specific. First-matching class wins per term,
# but the screen collects ALL matches so the LLM sees every cue.
# Each entry: (folded_substring, class, human_label)
_TERMS: list[tuple[str, str, str]] = [
    # --- unambiguous PV / generation ---
    ("fotovoltaik", PV, "fotovoltaik"),
    ("photovoltaic", PV, "photovoltaic"),
    ("gunes enerji panel", PV, "güneş enerji panelleri"),
    ("gunes enerjisi panel", PV, "güneş enerjisi panelleri"),
    ("gunes panel", PV, "güneş paneli"),
    ("solar panel", PV, "solar panel"),
    # NB: bare "GES" acronym deliberately excluded — as a folded substring it
    # matches English/French plurals (villaGES, imaGES, avantaGES). The full
    # phrase below is safe; residential listings never cite a utility GES anyway.
    ("gunes enerji santral", PV, "güneş enerji santrali"),
    ("elektrik uret", PV, "elektrik üretimi"),
    # --- unambiguous solar-thermal / water heating ---
    ("gunes enerjili su", THERMAL, "güneş enerjili su ısıtma"),
    ("gunesli su", THERMAL, "güneşli su ısıtma"),
    ("su isitma sistem", THERMAL, "güneş enerjili su ısıtma sistemi"),
    ("gunes kolektor", THERMAL, "güneş kolektörü"),
    ("sicak su gunes", THERMAL, "güneşten sıcak su"),
    # --- geothermal ---
    ("jeotermal", GEOTHERMAL, "jeotermal"),
    ("geotermal", GEOTHERMAL, "jeotermal"),
    # --- ambiguous solar (needs LLM/VL to resolve PV vs thermal) ---
    ("gunes enerji sistem", AMBIGUOUS, "güneş enerji sistemi"),
    ("gunes enerjisi sistem", AMBIGUOUS, "güneş enerjisi sistemi"),
    ("gunes enerji", AMBIGUOUS, "güneş enerjisi"),
    # --- generic sustainability language (weak, supporting only) ---
    ("yenilenebilir enerji", GENERIC, "yenilenebilir enerji"),
    ("surdurulebilir enerji", GENERIC, "sürdürülebilir enerji"),
    ("cevre dostu enerji", GENERIC, "çevre dostu enerji"),
]

# Whole-token exclusions: confirmed false friends. Matched on folded tokens.
_EXCLUDE_TOKENS = {"solaryum", "solarium"}

# Terms that are strong enough to stand alone as a candidate. GENERIC and
# AMBIGUOUS-with-no-support still count as candidates (the LLM decides), but we
# track strength so the emit layer can rank.
_STRONG = {PV, THERMAL, GEOTHERMAL}


@dataclass
class Match:
    term_label: str        # human, original-script label
    klass: str             # PV / THERMAL / GEOTHERMAL / GENERIC / AMBIGUOUS
    snippet: str           # the source line, original script, for citation


def excluded_tokens_present(text_folded: str) -> set[str]:
    toks = set(re.findall(r"[a-z0-9]+", text_folded))
    return toks & _EXCLUDE_TOKENS


def find_matches(text: str) -> list[Match]:
    """All lexicon hits in `text`, each with the original-script source line.

    Matches on the folded form but cites the ORIGINAL line (so the evidence a
    human/agent sees is the real Turkish sentence, not the ascii-folded one).
    """
    lines = text.splitlines() or [text]
    out: list[Match] = []
    seen: set[tuple[str, str]] = set()
    for line in lines:
        lf = fold(line)
        for folded_sub, klass, label in _TERMS:
            if folded_sub in lf:
                key = (label, line.strip()[:120])
                if key in seen:
                    continue
                seen.add(key)
                out.append(Match(term_label=label, klass=klass, snippet=line.strip()))
    return out


def dominant_class(matches: list[Match]) -> str:
    """Provisional class hint from matches (LLM makes the final call).

    Priority: a strong unambiguous class beats ambiguous beats generic. If both
    PV and THERMAL strong-match (mixed system), return AMBIGUOUS — let the LLM
    read the full context rather than guess.
    """
    strong = {m.klass for m in matches if m.klass in _STRONG}
    if len(strong) == 1:
        return next(iter(strong))
    if len(strong) > 1:
        return AMBIGUOUS
    if any(m.klass == AMBIGUOUS for m in matches):
        return AMBIGUOUS
    if any(m.klass == GENERIC for m in matches):
        return GENERIC
    return "none"


def is_strong(klass: str) -> bool:
    return klass in _STRONG


# --- residential gate: the goal is HOMES that use renewables ---------------
# Dwelling categories only. Land (Tarla/Arsa/Bağ&Bahçe/Tarım Arazisi/Zeytinlik)
# and commercial/industrial (Fabrika/İmalathane/Depo/Dükkan/Otel/Büro/Atölye/
# Enerji Santralleri) are excluded — a solar farm or factory is not a home.
_RESIDENTIAL = {
    "villa", "daire", "müstakil ev", "mustakil ev", "yazlık", "yazlik",
    "çiftlik evi", "ciftlik evi", "köşk", "kosk", "residence", "rezidans",
    "devre mülk", "devre mulk", "ticari + konut", "kooperatif", "yalı", "yali",
    "prefabrik ev", "bina", "komple bina", "apart", "loft",
}


def is_residential(category: str | None) -> bool:
    """True only for dwelling categories; unknown/None -> False (strict)."""
    if not category:
        return False
    return category.strip().lower() in _RESIDENTIAL


# --- installed-and-operational vs merely suitable / planned / plant ---------
# The goal is a system the property CURRENTLY USES. These patterns are a
# deterministic backstop under the VLM's judgement (folded, diacritic-free).
_NOT_INSTALLED = re.compile(
    r"uygun|elveris|kurulabil|kurulum(?:u| )?icin|montaj|potansiyel|planlan"
    r"|yakinlig|yakininda|santral|yatirim|imar|sulama|arsa|proje"
    # infra-ready / not-yet-installed language the 2nd model surfaced:
    r"|altyapi|hazir altyapi|tesisat cekil|kaide|hazirlik|verimlilig", re.I)
_INSTALLED = re.compile(
    r"\bkurulu\b|kuruldu|kurulmus|kurulan\b|tamamlan|monte edil|mevcut|bulunmakta"
    r"|aktif|calisan|sayesinde|ile saglan|kw kurulu|panelleri ile"
    r"|enerjili su isitma|isi sistemi|tamami karsilan|elektrik gideri", re.I)


def looks_installed(text: str) -> bool:
    """Heuristic: text explicitly asserts an installed/operating system."""
    t = fold(text)
    return bool(_INSTALLED.search(t)) and not (
        _NOT_INSTALLED.search(t) and not _INSTALLED.search(t))


def is_aspirational(text: str) -> bool:
    """Text is CLEARLY suitability/plant/planned language, not installed use.

    Backstop only — fires when 'uygun/kurulabilir/santral/planlanıyor/yakın/
    sulama/yatırım' is present AND no installed cue is. Turkish states presence
    with possessive adjectives (jeotermal ısıtmalı, güneş enerjili) that a
    keyword list can't enumerate, so we REJECT on aspirational language rather
    than REQUIRE installed keywords — and let the VLM's installed judgement lead.
    """
    t = fold(text)
    return bool(_NOT_INSTALLED.search(t)) and not bool(_INSTALLED.search(t))
