"""Emit node — the marketing deliverable from committed findings.

Reads the grounded, committed findings and writes two artifacts:
  * renewable_homes.json  — machine-readable shortlist (class, confidence, cited
                            text/image evidence, url) for the realtor's tooling
  * renewable_report.md   — human report: honest denominators + a per-class table
                            of marketable homes, each row carrying its evidence.

Honesty: the report states the full denominator (listings scanned) and that the
current pass only classifies listings whose TEXT mentions a cue — homes with
rooftop solar but silent descriptions are not yet caught (a vision-sweep pass is
future work), so counts are a floor, not a census.
"""
from __future__ import annotations

import collections
import json
from pathlib import Path

from .store import Store

_CLASS_LABEL = {
    "pv_generation": "Solar PV (electricity)",
    "solar_thermal": "Solar water heating",
    "geothermal": "Geothermal heating",
}


def emit(db_path: str, out_dir: str, *, scanned: int | None = None) -> dict:
    store = Store(db_path)
    has_verify = store.con.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='verify'"
    ).fetchone()[0] and store.con.execute("SELECT COUNT(*) FROM verify").fetchone()[0]
    # With a 2nd-model re-verify present, the PRIMARY list is the consensus set.
    findings = list(store.committed_findings(consensus="both" if has_verify else None))
    disputed = list(store.committed_findings(consensus="disputed")) if has_verify else []
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    by_class = collections.Counter(f["final_class"] for f in findings)
    total_scored = store.con.execute(
        "SELECT COUNT(*) FROM renewable_findings").fetchone()[0]

    # JSON shortlist. NB: image evidence is deliberately omitted — the crawler's
    # image->listing linking is imprecise (mixes in "similar listing" thumbnails),
    # so per-listing photos are unreliable. Every commit is TEXT-grounded.
    shortlist = [{
        "code": f["code"],
        "class": f["final_class"],
        "class_label": _CLASS_LABEL.get(f["final_class"], f["final_class"]),
        "confidence": round(f["confidence"], 2),
        "energy_class": f["energy_class"],
        "text_evidence": f["text_evidence"],
        "reasoning": f["reasoning"],
    } for f in findings]
    (out / "renewable_homes.json").write_text(
        json.dumps(shortlist, ensure_ascii=False, indent=2), encoding="utf-8")

    # Markdown report
    lines = ["# Renewable-Energy Homes — RE/MAX Türkiye (demo)", ""]
    lines.append(f"- Listings scored: **{total_scored:,}**"
                 + (f" of {scanned:,} in catalog" if scanned else ""))
    label = ("confirmed by TWO models" if has_verify else "grounded & committed")
    lines.append(f"- Renewable-energy homes ({label}): **{len(findings)}**")
    for k, v in by_class.most_common():
        lines.append(f"  - {_CLASS_LABEL.get(k, k)}: **{v}**")
    if has_verify:
        lines.append(f"- Single-model only (flagged for review, NOT in the list "
                     f"above): **{len(disputed)}**")
    lines.append("")
    lines.append("> Floor, not a census: this pass classifies listings whose text "
                 "states a renewable cue. Homes with rooftop solar but silent "
                 "descriptions are not yet caught (vision-sweep pass is future work). "
                 + ("Every home in the primary list was independently confirmed as an "
                    "installed, in-use system by two different models." if has_verify
                    else "Every home below is backed by a cited quote and/or a confirmed image."))
    lines.append("")

    for klass in ["pv_generation", "solar_thermal", "geothermal"]:
        homes = [f for f in findings if f["final_class"] == klass]
        if not homes:
            continue
        lines.append(f"## {_CLASS_LABEL[klass]} ({len(homes)})")
        lines.append("")
        lines.append("| Listing | Conf | Energy cert | Evidence |")
        lines.append("|---|---|---|---|")
        for f in sorted(homes, key=lambda x: -x["confidence"]):
            ev = "; ".join(f["text_evidence"][:2]) or ""
            if len(ev) > 90:
                ev = ev[:90] + "…"
            ev = ev.replace("|", "\\|")
            lines.append(
                f"| {f['code']} | {f['confidence']:.2f} | {f['energy_class'] or '—'} "
                f"| {ev} |")
        lines.append("")

    if disputed:
        lines.append(f"## ⚠️ Single-model / needs review ({len(disputed)})")
        lines.append("")
        lines.append("First model committed these; the second model read them as "
                     "infrastructure-ready, site-level or generic marketing rather than an "
                     "installed in-use system. Eyeball before marketing.")
        lines.append("")
        lines.append("| Listing | 1st model | 2nd model | Evidence |")
        lines.append("|---|---|---|---|")
        for f in disputed:
            ev = ("; ".join(f["text_evidence"][:2]) or "")[:80].replace("|", "\\|")
            lines.append(f"| {f['code']} | {_CLASS_LABEL.get(f['final_class'], f['final_class'])} "
                         f"| {f.get('v_class') or '—'} | {ev} |")
        lines.append("")

    (out / "renewable_report.md").write_text("\n".join(lines), encoding="utf-8")
    store.close()
    return {"confirmed": len(findings), "by_class": dict(by_class),
            "disputed": len(disputed), "total_scored": total_scored,
            "json": str(out / "renewable_homes.json"),
            "report": str(out / "renewable_report.md")}
