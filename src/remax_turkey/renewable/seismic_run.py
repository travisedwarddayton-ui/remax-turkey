"""Build + emit the seismic-risk factor across all listings (agent targeting).

build(): for every geocoded listing, sample location PGA (nearest GEM grid node)
and parse building resilience (construction year), combine into a risk tier, and
persist to a `seismic` table.
emit():  agent-facing summary + a target list (lower-hazard AND newer-build).
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from .extract import decode_payload
from .hazard import assign_pga, load_turkey_pga, pga_band
from .seismic import parse_build_info, risk_tier

_SCHEMA = """
CREATE TABLE IF NOT EXISTS seismic (
    code         TEXT PRIMARY KEY,
    pga          REAL,
    hazard_band  TEXT,
    build_year   INTEGER,
    condition    TEXT,
    resilience   TEXT,
    risk_tier    TEXT
);
"""


def build(db_path: str, *, log=print) -> dict:
    con = sqlite3.connect(db_path)
    con.executescript(_SCHEMA)
    rows = con.execute(
        "SELECT code, lng, lat FROM listing_geo WHERE lat IS NOT NULL").fetchall()
    log(f"assigning PGA to {len(rows)} geocoded listings…")
    t = time.time()
    pga = assign_pga(rows, grid=load_turkey_pga())          # {code: (pga, band)}
    log(f"  PGA assigned in {time.time()-t:.1f}s; parsing building year…")

    # building resilience needs the payload → iterate listings
    blob = {c: p for c, p in con.execute(
        "SELECT l.code, cap.blob_path FROM listings l "
        "JOIN captures cap ON l.detail_sha256 = cap.sha256")}
    out = []
    t = time.time()
    for i, (code, _lng, _lat) in enumerate(rows):
        p, band = pga.get(code, (None, None))
        bi = parse_build_info(
            decode_payload(Path(blob[code]).read_text(encoding="utf-8", errors="ignore"))
        ) if code in blob else None
        yr = bi.build_year if bi else None
        cond = bi.condition if bi else None
        res = bi.resilience if bi else "unknown"
        out.append((code, p, band, yr, cond, res, risk_tier(band, res)))
        if i % 8000 == 0 and i:
            log(f"  {i}/{len(rows)}  {time.time()-t:.0f}s")
    con.executemany(
        "INSERT OR REPLACE INTO seismic VALUES (?,?,?,?,?,?,?)", out)
    con.commit()
    con.close()
    return {"listings": len(out)}


_HAZ = {"very_high": "Very high", "high": "High", "moderate": "Moderate", "low": "Lower"}
_TIER_ORDER = ["critical", "high", "moderate", "low"]


def emit(db_path: str, out_dir: str) -> dict:
    """Agent-facing seismic report: distribution, province ranking, target list."""
    con = sqlite3.connect(db_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    def rows(q, a=()):
        return con.execute(q, a).fetchall()

    total = rows("SELECT COUNT(*) FROM seismic")[0][0]
    tiers = dict(rows("SELECT risk_tier, COUNT(*) FROM seismic GROUP BY risk_tier"))
    # safest & riskiest provinces (min 40 listings) by avg PGA
    prov = rows(
        "SELECT g.province_raw, COUNT(*) n, ROUND(AVG(s.pga),3) "
        "FROM seismic s JOIN listing_geo g ON s.code=g.code "
        "WHERE g.province_raw NOT LIKE '%K.K.T.C%' "
        "GROUP BY g.province_raw HAVING n>=40 ORDER BY AVG(s.pga)")
    # AGENT TARGET LIST: lower-hazard zone AND newer build (post-2019)
    target = rows(
        "SELECT s.code, g.province_raw, s.build_year, s.pga "
        "FROM seismic s JOIN listing_geo g ON s.code=g.code "
        "WHERE s.risk_tier='low' AND s.resilience='low' AND s.build_year IS NOT NULL "
        "ORDER BY s.pga ASC, s.build_year DESC")
    critical = rows("SELECT COUNT(*) FROM seismic WHERE risk_tier='critical'")[0][0]

    L = ["# Seismic-Risk Factor — RE/MAX Türkiye listings (agent targeting)", "",
         "Location hazard (GEM PGA, 475-yr) × building resilience (construction year "
         "vs the 2018 TBDY code). Test/demo data (GEM CC BY-NC-SA).", "",
         f"- Listings tiered: **{total:,}**"]
    for t in _TIER_ORDER:
        L.append(f"  - {t.capitalize()} risk: **{tiers.get(t,0):,}**")
    L += ["", f"**Agent target list — lower-hazard zone + post-2018 build: "
          f"{len(target)} listings** (market these as earthquake-resilient).",
          f"**Flag for disclosure — critical (very-high hazard + pre-2000): {critical}.**", "",
          "## Safest provinces (lowest avg PGA, ≥40 listings)", "",
          "| Province | Listings | Avg PGA (g) |", "|---|---|---|"]
    for p, n, pga in prov[:8]:
        L.append(f"| {p} | {n} | {pga} |")
    L += ["", "## Highest-hazard provinces", "", "| Province | Listings | Avg PGA (g) |",
          "|---|---|---|"]
    for p, n, pga in list(reversed(prov))[:8]:
        L.append(f"| {p} | {n} | {pga} |")
    L += ["", f"## Target shortlist (top 25 of {len(target)})", "",
          "| Listing | Province | Built | PGA (g) |", "|---|---|---|---|"]
    for code, p, yr, pga in target[:25]:
        L.append(f"| {code} | {p} | {yr} | {round(pga,3) if pga else '—'} |")
    (out / "seismic_report.md").write_text("\n".join(L), encoding="utf-8")
    con.close()
    return {"tiers": tiers, "target_list": len(target), "critical": critical,
            "report": str(out / "seismic_report.md")}


def emit_map(db_path: str, geojson_path: str, out_dir: str) -> dict:
    """Province PGA-hazard choropleth + target-listing pins (agent view)."""
    import json as _json
    import branca.colormap as cm
    import folium
    from folium.plugins import MarkerCluster
    from .viz import _norm_province

    con = sqlite3.connect(db_path)
    geo = _json.load(open(geojson_path, encoding="utf-8"))
    # avg PGA per (normalised) province
    prov_pga: dict[str, list] = {}
    for raw, pga in con.execute(
            "SELECT g.province_raw, s.pga FROM seismic s "
            "JOIN listing_geo g ON s.code=g.code WHERE s.pga IS NOT NULL"):
        p = _norm_province(raw)
        if p:
            prov_pga.setdefault(p, []).append(pga)
    avg = {p: sum(v) / len(v) for p, v in prov_pga.items()}

    fmap = folium.Map(location=[39.2, 34.5], zoom_start=6, tiles="CartoDB positron")
    cmap = cm.LinearColormap(["#2c7bb6", "#ffffbf", "#d7191c"], vmin=0.05, vmax=0.6,
                             caption="Seismic hazard — avg PGA (g), 475-yr")

    def style(feat):
        v = avg.get(feat["properties"]["name"])
        return {"fillColor": cmap(v) if v is not None else "#eee",
                "color": "#999", "weight": 1, "fillOpacity": 0.75 if v else 0.3}

    for f in geo["features"]:
        v = avg.get(f["properties"]["name"])
        f["properties"]["_lab"] = (f"{f['properties']['name']}: avg PGA "
                                   f"{v:.3f} g" if v is not None else f["properties"]["name"])
    haz = folium.FeatureGroup(name="Seismic hazard by province", show=True)
    folium.GeoJson(geo, style_function=style,
                   tooltip=folium.GeoJsonTooltip(fields=["_lab"], labels=False)).add_to(haz)
    haz.add_to(fmap); cmap.add_to(fmap)

    # target listings: low risk-tier + newer build = earthquake-resilient picks
    pins = folium.FeatureGroup(name="Target listings (lower-hazard + post-2018)", show=True)
    cl = MarkerCluster().add_to(pins)
    n = 0
    for code, yr, pga, lat, lng, url in con.execute(
            "SELECT s.code, s.build_year, s.pga, g.lat, g.lng, l.url "
            "FROM seismic s JOIN listing_geo g ON s.code=g.code "
            "JOIN listings l ON s.code=l.code "
            "WHERE s.risk_tier='low' AND s.resilience='low' AND g.lat IS NOT NULL"):
        folium.CircleMarker(
            [lat, lng], radius=5, color="#1a9850", fill=True, fill_color="#1a9850",
            fill_opacity=0.9,
            popup=folium.Popup(f"<b>{code}</b><br>Built {yr} · PGA {pga:.3f} g"
                               f"<br><a href='{url}' target='_blank'>open ↗</a>", max_width=260)
        ).add_to(cl)
        n += 1
    pins.add_to(fmap)
    folium.LayerControl(collapsed=False).add_to(fmap)
    p = Path(out_dir); p.mkdir(parents=True, exist_ok=True)
    fmap.save(str(p / "seismic_map.html"))
    con.close()
    return {"map": str(p / "seismic_map.html"), "target_pins": n,
            "provinces": len(avg)}
