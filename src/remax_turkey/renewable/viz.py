"""Map output node — self-contained interactive HTML, no external map service.

Two layers over an offline Turkey-provinces polygon file:
  1. Clustered PINS — every committed renewable home, coloured by type, popup
     carrying its cited evidence + a link to the listing (the marketing tool).
  2. Province ADOPTION-RATE choropleth — renewable homes ÷ total listings in the
     province, per 1,000 listings. Normalises out city size so genuine hotspots
     show, not just "İstanbul has the most of everything". A minimum-sample gate
     greys out thin provinces (a 3-listing province is not a "hotspot").

Honesty: the rate is a floor (text-cue detections only). KKTC (Northern Cyprus)
listings appear as pins but are excluded from the Turkey-province choropleth.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import branca.colormap as cm
import folium
from folium.plugins import MarkerCluster

# RE/MAX cityName -> Turkey-provinces GeoJSON `name`. Only the non-1:1 cases.
_PROVINCE_MAP = {
    "İstanbul Anadolu": "İstanbul",
    "İstanbul Avrupa": "İstanbul",
    "Afyonkarahisar": "Afyon",
}

_CLASS_STYLE = {
    "pv_generation": ("#f4a300", "Solar PV (electricity)"),
    "solar_thermal": ("#e0392b", "Solar water heating"),
    "geothermal":    ("#8e44ad", "Geothermal heating"),
}


def _norm_province(raw: str | None) -> str | None:
    if not raw or "K.K.T.C." in raw:
        return None                      # KKTC -> not a Turkey province
    return _PROVINCE_MAP.get(raw, raw)


# Mobile: Folium/Leaflet is touch-native but its default HTML lacks a viewport
# tag and its overlays are desktop-sized. This adds the viewport tag and CSS so
# legends/colorbars/controls stay usable on a phone. Legends we render carry the
# `rm-legend` class so the media query can shrink them.
_MOBILE_HEAD = (
    '<meta name="viewport" content="width=device-width, initial-scale=1.0, '
    'maximum-scale=5.0">'
    '<style>'
    'html,body{margin:0}'
    '.leaflet-container{font-size:14px}'
    '@media (max-width:600px){'
    '  .rm-legend{font-size:11px !important;max-width:52vw;bottom:8px !important;'
    '    left:8px !important;padding:6px 8px !important;line-height:1.3}'
    '  .leaflet-control-layers-expanded{max-width:60vw;font-size:12px;'
    '    max-height:42vh;overflow:auto}'
    '  .leaflet-bar a{width:34px;height:34px;line-height:34px}'  # bigger tap zoom
    '  svg[width]{max-width:78vw;height:auto}'                   # shrink colorbars
    '}'
    '</style>')


def _apply_mobile(fmap) -> None:
    fmap.get_root().header.add_child(folium.Element(_MOBILE_HEAD))


def _gmaps(lat, lng) -> str:
    """Universal Google Maps link — opens the native app on iOS/Android, web else."""
    return f"https://www.google.com/maps/search/?api=1&query={lat},{lng}"


def _links(url, lat, lng) -> str:
    """Popup footer: listing link + Google Maps deep link (tap to navigate)."""
    return (f"<a href='{url}' target='_blank'>open listing ↗</a> &nbsp;·&nbsp; "
            f"<a href='{_gmaps(lat, lng)}' target='_blank'>📍 Google Maps</a>")


def _seismic_avg_pga(con) -> dict:
    d: dict[str, list] = {}
    for raw, pga in con.execute(
            "SELECT g.province_raw, s.pga FROM seismic s "
            "JOIN listing_geo g ON s.code=g.code WHERE s.pga IS NOT NULL"):
        p = _norm_province(raw)
        if p:
            d.setdefault(p, []).append(pga)
    return {p: sum(v) / len(v) for p, v in d.items()}


def emit_combined_map(db_path: str, geojson_path: str, out_dir: str, *, min_n: int = 100) -> dict:
    """One layered decision map: seismic + renewable choropleths + 3 pin sets.

    Layers (toggle in the control): seismic-hazard choropleth (default on) as the
    risk backdrop; renewable adoption-rate choropleth; and pins for the
    renewable×low-seismic-risk INTERSECTION (default on — the premium cut),
    all renewable homes, and all seismic 'target' listings.
    """
    con = sqlite3.connect(db_path)
    geo = json.load(open(geojson_path, encoding="utf-8"))
    seis = _seismic_avg_pga(con)
    renew = _rates(con, min_n)                       # {prov: {per1000,...}}
    clause = _confirmed_clause(con)

    fmap = folium.Map(location=[39.2, 34.5], zoom_start=6, tiles="CartoDB positron")
    seis_cm = cm.LinearColormap(["#2c7bb6", "#ffffbf", "#d7191c"], vmin=0.05, vmax=0.6,
                                caption="Seismic hazard — avg PGA (g), 475-yr")
    rvals = [v["per1000"] for v in renew.values() if v["per1000"] is not None]
    renew_cm = cm.LinearColormap(["#f7fbff", "#4292c6", "#08519c"], vmin=0,
                                 vmax=max(rvals) if rvals else 1,
                                 caption="Renewable homes / 1,000 listings")
    seis_cm.width = renew_cm.width = 300           # fit narrow phone screens

    for f in geo["features"]:
        nm = f["properties"]["name"]
        sv = seis.get(nm)
        rv = renew.get(nm, {}).get("per1000")
        f["properties"]["_seis"] = f"{nm}: avg PGA {sv:.3f} g" if sv is not None else nm
        f["properties"]["_renew"] = (f"{nm}: {rv:.1f}/1000 renewable"
                                     if rv is not None else f"{nm}: n<{min_n}")

    def seis_style(f):
        v = seis.get(f["properties"]["name"])
        return {"fillColor": seis_cm(v) if v is not None else "#eee",
                "color": "#999", "weight": 1, "fillOpacity": 0.75 if v else 0.3}

    def renew_style(f):
        v = renew.get(f["properties"]["name"], {}).get("per1000")
        return {"fillColor": renew_cm(v) if v is not None else "#e0e0e0",
                "color": "#888", "weight": 1, "fillOpacity": 0.7 if v is not None else 0.3}

    haz = folium.FeatureGroup(name="① Seismic hazard (PGA) — backdrop", show=True)
    folium.GeoJson(geo, style_function=seis_style,
                   tooltip=folium.GeoJsonTooltip(fields=["_seis"], labels=False)).add_to(haz)
    haz.add_to(fmap)
    rade = folium.FeatureGroup(name="② Renewable adoption rate", show=False)
    folium.GeoJson(geo, style_function=renew_style,
                   tooltip=folium.GeoJsonTooltip(fields=["_renew"], labels=False)).add_to(rade)
    rade.add_to(fmap)
    seis_cm.add_to(fmap); renew_cm.add_to(fmap)

    # ★ intersection: confirmed renewable AND lower seismic risk (the premium cut)
    inter = folium.FeatureGroup(name="★ Renewable + low seismic-risk", show=True)
    n_int = 0
    for code, klass, tier, yr, pga, lat, lng, url in con.execute(
            "SELECT f.code, f.final_class, s.risk_tier, s.build_year, s.pga, g.lat, g.lng, l.url "
            "FROM renewable_findings f JOIN seismic s ON f.code=s.code "
            "JOIN listing_geo g ON f.code=g.code JOIN listings l ON f.code=l.code "
            "WHERE " + clause + " AND s.risk_tier IN ('low','moderate') AND g.lat IS NOT NULL"):
        _, label = _CLASS_STYLE.get(klass, ("#111", klass))
        folium.Marker(
            [lat, lng], icon=folium.Icon(color="orange", icon="star", prefix="fa"),
            popup=folium.Popup(f"<b>★ {label}</b><br>{code} · {tier} seismic risk"
                               f"<br>Built {yr or '—'} · PGA {pga:.3f} g<br>"
                               + _links(url, lat, lng), max_width=280)
        ).add_to(inter)
        n_int += 1
    inter.add_to(fmap)

    # all confirmed renewable homes (coloured by type)
    rp = folium.FeatureGroup(name=f"Renewable homes (all)", show=False)
    rcl = MarkerCluster().add_to(rp)
    for code, klass, lat, lng, url in con.execute(
            "SELECT f.code, f.final_class, g.lat, g.lng, l.url FROM renewable_findings f "
            "JOIN listing_geo g ON f.code=g.code JOIN listings l ON f.code=l.code "
            "WHERE " + clause + " AND g.lat IS NOT NULL"):
        color, label = _CLASS_STYLE.get(klass, ("#2c7fb8", klass))
        folium.CircleMarker([lat, lng], radius=6, color=color, fill=True,
                            fill_color=color, fill_opacity=0.9,
                            popup=folium.Popup(f"<b>{label}</b><br>{code}<br>"
                                               + _links(url, lat, lng), max_width=260)
                            ).add_to(rcl)
    rp.add_to(fmap)

    # all seismic target listings (lower-hazard + new build)
    tp = folium.FeatureGroup(name="Seismic target listings", show=False)
    tcl = MarkerCluster().add_to(tp)
    for code, yr, pga, lat, lng, url in con.execute(
            "SELECT s.code, s.build_year, s.pga, g.lat, g.lng, l.url FROM seismic s "
            "JOIN listing_geo g ON s.code=g.code JOIN listings l ON s.code=l.code "
            "WHERE s.risk_tier='low' AND s.resilience='low' AND g.lat IS NOT NULL"):
        folium.CircleMarker([lat, lng], radius=4, color="#1a9850", fill=True,
                            fill_color="#1a9850", fill_opacity=0.85,
                            popup=folium.Popup(f"<b>{code}</b><br>Built {yr} · PGA {pga:.3f} g<br>"
                                               + _links(url, lat, lng), max_width=260)
                            ).add_to(tcl)
    tp.add_to(fmap)

    legend = (
        '<div class="rm-legend" style="position:fixed;bottom:24px;left:24px;z-index:9999;'
        'background:white;padding:8px 12px;border:1px solid #bbb;border-radius:6px;'
        'font:12px sans-serif">'
        '<b>Pins</b><br>★ Renewable + low seismic-risk (premium)<br>'
        '<span style="color:#f4a300">●</span> PV &nbsp;'
        '<span style="color:#e0392b">●</span> Solar-thermal &nbsp;'
        '<span style="color:#8e44ad">●</span> Geothermal<br>'
        '<span style="color:#1a9850">●</span> Seismic target (lower-hazard + new build)</div>')
    fmap.get_root().html.add_child(folium.Element(legend))
    folium.LayerControl(collapsed=True).add_to(fmap)
    _apply_mobile(fmap)

    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    path = out / "remax_decision_map.html"
    fmap.save(str(path))
    con.close()
    return {"map": str(path), "intersection_pins": n_int,
            "seismic_provinces": len(seis)}


def _confirmed_clause(con) -> str:
    """SQL predicate for the final list: 2-model consensus if a re-verify exists."""
    has = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                      "AND name='verify'").fetchone()[0]
    if has and con.execute("SELECT COUNT(*) FROM verify").fetchone()[0]:
        return ("f.committed=1 AND f.code IN (SELECT code FROM verify WHERE agrees=1)")
    return "f.committed=1"


def _rates(con: sqlite3.Connection, min_n: int):
    """province -> {total, renewable, per1000} using the full listing denominator."""
    totals: dict[str, int] = {}
    for raw, n in con.execute(
            "SELECT province_raw, COUNT(*) FROM listing_geo GROUP BY province_raw"):
        p = _norm_province(raw)
        if p:
            totals[p] = totals.get(p, 0) + n
    renew: dict[str, int] = {}
    for (raw,) in con.execute(
            "SELECT g.province_raw FROM renewable_findings f "
            "JOIN listing_geo g ON f.code=g.code WHERE " + _confirmed_clause(con)):
        p = _norm_province(raw)
        if p:
            renew[p] = renew.get(p, 0) + 1
    out = {}
    for p, tot in totals.items():
        r = renew.get(p, 0)
        out[p] = {"total": tot, "renewable": r,
                  "per1000": (1000.0 * r / tot) if tot >= min_n else None}
    return out


def emit_map(db_path: str, geojson_path: str, out_dir: str, *, min_n: int = 50) -> dict:
    con = sqlite3.connect(db_path)
    geo = json.load(open(geojson_path, encoding="utf-8"))
    rates = _rates(con, min_n)

    fmap = folium.Map(location=[39.2, 34.0], zoom_start=6, tiles="CartoDB positron")

    # ---- layer 2: choropleth (added first so pins sit on top) ----
    vals = [v["per1000"] for v in rates.values() if v["per1000"] is not None]
    vmax = max(vals) if vals else 1.0
    colormap = cm.LinearColormap(
        ["#f7fbff", "#9ecae1", "#4292c6", "#08519c"], vmin=0, vmax=vmax,
        caption="Renewable-energy homes per 1,000 listings (grey = sample < %d)" % min_n)

    def style(feature):
        name = feature["properties"]["name"]
        rec = rates.get(name)
        p1000 = rec["per1000"] if rec else None
        return {"fillColor": colormap(p1000) if p1000 is not None else "#e0e0e0",
                "color": "#888", "weight": 1, "fillOpacity": 0.7 if p1000 is not None else 0.35}

    def tip(feature):
        name = feature["properties"]["name"]
        rec = rates.get(name, {"total": 0, "renewable": 0, "per1000": None})
        rate = f"{rec['per1000']:.1f}/1000" if rec.get("per1000") is not None else "n<%d" % min_n
        feature["properties"]["_label"] = (
            f"{name}: {rec['renewable']} renewable of {rec['total']} listings ({rate})")
        return feature

    for f in geo["features"]:
        tip(f)
    ch = folium.FeatureGroup(name="Adoption rate by province", show=True)
    folium.GeoJson(
        geo, style_function=style,
        tooltip=folium.GeoJsonTooltip(fields=["_label"], labels=False),
    ).add_to(ch)
    ch.add_to(fmap)
    colormap.add_to(fmap)

    # ---- layer 1: clustered pins per committed home ----
    pins = folium.FeatureGroup(name="Renewable homes (pins)", show=True)
    cluster = MarkerCluster().add_to(pins)
    q = ("SELECT f.code, f.final_class, f.confidence, f.text_evidence, f.energy_class, "
         "g.lat, g.lng, l.url FROM renewable_findings f "
         "JOIN listing_geo g ON f.code=g.code JOIN listings l ON f.code=l.code "
         "WHERE " + _confirmed_clause(con) + " AND g.lat IS NOT NULL")
    plotted = 0
    for code, klass, conf, tev, ecls, lat, lng, url in con.execute(q):
        color, label = _CLASS_STYLE.get(klass, ("#2c7fb8", klass))
        ev = "; ".join(json.loads(tev or "[]")[:2])
        popup = folium.Popup(html=(
            f"<b>{label}</b><br>Listing {code} &middot; conf {conf:.2f}"
            f"{' &middot; cert ' + ecls if ecls else ''}<br>"
            f"<i>{ev[:180]}</i><br><a href='{url}' target='_blank'>open listing ↗</a>"),
            max_width=320)
        folium.CircleMarker(
            location=[lat, lng], radius=6, color=color, fill=True,
            fill_color=color, fill_opacity=0.9, popup=popup).add_to(cluster)
        plotted += 1
    pins.add_to(fmap)

    # legend for pin colours
    legend = (
        '<div style="position:fixed;bottom:24px;left:24px;z-index:9999;background:white;'
        'padding:8px 12px;border:1px solid #bbb;border-radius:6px;font:12px sans-serif">'
        '<b>Renewable type</b><br>'
        '<span style="color:#f4a300">●</span> Solar PV (electricity)<br>'
        '<span style="color:#e0392b">●</span> Solar water heating<br>'
        '<span style="color:#8e44ad">●</span> Geothermal heating</div>')
    fmap.get_root().html.add_child(folium.Element(legend))
    folium.LayerControl(collapsed=False).add_to(fmap)

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "renewable_map.html"
    fmap.save(str(path))
    con.close()
    hotspots = sorted(
        ((p, v["per1000"], v["renewable"], v["total"]) for p, v in rates.items()
         if v["per1000"] is not None), key=lambda x: -x[1])[:8]
    return {"map": str(path), "pins": plotted,
            "provinces_rated": sum(1 for v in rates.values() if v["per1000"] is not None),
            "top_hotspots": hotspots}
