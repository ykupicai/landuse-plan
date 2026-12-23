# -*- coding: utf-8 -*-
"""基地周邊條件判讀圖 — 把「決定性事實」畫出來。

不是分區底圖，是**規劃起點圖**：哪一段能開口、哪一段是義務側、水往哪去、
既有紋理從哪裡接進來。
"""
from __future__ import annotations

import json
import math
import os

import geopandas as gpd
from pyproj import Transformer
from shapely import wkt as _wkt
from shapely.geometry import LineString
from shapely.ops import unary_union

SP = os.path.dirname(os.path.abspath(__file__))
SIB = r"C:\Users\user\Documents\Claude\Projects\大量圖資轉換工具"
W, H, PAD = 1040, 940, 70

ZONE_FILL = {
    "農業區": "#EAF3DC", "住宅區": "#F6E3C8", "國宅專用區": "#F0D8B8",
    "綠地": "#CDE8C0", "甲種工業區": "#E0D5C8", "乙種工業區": "#E4DACD",
    "公園兼兒童遊樂場用地": "#BFE0B0", "計畫道路用地": "#FFFFFF",
    "道路兼供高速公路使用": "#F5F5F5",
}


def main():
    state = r"C:\Users\user\Documents\Claude\Projects\土地使用計畫產線_landuse-plan\outputs\善化圳西段"
    site = _wkt.loads(json.load(open(f"{state}/artifacts/site.json", encoding="utf-8"))["wkt"])
    rd = json.load(open(f"{SP}/reading.json", encoding="utf-8"))

    view = site.buffer(260).bounds
    minx, miny, maxx, maxy = view
    s = min((W - 2 * PAD) / (maxx - minx), (H - 2 * PAD) / (maxy - miny))
    ox = PAD + ((W - 2 * PAD) - (maxx - minx) * s) / 2
    oy = PAD + ((H - 2 * PAD) - (maxy - miny) * s) / 2

    def X(x): return ox + (x - minx) * s
    def Y(y): return oy + (maxy - y) * s

    def path(geom, **kw):
        gs = list(geom.geoms) if geom.geom_type.startswith("Multi") or geom.geom_type == "GeometryCollection" else [geom]
        out = []
        for g in gs:
            if g.geom_type == "Polygon":
                pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in g.exterior.coords)
                out.append(f'<polygon points="{pts}" {kw["a"]}/>')
            elif g.geom_type in ("LineString", "LinearRing"):
                pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in g.coords)
                out.append(f'<polyline points="{pts}" fill="none" {kw["a"]}/>')
        return "\n".join(out)

    p = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">',
         f'<rect width="{W}" height="{H}" fill="#FCFCFA"/>']

    # 1) 周邊都市計畫分區
    urban = gpd.read_file(SIB + r"\都市計畫\全台都市計畫土地使用分區.shp", bbox=view)
    for z, g in zip(urban["zone"], urban.geometry):
        if g is None or g.is_empty:
            continue
        fill = ZONE_FILL.get(str(z), "#F2F2EE")
        p.append(path(g.intersection(_wkt.loads(site.buffer(260).wkt)),
                      a=f'fill="{fill}" stroke="#C8C8C0" stroke-width="0.5"'))

    # 2) 灌溉／排水渠道
    for rel, col, wid, lbl in [
        (r"2021全台農田水利灌排\農田\灌溉渠道.shp", "#3B8ED0", 2.2, "灌溉渠道"),
        (r"2021全台農田水利灌排\農田\排水渠道.shp", "#1F6FB2", 3.2, "排水渠道"),
    ]:
        g = gpd.read_file(os.path.join(SIB, rel), bbox=view)
        for geom in g.geometry:
            if geom is None or geom.is_empty:
                continue
            p.append(path(geom, a=f'stroke="{col}" stroke-width="{wid}"'))

    # 3) OSM 現況道路
    tf = Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True)
    osm = json.load(open(f"{SP}/osm.json", encoding="utf-8"))
    OSM_STYLE = {"primary": ("#D9534F", 4.0), "secondary": ("#E8913A", 3.0),
                 "tertiary": ("#E8B84B", 2.4), "residential": ("#B0A8A0", 1.6),
                 "service": ("#B8B0A8", 1.2), "cycleway": ("#2E9E5B", 2.6),
                 "track": ("#A89878", 1.2)}
    labels = []
    for w in osm["elements"]:
        gm = w.get("geometry") or []
        if len(gm) < 2:
            continue
        ln = LineString([tf.transform(q["lon"], q["lat"]) for q in gm])
        hw = w["tags"].get("highway")
        col, wid = OSM_STYLE.get(hw, ("#C0C0C0", 1.0))
        dash = ' stroke-dasharray="6 4"' if hw == "cycleway" else ""
        p.append(path(ln, a=f'stroke="{col}" stroke-width="{wid}"{dash}'))
        nm = w["tags"].get("name")
        if nm and site.distance(ln) < 130:
            labels.append((nm, hw, ln))

    # 4) 基地
    p.append(path(site, a='fill="none" stroke="#B01818" stroke-width="3.2"'))

    # 5) 臨路段（唯一可開口處）高亮
    road = unary_union([g for z, g in zip(urban["zone"], urban.geometry)
                        if "道路" in str(z) and "鐵路" not in str(z)])
    front = road.buffer(0.8).intersection(site.exterior)
    p.append(path(front, a='stroke="#B01818" stroke-width="9" stroke-linecap="round" opacity="0.85"'))

    # 6) 標註
    def txt(x, y, t, size=13, col="#222", anchor="start", weight="normal"):
        return (f'<text x="{x:.0f}" y="{y:.0f}" font-size="{size}" fill="{col}" '
                f'text-anchor="{anchor}" font-weight="{weight}" '
                f'font-family="Microsoft JhengHei, sans-serif">{t}</text>')

    seen = set()
    for nm, hw, ln in labels:
        if nm in seen:
            continue
        seen.add(nm)
        c = ln.interpolate(ln.project(site.centroid))
        p.append(f'<circle cx="{X(c.x):.1f}" cy="{Y(c.y):.1f}" r="3" fill="#333"/>')
        p.append(txt(X(c.x) + 6, Y(c.y) - 5, nm, 12, "#333", weight="bold"))

    # 邊界介面標註
    for m in rd["frontages"]:
        if m["length_m"] < 20:
            continue
        mx, my = m["mid"]
        lab = f'{m["方位"]}｜{m["kind"]}　{m["length_m"]:.0f}m'
        if m.get("road_width_m"):
            lab += f'（路寬 {m["road_width_m"]:.0f}m）'
        p.append(txt(X(mx), Y(my), lab, 12.5, "#7A1010" if m["kind"] == "計畫道路" else "#3A3A3A",
                     anchor="middle", weight="bold"))

    # 標題與圖例
    p.append(txt(PAD - 22, 32, "善化圳西段　基地周邊條件判讀", 19, "#111", weight="bold"))
    p.append(txt(PAD - 22, 52, "基地 84,535.63 ㎡（8.4536 公頃）／邊界周長 1,430.7 m／平均坡度 1.8%（DEM 網格法）", 12, "#555"))

    ly = H - 96
    leg = [("#B01818", "基地界線（粗）／唯一臨路段（最粗）"), ("#D9534F", "OSM primary（台1線）"),
           ("#E8913A", "OSM secondary（成功路）"), ("#2E9E5B", "山海圳綠道（cycleway）"),
           ("#1F6FB2", "排水渠道"), ("#3B8ED0", "灌溉渠道"), ("#B8B0A8", "社區內部道路")]
    for i, (c, t) in enumerate(leg):
        col = i % 2
        row = i // 2
        x0 = PAD - 22 + col * 400
        y0 = ly + row * 19
        p.append(f'<line x1="{x0}" y1="{y0}" x2="{x0+26}" y2="{y0}" stroke="{c}" stroke-width="3.4"/>')
        p.append(txt(x0 + 32, y0 + 4, t, 11.5, "#444"))

    p.append("</svg>")
    out = f"{SP}/善化_周邊條件判讀.svg"
    open(out, "w", encoding="utf-8").write("\n".join(p))
    print("寫出", out)


if __name__ == "__main__":
    main()
