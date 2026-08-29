"""Grounded multimodal classifier — one Qwen2.5-VL call per candidate.

The single VL model reads the Turkish/bilingual description AND the rooftop
photos together, so the PV-vs-solar-thermal call is made with text and pixels in
the same context. Output is strict JSON with explicit evidence; the faithfulness
gate downstream refuses to commit any class that lacks cited text or image
evidence (downgrade-never-commit).
"""
from __future__ import annotations

import base64
import json
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path

import os

import httpx

VLM_URL = os.environ.get("VLM_URL", "http://localhost:8001/v1/chat/completions")
VLM_MODEL = os.environ.get("VLM_MODEL", "qwen2.5-vl-7b")

CLASSES = ["pv_generation", "solar_thermal", "geothermal",
           "renewable_ready", "generic_eco", "none"]

_SYSTEM = (
    "You are a real-estate analyst. The goal is to find HOMES THAT CURRENTLY USE "
    "renewable energy — a system that is already INSTALLED and OPERATING and serves "
    "THIS dwelling. You ground every claim strictly in the provided description text "
    "and images and never invent a feature. Turkish, English and French may appear."
)

_TAXONOMY = """Classify into exactly one class. COMMIT a renewable class ONLY if the property
ITSELF has an installed, working system serving the home NOW.

- pv_generation: photovoltaic panels INSTALLED and generating electricity for this home.
  Cues of USE: "kurulu güneş paneli", "X kW kurulu", "güneş enerji sistemi mevcut", "elektrik
  ihtiyacı güneşten karşılanıyor", "kurulumu tamamlanmış". Images: flat dark glass panels in a
  tilted array on the roof.
- solar_thermal: an INSTALLED solar water-heating system (does not make electricity). Cues:
  "güneş enerjili su ısıtma sistemi mevcut", "güneş kolektörü". Images: sloped collector + a
  horizontal cylindrical WATER TANK.
- geothermal: the home is HEATED BY geothermal energy — including "jeotermal ısıtma",
  "jeotermal yerden ısıtma", "jeotermal ısıtmalı", or connection to a municipal geothermal
  district-heating network (common in İzmir/Balçova). THIS COUNTS as a home using renewable energy:
  class=geothermal, installed=true, renewable=true. A home does NOT need to own the plant — using
  geothermal heat is enough. Geothermal heating is renewable; never reject it for "not generating
  electricity" or "not the home's own plant".
- renewable_ready: the property is only SUITABLE FOR / READY FOR / CAN INSTALL renewables, or a
  system is PLANNED — NOT yet installed. Turkish cues: "uygun", "elverişli", "kurulabilir",
  "kurulum için", "montaja uygun", "altyapısı hazır", "planlanmaktadır". This is NOT a home that
  uses renewables.
- generic_eco / none: eco language with no concrete installed system / no real evidence.

The test is whether the HOME USES renewable energy now — it need NOT own the generation plant
(a home on a geothermal or solar district network still USES renewable energy → commit).

CRITICAL — do NOT count these as a home using renewables (use renewable_ready or none):
  * "güneş enerjisi santrali (GES)" / "santral" as the property's PURPOSE = a solar POWER-PLANT
    land parcel, not a home. -> none (or renewable_ready if it is a home merely near/planned).
  * "yakınında/çevrede GES ... planlanmaktadır" = plant planned NEARBY, not on this property -> none.
  * "güneş paneliyle sulama" / agricultural irrigation on land -> none.
  * "yatırım için", "imar", bare land -> none.

VISION — do NOT mislabel rooftop equipment. Solar PV panels are large FLAT DARK-GLASS rectangles in
a tilted array. These are NOT panels: air-conditioner outdoor units / split-system condensers
(boxy white/grey cases with a fan grille or louvers), water tanks (cylindrical), skylights (clear
glass), satellite dishes, solar-thermal collectors (only for solar_thermal). If you are not sure a
roof object is a PV panel, do NOT claim it is.

Disambiguation: if text only says "güneş enerjisi/sistemi" and the system IS installed, use images —
cylindrical tank => solar_thermal, flat glass array => pv_generation; if unresolved, lower confidence."""

_INSTRUCTIONS = """Return ONLY a JSON object:
{
  "renewable": true|false,          // true ONLY if an installed system serves this home NOW
  "installed": true|false,          // is the system actually installed & operating (not just possible)?
  "class": one of ["pv_generation","solar_thermal","geothermal","renewable_ready","generic_eco","none"],
  "confidence": 0.0-1.0,
  "text_evidence": [exact quotes copied from the description showing the system is INSTALLED/IN USE],
  "image_evidence": [{"image_index": int, "visible": "the renewable equipment actually visible"}],
  "pv_vs_thermal_note": "one sentence: why PV vs thermal (or n/a)",
  "reasoning": "one or two sentences"
}
Rules:
- text_evidence must be verbatim substrings of the description AND must show USE/installation, not
  suitability. If the only evidence is "suitable/ready/planned/nearby/plant/irrigation", set
  class="renewable_ready" (or "none") and renewable=false.
- image_evidence only where you ACTUALLY see PV panels (flat dark-glass tilted array) — never for AC
  units, tanks, skylights or dishes. If unsure, leave it empty.
- For class "renewable_ready"/"generic_eco"/"none": renewable=false."""


