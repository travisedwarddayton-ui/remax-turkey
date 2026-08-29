# Renewable-Energy Home Finder — Design Ledger

**Origin:** Murat (RE/MAX Türkiye) approved 2026-06-11 use of his listing data for a demo of
"identify which homes use renewable energy so they can be marketed better" (concept came from a
Florida realtor). Build the general MACHINE (any market), validate on Turkey data we already hold.

## Grounded facts (verified against on-disk raw zone, 2026-07-03)
- Raw zone: `data/catalog.sqlite` — **36,153 listings**, ~784k captures / 67 GB, content-addressed,
  ~829k listing→image links. No re-crawl needed.
- Listing detail = Next.js SSR HTML; content in `__next_f` payload with `<`-escaped markup.
- **Renewable signal is in the free-text description** (`<br>`-bulleted, Turkish), NOT structured
  attributes. Amenity booleans exist (`"Solaryum":false` etc.) but none for renewable.
- Honesty trap CONFIRMED: naive `solar` grep = 3875 hits = ALL noise (`Solaryum` tanning amenity).
  Use Turkish-specific terms only.
- Honest candidate pool (files containing term): güneş enerji 279, jeotermal 97, güneş panel 65,
  yenilenebilir 18, fotovoltaik 3. After dedup/overlap ≈ a few hundred listings.
- Within candidates the classes genuinely split: **PV/generation vs solar-water-heating vs
  geothermal vs generic-eco-claim** — only a grounded LLM read can separate them.

## The three renewable classes (output taxonomy — never collapse to one "renewable" label)
1. `pv_generation`   — photovoltaic panels producing electricity (highest marketing value)
2. `solar_thermal`   — güneş enerjili su ısıtma / water-heating (common, NOT generation)
3. `geothermal`      — jeotermal heating (regional)
4. `generic_eco`     — sustainability language, no concrete system named
Each finding carries: class, confidence, **cited text snippet**, **confirming image ref+crop**,
and a PV-vs-thermal disambiguation note. Downgrade-never-commit (reuse homework grounding contract).

## LangGraph spine (genuine decompose: generate→evaluate→refine, idempotent, resumable)
0. **inventory**   — read catalog; iterate listings; content-hash cache per listing (skip if scored).
1. **extract**     — parse `__next_f` → clean description text + feature map + image sha list.
2. **text_screen** — cheap term gate over DESCRIPTION ONLY (exclude Solaryum); Turkish lexicon.
                     Non-hits exit as `none` (still recorded, for honest counts).
3. **text_classify** (local LLM, Qwen3-30B) — grounded classify into taxonomy w/ cited snippet.
4. **vision_confirm** (VL model, 4090) — on candidate listing images: detect rooftop PV array vs
                     water-heater tank; confirm/deny/upgrade class. Grounds the text claim in pixels.
5. **faithfulness_gate** — invariant: every asserted class must cite text OR image evidence; else
                     downgrade to lower-confidence / generic_eco. Never invent.
6. **emit**        — write findings node + marketing shortlist (map/table), counts by class & city.
   Outputs are GRAPH NODES, not side scripts (per feedback-outputs-are-graph-nodes).

## Open infra decision (surfaced, not assumed)
Vision node needs a VL model. Local vLLM currently serves **text-only** Qwen3-30B-A3B-Instruct
(per memory local_llm_server). Need a Qwen-VL / vision model on the 4090 for step 4 — this is the
one real fork before coding (see chat).

## Generalization guard (no overfitting)
Turkish lexicon + remax.com.tr parser live in a **driver/config**, not graph logic. Swapping to the
Florida realtor = new lexicon (English: "solar panels", "PV", "net metering") + new site driver.
Graph, taxonomy, grounding gate, vision node stay identical. Validate on N>1 before claiming general.
