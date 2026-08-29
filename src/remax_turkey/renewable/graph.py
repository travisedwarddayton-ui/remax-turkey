"""LangGraph spine — the per-listing renewable-energy classifier.

    extract → screen → (candidate?) ─no→ finalize(none)
                          │yes
                          ▼
                       classify(VLM) ──► faithfulness_gate ──► finalize
                          ▲                     │
                          └──── refine (≤1) ────┘   (only if evidence ungrounded)

Genuine decomposition, not a single call in a router: the screen GENERATES
candidates, the VLM EVALUATES/adjudicates them, the faithfulness gate is a hard
GATE with a bounded REFINE loop (re-ask once when cited quotes aren't verbatim).
Idempotent (skip already-scored), resumable (results persisted per listing).
"""
from __future__ import annotations

from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from .extract import ListingContent
from .faithfulness import GateResult, verify
from .lexicon import is_residential
from .screen import ScreenResult, screen_content
from .store import ListingRow, Store
from .vlm import VlmVerdict, classify

MAX_REFINE = 1


class LState(TypedDict, total=False):
    row: ListingRow
    content: ListingContent
    screen: ScreenResult
    verdict: VlmVerdict
    gate: GateResult
    retries: int
    finding: dict            # the record to persist


def _node_extract(state: LState, *, store: Store, n_images: int) -> LState:
    content = store.load_content(state["row"], n_images=n_images)
    return {"content": content, "retries": 0}


def _node_screen(state: LState) -> LState:
    return {"screen": screen_content(state["content"])}


def _route_candidate(state: LState) -> str:
    # Goal = HOMES: only residential candidates reach the VLM. Non-residential
    # renewable mentions (solar-farm land, factories) short-circuit to none.
    s, c = state["screen"], state["content"]
    if s.is_candidate and is_residential(c.category):
        return "classify"
    return "finalize"


def _node_classify(state: LState) -> LState:
    c, s = state["content"], state["screen"]
    note = None
    if state.get("retries", 0) > 0:
        note = "Your previous citation was not found verbatim in the description."
    verdict = classify(
        c.description_text, c.energy_class, c.image_paths,
        flagged_snippets=s.citation_snippets(), retry_note=note,
    )
    return {"verdict": verdict}


def _node_gate(state: LState) -> LState:
    c = state["content"]
    return {"gate": verify(state["verdict"], c.description_text, category=c.category)}


def _route_gate(state: LState) -> str:
    g = state["gate"]
    if (not g.committed and g.reason.startswith("no grounded evidence")
            and state.get("retries", 0) < MAX_REFINE):
        return "refine"
    return "finalize"


def _node_refine(state: LState) -> LState:
    return {"retries": state.get("retries", 0) + 1}


def _node_finalize(state: LState, *, scored_at: str) -> LState:
    c = state["content"]
    s = state["screen"]
    g: Optional[GateResult] = state.get("gate")
    v: Optional[VlmVerdict] = state.get("verdict")
    if g is None:                       # did not reach the VLM
        if s.is_candidate and not is_residential(c.category):
            reason = f"non-residential ({c.category}) — cue present but not a home"
        elif s.is_candidate:
            reason = "candidate but skipped VLM"
        else:
            reason = "screened out (no cue)"
        finding = dict(
            code=c.code, input_hash=Store.input_hash(c),
            provisional=s.provisional_class, final_class="none", confidence=0.0,
            committed=False, text_evidence=[], image_evidence=[],
            energy_class=c.energy_class, reasoning=reason, category=c.category,
            scored_at=scored_at)
    else:
        finding = dict(
            code=c.code, input_hash=Store.input_hash(c),
            provisional=s.provisional_class, final_class=g.final_class,
            confidence=g.confidence, committed=g.committed,
            text_evidence=g.grounded_text, image_evidence=g.grounded_images,
            energy_class=c.energy_class,
            reasoning=(v.reasoning if v else "") + f" | gate: {g.reason}",
            installed=bool(v and v.installed), category=c.category,
            raw_verdict=({
                "renewable": v.renewable, "installed": v.installed, "class": v.klass,
                "confidence": v.confidence, "text_evidence": v.text_evidence,
                "image_evidence": v.image_evidence, "pv_vs_thermal_note": v.pv_vs_thermal_note,
                "reasoning": v.reasoning, "error": v.error} if v else None),
            scored_at=scored_at)
    return {"finding": finding}


def build_graph(store: Store, *, n_images: int = 4, scored_at: str = ""):
    g = StateGraph(LState)
    g.add_node("extract", lambda s: _node_extract(s, store=store, n_images=n_images))
    g.add_node("screen", _node_screen)
    g.add_node("classify", _node_classify)
    g.add_node("gate", _node_gate)
    g.add_node("refine", _node_refine)
    g.add_node("finalize", lambda s: _node_finalize(s, scored_at=scored_at))

    g.add_edge(START, "extract")
    g.add_edge("extract", "screen")
    g.add_conditional_edges("screen", _route_candidate,
                            {"classify": "classify", "finalize": "finalize"})
    g.add_edge("classify", "gate")
    g.add_conditional_edges("gate", _route_gate,
                            {"refine": "refine", "finalize": "finalize"})
    g.add_edge("refine", "classify")
    g.add_edge("finalize", END)
    return g.compile()
