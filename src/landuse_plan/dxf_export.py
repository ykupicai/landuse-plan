# -*- coding: utf-8 -*-
"""候選配置 → DXF（圖層命名比照 `outputs/善化圳西段/草圖配置_15.dxf`）。

圖層：基地界線／住宅區／道路用地／綠地／公園／公園兼滯洪池／滯洪池／停車場／
道路中心線／標註。R2013（AC1027）、單位公尺（$INSUNITS＝6）、座標 EPSG:3826 原值。

★ `停車場` 圖層一律建立但目前為空：生成器**不產生疊套幾何**（公園兼滯洪池內含
  停車場屬多目標使用的疊套，會讓分區面積總和重複計算，面積閉合不變式正是抓這件事），
  故停車場列人工確認，不畫進用地圖層。
★ `滯洪池` 圖層是參考檔沒有的：獨立型式（非與公園合併）的滯洪設施需要一個圖層，
  不得併進「公園兼滯洪池」——那會把地面式滯洪畫成可全額計入三十六點的用地。
"""
from __future__ import annotations

from pathlib import Path

import ezdxf
from shapely import wkt as _wkt
from shapely.geometry.base import BaseGeometry

from .geom_hygiene import parts_of
from .seams import Layout, Site

# 圖層 → AutoCAD 顏色索引（比照參考檔）
LAYERS: dict[str, int] = {
    "基地界線": 1,
    "住宅區": 2,
    "道路用地": 8,
    "綠地": 3,
    "公園": 3,
    "公園兼滯洪池": 4,
    "滯洪池": 5,
    "停車場": 6,
    "標註": 7,
    "道路中心線": 9,
}
TEXT_HEIGHT = 3.0


def _rings(g: BaseGeometry):
    for p in parts_of(g):
        yield list(p.exterior.coords)
        for r in p.interiors:
            yield list(r.coords)


def write_layout_dxf(path: Path, layout: Layout, site: Site) -> Path:
    doc = ezdxf.new("R2013")
    doc.header["$INSUNITS"] = 6
    for name, color in LAYERS.items():
        doc.layers.add(name, color=color)
    msp = doc.modelspace()

    def poly(layer: str, g: BaseGeometry) -> None:
        for ring in _rings(g):
            msp.add_lwpolyline([(x, y) for x, y, *_ in ring], close=True,
                               dxfattribs={"layer": layer})

    def text(s: str, x: float, y: float, h: float = TEXT_HEIGHT) -> None:
        t = msp.add_text(s, dxfattribs={"layer": "標註", "height": h})
        t.set_placement((x, y), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)

    poly("基地界線", site.geom)
    for pc in layout.parcels:
        layer = pc.use if pc.use in LAYERS else "標註"
        if layer == "標註":
            raise ValueError(f"用地 {pc.use!r} 沒有對應圖層——不得默默畫到標註層")
        poly(layer, pc.geom)
        if pc.use == "道路用地":
            continue
        for part in parts_of(pc.geom):
            if part.area < 300.0:
                continue
            c = part.representative_point()
            text(pc.use, c.x, c.y + 2.5)
            text(f"{part.area:,.0f}㎡", c.x, c.y - 2.5, 2.4)

    for ax in layout.params.get("道路軸線_幾何", []) or []:
        line = _wkt.loads(ax["wkt"])
        for seg in getattr(line, "geoms", [line]):
            msp.add_lwpolyline(list(seg.coords), dxfattribs={"layer": "道路中心線"})
        mid = line.interpolate(0.5, normalized=True)
        text(f"{ax['層級']} {ax['寬度_m']:g}m", mid.x, mid.y, 2.4)

    p = layout.params
    minx, miny, maxx, maxy = site.geom.bounds
    lines = [
        f"{layout.layout_id}　{p.get('掃描組合', '')}",
        f"道路率 {p.get('道路率', 0):.2%}　三十六點 {p.get('公園綠地廣場兒童遊樂場比例', 0):.2%}"
        f"　範圍內公設 {p.get('公設實際比例_範圍內', 0):.2%}",
        f"座向 {p.get('基準格網方位_度', 0):.2f}°（{p.get('道路方位基準', '')}）"
        f"　出入口 {p.get('出入口_處數', '')} 處　截角 {p.get('路口截角_處數', '')} 處",
    ]
    for k, s in enumerate(lines):
        text(s, (minx + maxx) / 2.0, maxy + 30.0 - 6.0 * k, 3.0)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(path)
    return path


__all__ = ["LAYERS", "write_layout_dxf"]
