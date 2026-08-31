# -*- coding: utf-8 -*-
"""ticket 04b — 基地周邊條件判讀圖（SVG）。

**不是分區底圖，是「規劃起點圖」**：哪一段能開口、哪一段是義務側、水往哪去、
既有紋理從哪裡接進來、藍綠帶在哪。

這張圖存在的理由寫在票上：讓規劃者**在動筆之前**就能確認產線的理解是對的。
初版產線的失敗（在錯的地方開口、把灌溉渠道當受納水體、不知道山海圳綠道存在）
全部是無聲的——判讀正確與判讀錯誤的產出**看起來一模一樣**。一張能一眼核對的圖
是唯一在生成之前攔下這類錯誤的機制。

輸出 SVG 而非 PNG：純文字、無外部相依（不需 matplotlib／QGIS）、可版本控制、
可直接在瀏覽器與 Word 內檢視。字型走系列後備（Microsoft JhengHei → 微軟正黑體
→ sans-serif），缺字型不會壞版。
"""
from __future__ import annotations

from html import escape
from pathlib import Path

from .seams import SiteReading

W, H, PAD = 1100, 1000, 74

# 分區底色。與 `docs/判讀/_prototype_readmap.py` 一致（原型已由使用者看過）。
ZONE_FILL = {
    "農業區": "#EAF3DC", "住宅區": "#F6E3C8", "國宅專用區": "#F0D8B8",
    "國民住宅專用區": "#F0D8B8", "綠地": "#CDE8C0", "公園": "#BFE0B0",
    "甲種工業區": "#E0D5C8", "乙種工業區": "#E4DACD",
    "公園兼兒童遊樂場用地": "#BFE0B0", "計畫道路用地": "#FFFFFF",
    "道路兼供高速公路使用": "#F5F5F5",
}
_ZONE_DEFAULT = "#F2F2EE"

# OSM 層級設色。primary 最粗——台1線那類幹道是聯外的實體，視覺權重要對得上。
OSM_STYLE = {
    "primary": ("#D9534F", 4.0), "trunk": ("#D9534F", 4.0),
    "secondary": ("#E8913A", 3.0), "tertiary": ("#E8B84B", 2.4),
    "residential": ("#B0A8A0", 1.6), "unclassified": ("#B0A8A0", 1.4),
    "service": ("#B8B0A8", 1.2), "cycleway": ("#2E9E5B", 2.8),
    "footway": ("#9AB89A", 1.2), "path": ("#9AB89A", 1.2),
    "track": ("#A89878", 1.2),
}
_OSM_DEFAULT = ("#C0C0C0", 1.0)

CHANNEL_STYLE = {
    # ★ 灌溉與排水**不同色**。這不是美觀選擇：兩者法規意義相反（灌溉渠道不得作為
    #   受納水體），畫成同一種「溝渠」就是把判讀結論從圖上抹掉。
    "灌溉渠道": ("#3B8ED0", 2.2, "4 3"),
    "排水渠道": ("#1F6FB2", 3.2, ""),
}

_SITE_COLOR = "#B01818"
_FONT = "Microsoft JhengHei, 微軟正黑體, Noto Sans CJK TC, sans-serif"


def _fmt(v: float) -> str:
    return f"{v:.1f}"