@dataclass
class VlmVerdict:
    renewable: bool = False
    installed: bool = False
    klass: str = "none"
    confidence: float = 0.0
    text_evidence: list[str] = field(default_factory=list)
    image_evidence: list[dict] = field(default_factory=list)
    pv_vs_thermal_note: str = ""
    reasoning: str = ""
    error: str | None = None
    raw: str = ""


def _data_uri(path: str) -> str | None:
    p = Path(path)
    if not p.exists():
        return None
    mime = mimetypes.guess_type(p.name)[0] or "image/webp"
    b = base64.b64encode(p.read_bytes()).decode()
    return f"data:{mime};base64,{b}"


def classify(description: str, energy_class: str | None, image_paths: list[str],
             *, flagged_snippets: list[str] | None = None,
             retry_note: str | None = None,
             timeout: float = 120.0) -> VlmVerdict:
    content: list[dict] = []
    imgs_used = 0
    for i, ip in enumerate(image_paths):
        uri = _data_uri(ip)
        if uri:
            content.append({"type": "image_url", "image_url": {"url": uri}})
            imgs_used += 1
    energy_line = f"\nEnergy certificate class stated: {energy_class}" if energy_class else ""
    # The deterministic screen already located candidate lines. Hand them to the
    # VLM to ADJUDICATE (confirm or reject) rather than rediscover — this fixes
    # text-cue recall (e.g. "Jeotermal ısıtmalı") while still allowing rejection
    # of false alarms (place names, neighbouring/community facilities, fluff).
    flag_block = ""
    if flagged_snippets:
        lines = "\n".join(f"  - {s[:200]}" for s in flagged_snippets[:6])
        flag_block = (
            "\n\nA keyword pre-filter flagged these description lines as POSSIBLY "
            "renewable-energy related. Independently verify EACH against the text and "
            "images. Confirm a class only if the PROPERTY ITSELF genuinely uses renewable "
            "energy; if a flag is a false alarm (a place/street name, a neighbouring or "
            "community facility, or generic marketing), return class \"none\". "
            "Note: geothermal heating (\"jeotermal\") and solar water heating both count "
            "as renewable, not only electricity-generating panels.\n" + lines
        )
    retry_block = ""
    if retry_note:
        retry_block = (
            "\n\nIMPORTANT (retry): " + retry_note +
            " Copy text_evidence as EXACT verbatim substrings of the description below."
        )
    prompt = (
        f"{_TAXONOMY}\n\n{_INSTRUCTIONS}{flag_block}{retry_block}\n\n"
        f"There are {imgs_used} listing images above (image_index 0..{max(imgs_used-1,0)}).\n"
        f"--- LISTING DESCRIPTION ---\n{description[:4000]}{energy_line}"
    )
    content.append({"type": "text", "text": prompt})
    payload = {
        "model": VLM_MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": content},
        ],
        "temperature": 0.0,
        "max_tokens": 700,
        "response_format": {"type": "json_object"},
    }
    try:
        r = httpx.post(VLM_URL, json=payload, timeout=timeout)
        r.raise_for_status()
        raw = r.json()["choices"][0]["message"]["content"]
    except Exception as e:  # noqa: BLE001 — surface as verdict error, fail closed
        return VlmVerdict(error=f"{type(e).__name__}: {e}")
    return _parse(raw)


def _parse(raw: str) -> VlmVerdict:
    try:
        s = raw.strip()
        if s.startswith("```"):
            s = s.split("```", 2)[1].lstrip("json").strip()
        d = json.loads(s)
    except Exception as e:  # noqa: BLE001
        return VlmVerdict(error=f"parse: {e}", raw=raw)
    klass = d.get("class", "none")
    if klass not in CLASSES:
        klass = "none"
    return VlmVerdict(
        renewable=bool(d.get("renewable", False)),
        installed=bool(d.get("installed", False)),
        klass=klass,
        confidence=float(d.get("confidence", 0.0) or 0.0),
        text_evidence=list(d.get("text_evidence", []) or []),
        image_evidence=list(d.get("image_evidence", []) or []),
        pv_vs_thermal_note=str(d.get("pv_vs_thermal_note", "") or ""),
        reasoning=str(d.get("reasoning", "") or ""),
        raw=raw,
    )
