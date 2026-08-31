# -*- coding: utf-8 -*-
"""基地周邊條件判讀 — 產出「決定性事實」而不只是資料。

與既有 build_context 的差別：
  build_context 回答「基地周邊有什麼」（分區組成、錨點清單）。
  本模組回答「這些東西**決定了什麼**」——出入口只能開在哪、路網必須往哪接、
  哪一側不能開口、排水往哪、介面對誰。

規劃者是從這些事實開始畫圖的，不是從基地的最小外接矩形開始切。
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import geopandas as gpd
from shapely import wkt as _wkt
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

SIBLING = r"C:\Users\user\Documents\Claude\Projects\大量圖資轉換工具"
URBAN_SHP = SIBLING + r"\都市計畫\全台都市計畫土地使用分區.shp"
IRRIG_DIR = SIBLING + r"\2021全台農田水利灌排"
ROAD_DIR = SIBLING + r"\2021 國道省道以外道路"

ROAD_INCLUDE = ("道路", "公路")
ROAD_EXCLUDE = ("鐵路",)
COMMUNITY_ZONES = ("住宅區", "國宅專用區", "國民住宅專用區", "商業區")


def _is_road(z: str) -> bool:
    z = str(z)
    if any(h in z for h in ROAD_EXCLUDE):
        return False
    return any(h in z for h in ROAD_INCLUDE)


@dataclass
class Frontage:
    """一段基地邊界，以及它對到什麼。"""

    kind: str                 # 計畫道路 / 既有社區 / 農業區 / 溝渠 / 其他分區
    zone: str
    length_m: float
    mid: tuple[float, float]
    bearing_deg: float        # 該段邊界的走向（0=東, 90=北）
    outward_deg: float        # 由基地向外的法向
    road_width_m: float | None = None


def _bearing(p0, p1) -> float:
    return math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0])) % 360.0


def _outward_normal(site, seg: LineString) -> float:
    """該段邊界由基地向外的法向（度）。取段中點兩側微移，落在基地外的那側。"""
    b = _bearing(seg.coords[0], seg.coords[-1])
    c = seg.interpolate(0.5, normalized=True)
    for cand in (b + 90.0, b - 90.0):
        r = math.radians(cand)
        probe = Point(c.x + 2.0 * math.cos(r), c.y + 2.0 * math.sin(r))
        if not site.contains(probe):
            return cand % 360.0
    return (b + 90.0) % 360.0


def _local_road_width(road_geom, at: Point, outward_deg: float) -> float | None:
    """自接觸點沿外法向射線，量道路在該方向的通過長度＝路寬。"""
    r = math.radians(outward_deg)
    ray = LineString([(at.x, at.y), (at.x + 200.0 * math.cos(r), at.y + 200.0 * math.sin(r))])
    seg = ray.intersection(road_geom)
    if seg.is_empty:
        return None
    return round(seg.length, 1)


def read_site(site_wkt: str, *, seg_len: float = 12.0, margin: float = 300.0) -> dict:
    site = _wkt.loads(site_wkt)
    bbox = site.buffer(margin).bounds

    urban = gpd.read_file(URBAN_SHP, bbox=bbox)
    urban = urban[urban.geometry.notna() & ~urban.geometry.is_empty]

    road_geom = unary_union(
        [g for z, g in zip(urban["zone"], urban.geometry) if _is_road(z)]
    )
    road_local = road_geom.intersection(site.buffer(margin)) if not road_geom.is_empty else road_geom

    # 逐段掃基地邊界：每 seg_len 公尺一段，看外側 3 公尺內對到什麼
    ring = site.exterior
    n = max(8, int(ring.length // seg_len))
    frontages: list[Frontage] = []
    for i in range(n):
        a = ring.interpolate(i / n, normalized=True)
        b = ring.interpolate((i + 1) / n, normalized=True)
        seg = LineString([a, b])
        out = _outward_normal(site, seg)
        r = math.radians(out)
        c = seg.interpolate(0.5, normalized=True)
        probe = Point(c.x + 3.0 * math.cos(r), c.y + 3.0 * math.sin(r))

        kind, zone, width = "未對到圖資", "", None
        if not road_local.is_empty and road_local.distance(probe) < 3.0:
            kind, zone = "計畫道路", "計畫道路用地"
            width = _local_road_width(road_local, c, out)
        else:
            hit = urban[urban.geometry.distance(probe) < 3.0]
            if len(hit):
                z = str(hit.iloc[0]["zone"])
                zone = z
                if any(k in z for k in COMMUNITY_ZONES):
                    kind = "既有社區"
                elif "農業" in z:
                    kind = "農業區"
                elif "工業" in z:
                    kind = "工業區"
                elif "綠地" in z or "公園" in z:
                    kind = "公共綠地"
                else:
                    kind = "其他分區"
        frontages.append(
            Frontage(kind, zone, seg.length, (c.x, c.y), _bearing(a.coords[0], b.coords[0]), out, width)
        )

    # 相鄰同類段合併（含首尾接回——環狀邊界的第一段與最後一段可能同類）
    merged: list[dict] = []
    for f in frontages:
        if merged and merged[-1]["kind"] == f.kind and merged[-1]["zone"] == f.zone:
            m = merged[-1]
        else:
            merged.append(
                {
                    "kind": f.kind,
                    "zone": f.zone,
                    "length_m": 0.0,
                    "segs": 0,
                    "widths": [],
                    "pts": [],
                }
            )
            m = merged[-1]
        m["length_m"] += f.length_m
        m["segs"] += 1
        m["pts"].append(f.mid)
        if f.road_width_m:
            m["widths"].append(f.road_width_m)
    if (
        len(merged) > 1
        and merged[0]["kind"] == merged[-1]["kind"]
        and merged[0]["zone"] == merged[-1]["zone"]
    ):
        tail = merged.pop()
        merged[0]["length_m"] += tail["length_m"]
        merged[0]["segs"] += tail["segs"]
        merged[0]["pts"] = tail["pts"] + merged[0]["pts"]
        merged[0]["widths"] += tail["widths"]

    # ★ 方位由**幾何位置**判定，不用法向平均。
    #   法向平均在不規則邊界上會得出無意義的值——實測踩過：西側的計畫道路段
    #   被算成「外法向 159°（南南東）」，因為那一段邊界本身是折線，各小段法向
    #   散佈在一個大扇形裡，算術平均落在扇形外。
    #   改用「該段中點群的重心相對基地重心」的方位，那才是規劃者說的「西側」。
    cx, cy = site.centroid.x, site.centroid.y
    COMPASS = [
        (22.5, "北"), (67.5, "東北"), (112.5, "東"), (157.5, "東南"),
        (202.5, "南"), (247.5, "西南"), (292.5, "西"), (337.5, "西北"), (360.1, "北"),
    ]
    for m in merged:
        px = sum(p[0] for p in m["pts"]) / len(m["pts"])
        py = sum(p[1] for p in m["pts"]) / len(m["pts"])
        # 方位角：自基地重心指向該段重心，以正北為 0、順時針
        brg = (90.0 - math.degrees(math.atan2(py - cy, px - cx))) % 360.0
        m["方位"] = next(name for lim, name in COMPASS if brg < lim)
        m["方位角"] = round(brg, 0)
        m["length_m"] = round(m["length_m"], 1)
        m["road_width_m"] = round(sum(m["widths"]) / len(m["widths"]), 1) if m["widths"] else None
        m["mid"] = (round(px, 1), round(py, 1))
        del m["widths"], m["pts"]

    return {
        "site_area_m2": round(site.area, 2),
        "boundary_length_m": round(ring.length, 1),
        "frontages": merged,
        "road_local_wkt": road_local.wkt if not road_local.is_empty else None,
        "urban_local": [
            {"zone": str(z), "wkt": g.wkt}
            for z, g in zip(urban["zone"], urban.geometry)
        ],
    }


if __name__ == "__main__":
    import sys

    state = sys.argv[1]
    site_wkt = json.load(open(f"{state}/artifacts/site.json", encoding="utf-8"))["wkt"]
    out = read_site(site_wkt)
    json.dump(out, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False)

    print(f"基地 {out['site_area_m2']:,.0f} ㎡，邊界周長 {out['boundary_length_m']:,.1f} m")
    print()
    print("=== 基地邊界逐段介面（由基地向外判讀）===")
    print(f"  {'方位':<6}{'介面':<10}{'分區':<20}{'長度m':>9}{'佔周長':>8}{'路寬m':>8}")
    tot = out["boundary_length_m"]
    for m in sorted(out["frontages"], key=lambda x: -x["length_m"]):
        w = f"{m['road_width_m']:.1f}" if m["road_width_m"] else "—"
        print(
            f"  {m['方位']:<6}{m['kind']:<10}{str(m['zone'])[:20]:<20}{m['length_m']:>9.1f}"
            f"{m['length_m']/tot:>8.1%}{w:>8}"
        )