def write_reading_map(path: Path, reading: SiteReading, site_geom, *, title: str = "") -> Path:
    """畫判讀圖。`site_geom` 為 shapely 幾何（EPSG:3826）。"""
    from shapely.geometry import box as _box

    view = site_geom.buffer(270).bounds
    minx, miny, maxx, maxy = view
    # ★ 畫圖前必須裁到視窗。渠道與 OSM way 的**幾何本身**可以很長（實測善化的
    #   「南幹線」灌溉渠道單條 10,911 m、Overpass 也會回整條 way），不裁就會產出
    #   座標到 -6,800 的點——SVG 照樣畫得出來、檔案照樣開得起來，只是大半內容
    #   落在畫布外，而且看不出是被裁掉還是本來就沒有。
    view_box = _box(minx, miny, maxx, maxy)
    span_x, span_y = max(maxx - minx, 1.0), max(maxy - miny, 1.0)
    s = min((W - 2 * PAD) / span_x, (H - 2 * PAD - 120) / span_y)
    ox = PAD + ((W - 2 * PAD) - span_x * s) / 2
    oy = PAD + ((H - 2 * PAD - 120) - span_y * s) / 2

    def X(x: float) -> float:
        return ox + (x - minx) * s

    def Y(y: float) -> float:
        return oy + (maxy - y) * s

    def draw(geom, attrs: str, *, clip: bool = True) -> list[str]:
        if geom is None or geom.is_empty:
            return []
        if clip:
            try:
                geom = geom.intersection(view_box)
            except Exception:  # noqa: BLE001 — 個別圖徵裁切失敗不擋整張圖
                pass
            if geom.is_empty:
                return []
        parts = (
            list(geom.geoms)
            if geom.geom_type.startswith("Multi") or geom.geom_type == "GeometryCollection"
            else [geom]
        )
        out: list[str] = []
        for g in parts:
            if g.is_empty:
                continue
            if g.geom_type == "Polygon":
                pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in g.exterior.coords)
                out.append(f'<polygon points="{pts}" {attrs}/>')
                for hole in g.interiors:
                    hp = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in hole.coords)
                    out.append(f'<polygon points="{hp}" fill="#FCFCFA" stroke="none"/>')
            elif g.geom_type in ("LineString", "LinearRing"):
                pts = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in g.coords)
                out.append(f'<polyline points="{pts}" fill="none" {attrs}/>')
            elif g.geom_type == "Point":
                out.append(f'<circle cx="{X(g.x):.1f}" cy="{Y(g.y):.1f}" r="3.5" {attrs}/>')
            else:
                out.extend(draw(g, attrs, clip=False))
        return out

    def txt(x, y, t, size=13, col="#222", anchor="start", weight="normal") -> str:
        return (
            f'<text x="{x:.0f}" y="{y:.0f}" font-size="{size}" fill="{col}" '
            f'text-anchor="{anchor}" font-weight="{weight}" font-family="{_FONT}">'
            f"{escape(str(t))}</text>"
        )

    p: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
        f'viewBox="0 0 {W} {H}">',
        f'<rect width="{W}" height="{H}" fill="#FCFCFA"/>',
    ]

    # ① 周邊都市計畫分區底圖
    for zp in reading.zone_polys:
        fill = ZONE_FILL.get(str(zp["zone"]), _ZONE_DEFAULT)
        p.extend(draw(zp["geom"], f'fill="{fill}" stroke="#C8C8C0" stroke-width="0.5"'))

    # ② 計畫道路（裁切後的局部路網）
    if reading.road_local is not None:
        p.extend(draw(reading.road_local, 'fill="#FFFFFF" stroke="#9A9A92" stroke-width="0.8"'))

    # ③ 灌溉／排水渠道（分色）
    for c in reading.channels:
        if c.geom is None:
            continue
        col, wid, dash = CHANNEL_STYLE.get(c.kind, ("#6699BB", 2.0, ""))
        da = f' stroke-dasharray="{dash}"' if dash else ""
        p.extend(draw(c.geom, f'stroke="{col}" stroke-width="{wid}"{da}'))

    # ④ OSM 現況道路（分層設色）
    for w in reading.osm_ways:
        if w.geom is None:
            continue
        col, wid = OSM_STYLE.get(w.highway, _OSM_DEFAULT)
        da = ' stroke-dasharray="6 4"' if w.highway == "cycleway" else ""
        p.extend(draw(w.geom, f'stroke="{col}" stroke-width="{wid}"{da}'))

    # ⑤ 基地界線
    p.extend(draw(site_geom, f'fill="none" stroke="{_SITE_COLOR}" stroke-width="3.2"'))

    # ⑥ 臨路段高亮（唯一可設主要出入口處）
    if reading.road_local is not None:
        for poly in (
            list(site_geom.geoms) if site_geom.geom_type == "MultiPolygon" else [site_geom]
        ):
            front = reading.road_local.buffer(0.8).intersection(poly.exterior)
            p.extend(
                draw(
                    front,
                    f'stroke="{_SITE_COLOR}" stroke-width="10" stroke-linecap="round" opacity="0.85"',
                )
            )

    # ⑦ 隔離綠帶義務側：沿義務側邊界畫粗綠虛線。
    #
    # ★ 這是**義務標示**，不是實際綠帶幾何（實際綠帶由 06R 依 10 公尺寬劃設）。
    #   畫在邊界上而不是只在中點放一個記號：義務側「是哪幾段」正是判讀要回答的問題，
    #   而一個中點記號看不出範圍——規劃者無從在動筆前核對。
    #   幾何由 `zone_polys` 中屬義務側的分區反推（判讀本身不存逐段幾何，
    #   `Frontage` 只有中點；這裡用「該分區外脹 1 公尺 ∩ 基地邊界」取回那幾段）。
    obliged_zones = {f.zone for f in reading.greenbelt_frontages}
    if obliged_zones:
        for zp in reading.zone_polys:
            if str(zp["zone"]) not in obliged_zones:
                continue
            for poly in (
                list(site_geom.geoms) if site_geom.geom_type == "MultiPolygon" else [site_geom]
            ):
                shared = zp["geom"].buffer(1.0).intersection(poly.exterior)
                p.extend(
                    draw(
                        shared,
                        'stroke="#2E7D32" stroke-width="7" stroke-dasharray="10 6" '
                        'stroke-linecap="round" opacity="0.8"',
                    )
                )

    # ⑧ 街道端頭
    for e in reading.street_ends:
        cx_, cy_ = X(e.at[0]), Y(e.at[1])
        p.append(f'<circle cx="{cx_:.1f}" cy="{cy_:.1f}" r="5" fill="none" '
                 f'stroke="#7A4FBF" stroke-width="2.4"/>')
        p.append(txt(cx_ + 8, cy_ + 4, f"既有街道端頭 {_fmt(e.distance_m)}m", 11, "#5A3A9A"))

    # 標註錨點：取該路線上**距基地最近**的那一點。
    # ★ 不用整條 way 的中點——一條 way 可以長達數公里（Overpass 回整條），
    #   中點會落在畫布外，標籤就此消失（而圖看起來只是「沒有標註」）。
    def label_anchor(geom):
        from shapely.ops import nearest_points

        return nearest_points(site_geom, geom)[1]

    # ⑨ 綠道標註
    seen_green: set[str] = set()
    for w in reading.greenways:
        if w.name in seen_green or w.geom is None:
            continue
        seen_green.add(w.name)
        c = label_anchor(w.geom)
        p.append(txt(X(c.x), Y(c.y), f"{w.name}（{w.distance_m:.1f}m）", 11.5, "#1B5E20",
                     weight="bold"))

    # ⑩ OSM 具名道路標註（去重，只標近的）
    seen: set[str] = set()
    for w in reading.osm_ways:
        if w.name == "無名" or w.name in seen or w.distance_m > 140 or w.highway == "cycleway":
            continue
        if w.geom is None:
            continue
        seen.add(w.name)
        c = label_anchor(w.geom)
        label = f"{w.name}" + (f"（{w.highway} ref={w.ref}）" if w.ref else f"（{w.highway}）")
        p.append(f'<circle cx="{X(c.x):.1f}" cy="{Y(c.y):.1f}" r="3" fill="#333"/>')
        p.append(txt(X(c.x) + 6, Y(c.y) - 5, label, 11.5, "#333", weight="bold"))

    # ⑪ 各邊界段介面標註
    for f in reading.frontages:
        if f.length_m < 15:
            continue
        lab = f"{f.compass}｜{f.kind}　{f.length_m:,.0f}m（{f.perimeter_share:.0%}）"
        if f.road_width_m:
            lab += f"　路寬 {f.road_width_m:.0f}m"
            if f.road_width_dispersed:
                lab += "⚠離散"
        col = "#7A1010" if f.kind == "計畫道路" else ("#2E7D32" if f.kind == "農業區" else "#3A3A3A")
        p.append(txt(X(f.mid[0]), Y(f.mid[1]), lab, 12.5, col, anchor="middle", weight="bold"))

    # ⑫ 標題與決定性事實
    heading = title or "基地周邊條件判讀"
    p.append(txt(PAD - 26, 34, heading, 19, "#111", weight="bold"))
    p.append(
        txt(
            PAD - 26, 54,
            f"基地 {reading.site_area_m2:,.2f} ㎡／邊界周長 {reading.boundary_length_m:,.1f} m",
            12, "#555",
        )
    )
    facts: list[str] = []
    if reading.primary_access is not None:
        pa = reading.primary_access
        facts.append(
            f"主要出入口面：{pa.compass}側臨計畫道路 {pa.length_m:,.1f} m"
            f"（佔周長 {pa.perimeter_share:.1%}）"
            + (f"，該處劃設路寬 {pa.road_width_m:.1f} m" if pa.road_width_m else "")
        )
    else:
        facts.append("⚠ 無臨計畫道路之邊界段：依十四點本案型無法成立（見報告備註）")
    if reading.connection_width_m is not None:
        facts.append(f"連接部分寬度（十三點）：{reading.connection_width_m:,.1f} m")
    if reading.drainage_outlet_compass:
        facts.append(
            f"排水出口／滯洪配置側：{reading.drainage_outlet_compass}"
            "（臨計畫道路側；★ 不得排入農業灌溉渠道）"
        )
    if reading.greenbelt_frontages:
        facts.append(
            f"隔離綠帶義務側（二十六點）：{reading.greenbelt_length_m:,.1f} m × 10 m ＝ "
            f"{reading.greenbelt_area_m2:,.0f} ㎡"
            + (f"＝基地 {reading.greenbelt_share_of_site:.2%}"
               if reading.greenbelt_share_of_site is not None else "")
        )
    for i, t in enumerate(facts):
        p.append(txt(PAD - 26, 74 + i * 17, "・" + t, 12, "#333"))

    # ⑬ 圖例
    ly = H - 104
    legend = [
        (_SITE_COLOR, "基地界線（粗）／臨路段（最粗，唯一可設主要出入口處）"),
        ("#D9534F", "OSM primary／trunk（幹道）"),
        ("#E8913A", "OSM secondary"),
        ("#E8B84B", "OSM tertiary（鄉道）"),
        ("#B8B0A8", "OSM residential／service（社區內部道路）"),
        ("#2E9E5B", "綠道／自行車道（cycleway，藍綠帶串聯對象）"),
        ("#3B8ED0", "灌溉渠道（★ 不得作為開發區排水受納水體）"),
        ("#1F6FB2", "排水渠道"),
        ("#2E7D32", "隔離綠帶義務側（毗鄰農業區）"),
        ("#7A4FBF", "既有街道端頭（延伸接入候選）"),
    ]
    for i, (c, t) in enumerate(legend):
        col_i, row_i = i % 2, i // 2
        x0 = PAD - 26 + col_i * 470
        y0 = ly + row_i * 19
        p.append(f'<line x1="{x0}" y1="{y0}" x2="{x0 + 26}" y2="{y0}" stroke="{c}" stroke-width="3.4"/>')
        p.append(txt(x0 + 32, y0 + 4, t, 11, "#444"))

    if reading.degradations:
        p.append(
            txt(PAD - 26, H - 14, "⚠ 本次判讀降級：" + "；".join(reading.degradations), 11.5,
                "#A33", weight="bold")
        )
    else:
        p.append(txt(PAD - 26, H - 14, f"OSM：{reading.osm_status}", 11, "#666"))

    p.append("</svg>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(p), encoding="utf-8")
    return path
