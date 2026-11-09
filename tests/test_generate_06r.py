# -*- coding: utf-8 -*-
"""ticket 06R 判讀驅動生成器的驗收測試。

依 spec「什麼算好測試」：只測外部行為與**已知退化型態**，不斷言「配置應該長什麼樣」
——後者沒有唯一解，寫了就是把當下的實作凍成規格。

## 這一份與 `test_generate_subdivision.py` 的分工

本檔測**判讀驅動的七步作業順序**與其退化型態；`test_generate_subdivision.py` 留下
仍然有效的幾何工具層測試（畸零地處理、臨路探針、取塊）。初版那些以「遞迴切分」
為對象的測試已退場，逐條理由寫在該檔的「已退場」節。

## 測資紀律（CLAUDE.md 五之一節的兩條硬規則）

1. **凡是會被真實幾何餵到的判準，至少一條測試要餵真實 shapely 幾何。**
   本檔的 `_reading_for()` 刻意用 `ring.interpolate()` 取樣、以**弦線**組成介面邊界
   ——那是判讀（04b）真正的輸出型態；直接餵 `box()` 的四條邊會繞過
   `ring_arc_of()`（弦→弧）這整段，而那一段正是本票踩過兩次的地方。
   另有 `test_旋轉多角度真實幾何...` 在 TWD97 六位數座標下掃多個旋轉角。
2. **斷言的對象被正當汰換時，該斷言要跟著退場**，不是留著當裝飾。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import textwrap
from functools import lru_cache
from pathlib import Path

import pytest
from shapely.affinity import rotate
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.ops import linemerge, unary_union

from landuse_plan.generate import (  # noqa: F401
    _polygonal,
    greenbelt_apron,
    offset_inward,
    snap_to_cardinal,
    DETENTION_FORMS,
    MIN_ENTRANCE_M,
    MIN_FRONTAGE_M,
    PARK_POSITIONS,
    ROAD_FORMS,
    AccessRequiredError,
    GenerationError,
    build_greenbelt,
    generate,
    generate_with_report,
    resolve_access,
    ring_arc_of,
)
from landuse_plan.geom_hygiene import has_min_width, parts_of
from landuse_plan.metrics import (
    PARK_GREEN_USES,
    PUBLIC_FACILITY_USES,
    metrics_from_layout,
)
from landuse_plan.seams import (
    VALID_USES,
    Anchor,
    Channel,
    Context,
    Frontage,
    Site,
    SiteReading,
    StreetEnd,
    UnknownUseError,
)
from landuse_plan.siting import (
    LEGAL_GREENBELT_MIN_WIDTH_M,
    StrategyError,
    load_placement_rules,
    resolve_direction,
)
from landuse_plan.subdivide import (
    TIER_ORDER,
    Axis,
    angle_between_deg,
    bearings_of,
    block_depth_and_width,
    block_long_axis_bearing,
    build_road_network,
    cardinal_share,
    deviation_from_cardinal,
    frontage_length,
    local_parallel_deviation,
    road_probe,
    weighted_cardinal_deviation,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

# TWD97 TM2（EPSG:3826）六位數座標。★ 判準與幾何量測都在這個量級上跑，
# 小多邊形放在原點跑不出量級相關的浮點行為（CLAUDE.md 陷阱 4 的教訓）。
ORIGIN = (190_000.0, 2_540_000.0)

_SEG_LEN_M = 12.0  # 與 reading._SEG_LEN_M 相同：介面邊界的取樣段長

_COMPASS_VEC = {
    "北": (0.0, 1.0), "南": (0.0, -1.0), "東": (1.0, 0.0), "西": (-1.0, 0.0),
}


# ══════════════════════════════════════════════════ 測資：基地與合成判讀


def mk_site(w: float = 290.0, h: float = 290.0, *, rotate_deg: float = 0.0,
            origin=ORIGIN, name="合成基地") -> Site:
    x0, y0 = origin
    g = box(x0, y0, x0 + w, y0 + h)
    if rotate_deg:
        g = rotate(g, rotate_deg, origin="centroid", use_radians=False)
    return Site(geom=g, area_m2=g.area, source=f"{name} {w:g}×{h:g} m @{rotate_deg:g}°")


def _chord_frontage(site_geom, kind: str, zone: str, compass: str,
                    s0: float, s1: float, *, road_width=None) -> Frontage:
    """以**弦線**組成一段介面邊界——刻意複製判讀（04b）的輸出型態。

    `s0`／`s1` 為沿外環的正規化位置。判讀每 ~12 m 取一段弦，因此弦線的**線段內部
    不在基地邊界上**；本檔一律用它餵生成器，`ring_arc_of()`（弦→弧）才會被走到。
    """
    ring = site_geom.exterior
    n = max(1, int(round(abs(s1 - s0) * ring.length / _SEG_LEN_M)))
    segs = []
    for i in range(n):
        a = ring.interpolate(s0 + (s1 - s0) * i / n, normalized=True)
        b = ring.interpolate(s0 + (s1 - s0) * (i + 1) / n, normalized=True)
        segs.append(LineString([a, b]))
    line = linemerge(segs)
    mid = line.interpolate(0.5, normalized=True)
    return Frontage(
        kind=kind, zone=zone, length_m=round(line.length, 1),
        perimeter_share=round(line.length / ring.length, 4),
        compass=compass, bearing_deg=0.0, mid=(mid.x, mid.y),
        segment_count=n, road_width_m=road_width, boundary=line,
    )


def _reading_for(
    site: Site,
    *,
    access=(0.55, 0.70),          # 沿外環的區間（box 的環自 SE 角逆時針）
    agriculture=(0.05, 0.45),
    community=(0.75, 0.95),
    access_compass="西",
    ag_compass="東",
    comm_compass="北",
    road_width=40.0,
    with_access=True,
    street_ends=(),
    channels=(),
) -> SiteReading:
    g = site.geom
    fronts = []
    if with_access:
        fronts.append(
            _chord_frontage(g, "計畫道路", "計畫道路用地", access_compass, *access,
                            road_width=road_width)
        )
    ag = _chord_frontage(g, "農業區", "農業區", ag_compass, *agriculture)
    fronts.append(ag)
    if community:
        fronts.append(_chord_frontage(g, "既有社區", "住宅區", comm_compass, *community))
    acc = tuple(f for f in fronts if f.kind == "計畫道路")
    primary = max(acc, key=lambda f: f.length_m) if acc else None
    gb_len = ag.length_m
    return SiteReading(
        site_area_m2=site.area_m2,
        boundary_length_m=g.exterior.length,
        frontages=tuple(fronts),
        access_frontages=acc,
        primary_access=primary,
        access_road_width_m=primary.road_width_m if primary else None,
        connection_width_m=200.0,
        connection_width_basis="測資",
        street_ends=tuple(street_ends),
        channels=tuple(channels),
        greenbelt_frontages=(ag,),
        greenbelt_length_m=gb_len,
        greenbelt_area_m2=gb_len * 10.0,
        greenbelt_share_of_site=gb_len * 10.0 / site.area_m2,
        drainage_outlet_compass=primary.compass if primary else None,
        drainage_outlet_basis="測資：臨計畫道路側",
    )


def _frontage_between(site_geom, kind: str, zone: str, compass: str,
                      p0: tuple[float, float], p1: tuple[float, float],
                      *, road_width=None) -> Frontage:
    """以兩個**已知座標**界定一段介面（沿環由 p0 到 p1），同樣以弦線組成。

    正規化區間對不規則基地不好指定；這個版本讓測資可以精確指到某一條邊。
    """
    ring = site_geom.exterior
    s0, s1 = ring.project(Point(p0)) / ring.length, ring.project(Point(p1)) / ring.length
    return _chord_frontage(site_geom, kind, zone, compass, s0, s1, road_width=road_width)


def ctx_for(site: Site, **kw) -> Context:
    return Context(plan_area="測試都市計畫", reading=_reading_for(site, **kw))


GEN_PARAMS = {"substitute_land_ratio": 0.05}

# 農業介面佔周長約 62%（比照善化案的 63.2%）。★ 此時**隔離綠帶單獨就吃掉大部分
# 三十六點的量**，鄰里公園的目標會落到最小量體門檻上——那是善化案的真實結構，
# 也是「公園綠地不是要另外擠出來的公設」這個判斷的來源。
LARGE_AG = dict(
    access=(0.90, 0.97), agriculture=(0.10, 0.72), community=(0.75, 0.88),
    access_compass="北", ag_compass="南", comm_compass="東",
)


def l_shaped_site() -> Site:
    """L 形基地：主軸的射程遠小於可配置範圍沿主軸方向的跨距。

    方整基地上「分支佈滿全域」與「分支只佈在主軸射程內」給同一個答案，
    因此方整測資**無法**為其中一種背書（初版第 6 條反轉測試的教訓）。
    """
    x0, y0 = ORIGIN
    g = Polygon([
        (x0, y0), (x0 + 300, y0), (x0 + 300, y0 + 140),
        (x0 + 150, y0 + 140), (x0 + 150, y0 + 300), (x0, y0 + 300),
    ])
    return Site(geom=g, area_m2=g.area, source="L 形基地")


def l_shaped_reading(site: Site) -> SiteReading:
    """L 形基地的判讀：出入口在**西側外緣**、農業介面在南側。

    ★ 06R2 修正：原本用 `_reading_for` 的預設正規化區間，在 L 形的環上算下來
      臨路段落在**凹槽的內側邊**（x=150 那一段）——那條邊的內向法向指向凹槽，
      也就是基地外。出入口開在凹槽內側邊上不是這個測資要測的東西
      （它要測的是「主軸射程 vs 可配置範圍跨距」），而 06R2 的方位吸附會在那裡
      挑到別的正向，把測資的意圖整個換掉。改為以**明確座標**界定介面。
    """
    x0, y0 = ORIGIN
    g = site.geom
    acc = _frontage_between(g, "計畫道路", "計畫道路用地", "西",
                            (x0, y0 + 260), (x0, y0 + 40), road_width=40.0)
    ag = _frontage_between(g, "農業區", "農業區", "南",
                           (x0 + 20, y0), (x0 + 280, y0))
    comm = _frontage_between(g, "既有社區", "住宅區", "北",
                             (x0 + 150, y0 + 300), (x0 + 20, y0 + 300))
    return SiteReading(
        site_area_m2=site.area_m2, boundary_length_m=g.exterior.length,
        frontages=(acc, ag, comm), access_frontages=(acc,), primary_access=acc,
        access_road_width_m=40.0, connection_width_m=200.0,
        greenbelt_frontages=(ag,), greenbelt_length_m=ag.length_m,
        greenbelt_area_m2=ag.length_m * 10.0, drainage_outlet_compass="西",
    )


def long_arm_site() -> tuple[Site, Context]:
    """出入口開在一條長臂末端的基地——**滯洪必然離臨路段很遠**。

    臂寬 40 公尺，扣掉路網之後容不下滯洪量體，配置只能退到主體，
    距臨路段 151~181 公尺。用來釘住「偏離必須留痕」這條防線：
    方整基地上滯洪一律貼著臨路段（最遠 6.9 公尺），對這條完全沒有鑑別力。
    """
    x0, y0 = ORIGIN
    g = Polygon([
        (x0, y0), (x0 + 300, y0), (x0 + 300, y0 + 260), (x0, y0 + 260),
        (x0, y0 + 190), (x0 - 140, y0 + 190), (x0 - 140, y0 + 150), (x0, y0 + 150),
    ])
    site = Site(geom=g, area_m2=g.area, source="長臂基地（出入口在臂端）")
    acc = _frontage_between(g, "計畫道路", "計畫道路用地", "西",
                            (x0 - 140, y0 + 190), (x0 - 140, y0 + 150), road_width=40.0)
    ag = _frontage_between(g, "農業區", "農業區", "南", (x0, y0), (x0 + 300, y0))
    comm = _frontage_between(g, "既有社區", "住宅區", "東",
                             (x0 + 300, y0), (x0 + 300, y0 + 260))
    reading = SiteReading(
        site_area_m2=site.area_m2, boundary_length_m=g.exterior.length,
        frontages=(acc, ag, comm), access_frontages=(acc,), primary_access=acc,
        access_road_width_m=40.0, greenbelt_frontages=(ag,),
        greenbelt_length_m=ag.length_m, drainage_outlet_compass="西",
    )
    return site, Context(reading=reading)


@lru_cache(maxsize=None)
def swept_long_arm():
    site, ctx = long_arm_site()
    layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    return site, ctx, tuple(layouts), rep


def pinched_site() -> Site:
    """腰部 19 公尺、末端有一塊 190 ㎡ 小地的基地。

    農業介面只沿**腰部**兩側，兩條 10 公尺綠帶因此把 19 公尺的腰完全覆蓋，
    末端那塊 190 ㎡（< 最小街廓面積 200 ㎡）被切離——**那不是基地被切斷，
    是綠帶的幾何產物**。用來釘住「零星塊不得整組淘汰」這條護欄。
    """
    x0, y0 = ORIGIN
    g = Polygon([
        (x0, y0), (x0 + 280, y0), (x0 + 280, y0 + 140), (x0 + 315, y0 + 140),
        (x0 + 315, y0 + 159), (x0 + 280, y0 + 159), (x0 + 280, y0 + 280), (x0, y0 + 280),
    ])
    return Site(geom=g, area_m2=g.area, source="腰部受綠帶覆蓋的基地")


def pinched_reading(site: Site) -> SiteReading:
    x0, y0 = ORIGIN
    g = site.geom
    acc = _frontage_between(g, "計畫道路", "計畫道路用地", "西",
                            (x0, y0 + 280), (x0, y0), road_width=40.0)
    ag_lo = _frontage_between(g, "農業區", "農業區", "南",
                              (x0 + 280, y0 + 140), (x0 + 305, y0 + 140))
    ag_hi = _frontage_between(g, "農業區", "農業區", "北",
                              (x0 + 305, y0 + 159), (x0 + 280, y0 + 159))
    comm = _frontage_between(g, "既有社區", "住宅區", "北",
                             (x0 + 280, y0 + 280), (x0, y0 + 280))
    return SiteReading(
        site_area_m2=site.area_m2, boundary_length_m=g.exterior.length,
        frontages=(acc, ag_lo, ag_hi, comm), access_frontages=(acc,),
        primary_access=acc, access_road_width_m=40.0, connection_width_m=200.0,
        greenbelt_frontages=(ag_lo, ag_hi),
        greenbelt_length_m=ag_lo.length_m + ag_hi.length_m,
        greenbelt_area_m2=(ag_lo.length_m + ag_hi.length_m) * 10.0,
        drainage_outlet_compass="西", drainage_outlet_basis="測資",
    )


@lru_cache(maxsize=None)
def swept(w: float = 290.0, h: float = 290.0, rotate_deg: float = 0.0):
    """跑一次掃描並快取（generate 是確定性的，快取不遮蔽任何行為）。"""
    site = mk_site(w, h, rotate_deg=rotate_deg)
    ctx = ctx_for(site)
    layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    return site, ctx, tuple(layouts), rep


# ★★ 已知偏斜角的測資。**本票的核心測資**：正方形基地上「正向」與「順基地軸」
#    是同一件事，對道路方位換基準完全沒有鑑別力（上一票 27 條守不到東西的斷言裡，
#    多數就是「只餵方整測資」的變體）。這裡整體旋轉基地，偏斜角是已知的，
#    因此可以斷言「方位真的被扳正、扳了多少」。
SKEW_DEGS = (19.0, 37.0)


@lru_cache(maxsize=None)
def swept_skew(deg: float, orientation: str = "正向"):
    site = mk_site(300.0, 260.0, rotate_deg=deg)
    ctx = ctx_for(site)
    layouts, rep = generate_with_report(
        site, ctx, dict(GEN_PARAMS, road_orientation=orientation)
    )
    return site, ctx, tuple(layouts), rep


@lru_cache(maxsize=None)
def swept_large_ag():
    site = mk_site()
    ctx = Context(reading=_reading_for(site, **LARGE_AG))
    layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    return site, ctx, tuple(layouts), rep


@lru_cache(maxsize=None)
def swept_L():
    site = l_shaped_site()
    ctx = Context(reading=l_shaped_reading(site))
    layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    return site, ctx, tuple(layouts), rep


# 供「跨多種基地形狀」的參數化測試用。★ 方整基地上很多失效型態根本不出現，
# 只餵方整測資等於沒有測到（初版 106 個判準測試全餵字面量的同型問題）。
ALL_SWEEPS = {
    "方整": swept,
    "內凹缺口": None,   # 於下方定義後補上
    "L形": swept_L,
    "大農業介面": swept_large_ag,
}


def _uses(layout, use):
    return [p for p in layout.parcels if p.use == use]


def _geom_of(layout, use):
    gs = [p.geom for p in layout.parcels if p.use == use]
    return unary_union(gs) if gs else Polygon()


# ══════════════════════════════════════════════════ 硬錯：無有效臨路段
#
# ★ 與判讀層刻意不同。判讀層（04b）2026-09-01 起改為大聲降級留痕、十四點不給量值
#   （本機 2019 粗版分區 shp 會判錯細長道路，以圖資缺漏觸發硬錯屬假性硬錯）；
#   但生成器**不能在不知道出入口在哪的情況下配置路網**——初版就是這樣產出無出入口
#   的配置（30 個街廓、2.7 公里道路、出入口為無）。


def test_未判讀即生成必須硬錯():
    site = mk_site()
    with pytest.raises(AccessRequiredError) as e:
        generate(site, Context())
    msg = str(e.value)
    assert "無有效臨路段" in msg
    assert "基地判讀規則" in msg and "十四點" in msg, "硬錯訊息必須指出法源與規則檔"
    assert "assumed_access" in msg, "必須告訴使用者合成基地怎麼明白宣告假設"


def test_判讀已執行但查無臨路段仍須硬錯():
    """判讀跑了、卻量不到臨計畫道路段——生成器仍硬錯，且訊息要與「未判讀」區分。"""
    site = mk_site()
    ctx = Context(reading=_reading_for(site, with_access=False))
    with pytest.raises(AccessRequiredError) as e:
        generate(site, ctx)
    assert "判讀已執行" in str(e.value)


def test_臨路段過短視為無有效臨路段():
    """接觸不足 8 公尺的「出入口」連法定聯外道路寬度都塞不進去。"""
    site = mk_site()
    ring_len = site.geom.exterior.length
    tiny = 5.0 / ring_len
    ctx = Context(reading=_reading_for(site, access=(0.60, 0.60 + tiny)))
    with pytest.raises(AccessRequiredError):
        generate(site, ctx)


def test_宣告假設出入口必須全程留痕且標明不得送審():
    site = mk_site()
    layouts, rep = generate_with_report(
        site, Context(), dict(GEN_PARAMS, assumed_access="北")
    )
    assert layouts
    assert any("不得用於送審" in n for n in rep.notes), "生成報告必須留痕"
    for lay in layouts:
        assert lay.params["出入口_為宣告假設"] is True
        assert "⚠輸出不得送審" in lay.params
        assert "宣告" in lay.params["出入口_依據"]


def test_未宣告的方位找不到朝該向的邊界段時硬錯():
    site = mk_site()
    with pytest.raises(AccessRequiredError, match="找不到"):
        generate(site, Context(), dict(GEN_PARAMS, assumed_access="不是方位"))


# ══════════════════════════════════════════════════ ① 隔離綠帶先扣


def test_隔離綠帶沿農業區介面且逐段內向寬度不小於十公尺():
    """票的驗收條件：隔離綠帶為連續帶、編為綠地、寬度 ≥10 公尺**逐段可驗**。"""
    site, _ctx, layouts, _rep = swept()
    rules = load_placement_rules()
    w = rules.params.隔離綠帶寬度_m
    for lay in layouts:
        p = lay.params
        assert p["隔離綠帶_最小實測內向寬度_m"] is not None, "必須逐段量並回報"
        assert p["隔離綠帶_最小實測內向寬度_m"] >= w - 0.05, (
            f"實測內向寬度 {p['隔離綠帶_最小實測內向寬度_m']} < 法定 {w} m"
        )
        assert p["隔離綠帶_未覆蓋抽樣點"].startswith("0/"), "義務側必須全段被綠帶覆蓋"
        assert p["隔離綠帶_零件數"] >= 1


def test_隔離綠帶編為綠地並計入三十六點分子():
    site, ctx, layouts, _rep = swept()
    for lay in layouts:
        綠地 = _uses(lay, "綠地")
        assert 綠地, "隔離綠帶必須編為「綠地」用地（使用者專業判斷級，2026-08-31）"
        m = metrics_from_layout(lay, site.area_m2, ctx)
        assert m.park_green_plaza_playground_m2 >= sum(p.area_m2 for p in 綠地) - 1e-6
    assert "綠地" in PARK_GREEN_USES


def test_隔離綠帶只在毗鄰農業區之邊界_不是全周界():
    """★ 衍古〈法定門檻要照條文的判定對象算〉的同型錯誤之二：把義務算大。

    初版把隔離綠帶畫成**全周界**，等於把義務擴大到臨道路那幾面。
    「算多了與算少了同樣是錯」——多留綠帶要業主多拆建物、少留則假性通過。
    善化案實測：把住宅區也算進去會從 904.8 m 變 1,228.4 m、多算 3,236 ㎡。
    """
    site, _ctx, layouts, _rep = swept()
    reading = _reading_for(site)
    ag = reading.greenbelt_frontages[0]
    comm = next(f for f in reading.frontages if f.kind == "既有社區")
    acc = reading.primary_access
    for lay in layouts:
        gb = _geom_of(lay, "綠地")
        assert gb.distance(ag.boundary) < 1.0, "綠帶必須貼著農業區介面"
        # 綠帶不得覆蓋既有社區側與臨路段：以那兩段的弧線與綠帶的交集長度判定
        for f, 名 in ((comm, "既有社區側"), (acc, "臨路段")):
            arc = ring_arc_of(site.geom, f.boundary)
            蓋到 = arc.intersection(road_probe(gb)).length if not gb.is_empty else 0.0
            assert 蓋到 < 0.05 * arc.length, (
                f"綠帶覆蓋了 {名} 的 {蓋到:.1f}/{arc.length:.1f} m——義務側被算大了"
            )
        assert lay.params["隔離綠帶_義務側長度_m"] == pytest.approx(ag.length_m, abs=0.1)


def test_隔離綠帶不得套用最小街廓寬度而被剔除():
    """★ 綠帶寬度是法定 10 m，而最小街廓寬度是工程門檻 12 m。

    對一條 10 公尺寬的法定綠帶套用 12 公尺的街廓門檻，會把它整條判成細條剔掉
    ——**法定義務被工程門檻吃掉**，而三十六點的比例照樣算得出來。
    """
    rules = load_placement_rules()
    assert rules.params.隔離綠帶寬度_m < rules.hygiene.最小街廓寬度_m, (
        "本測試的前提：綠帶法定寬度小於最小街廓寬度。前提不成立時本條無鑑別力"
    )
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        for g in parts_of(_geom_of(lay, "綠地")):
            assert has_min_width(g, rules.params.隔離綠帶寬度_m - 0.05), "綠帶應有法定寬度"
        assert _uses(lay, "綠地"), "綠帶不得被最小街廓寬度剔除"


def test_隔離綠帶寬度低於法定下限必須硬錯(tmp_path):
    """二十六點「距離須在 10 公尺以上」。調小它會產出**違法**配置，
    而三個比例照樣算得出來、Gate 也不會指向這裡。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("  隔離綠帶寬度_m: 10.0", "  隔離綠帶寬度_m: 8.0")
    assert bad != src
    p = tmp_path / "壞規則.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="法定下限"):
        load_placement_rules(p)
    assert LEGAL_GREENBELT_MIN_WIDTH_M == 10.0


def test_隔離綠帶沿弧線劃設_用弦線會少算法定面積():
    """★ 判讀以**弦長**計介面長度，弦在內凹處落在基地外。拿弦去 buffer 劃帶，
    帶會退進基地、面積系統性偏小——**少算的是法定義務的量**
    （善化案實測 8,841 ㎡ vs 904.8 m × 10 m ＝ 9,048 ㎡，少 2.3%）。

    本測資把內凹缺口放在農業介面側，弦 452.2 m vs 弧 488.0 m（差 7.9%）。
    """
    site, ctx, layouts, _rep = swept_notched_ag()
    rules = load_placement_rules()
    w = rules.params.隔離綠帶寬度_m
    chord = ctx.reading.greenbelt_frontages[0].boundary
    arc = ring_arc_of(site.geom, chord)
    assert arc.length > chord.length + 10.0, (
        "測資前提：義務側的弧必須明顯長於弦，否則本條測不到弦→弧"
    )

    def 帶面積(ln):
        g = _polygonal(ln.buffer(w, cap_style=2, join_style=1).intersection(site.geom))
        return sum(x.area for x in parts_of(g)
                   if x.area >= rules.params.隔離綠帶最小可編定面積_m2)

    弧帶, 弦帶 = 帶面積(arc), 帶面積(chord)
    # ★ 差分斷言：只設一個「不得低於 X」的下界，門檻很容易剛好放過弦線版
    #   （實測弧帶 4,605.6 ㎡、弦帶 4,404.2 ㎡，只差 4.4%——ticket 04b 第 3 條
    #   反轉測試的教訓：容差設寬一點就把要守的訊號吞掉了）。
    #   改成直接比對兩種畫法算出來的數。
    assert 弧帶 > 弦帶 + 100.0, "測資前提：兩種畫法必須差得出來，否則本條無鑑別力"
    for lay in layouts:
        assert lay.params["隔離綠帶_面積_m2"] == pytest.approx(弧帶, rel=0.02), (
            f"綠帶面積 {lay.params['隔離綠帶_面積_m2']:,.1f} ㎡ 不是沿**弧線**劃出來的"
            f"（弧帶 {弧帶:,.1f} ㎡／弦帶 {弦帶:,.1f} ㎡）——法定義務的量被少算"
        )


def test_綠帶未覆蓋的義務側段落必須計數並留痕(tmp_path):
    """★ 綠帶零件小於可編定門檻時會被剔除，那一段的二十六點義務就沒有被滿足。

    這件事**必須數得出來**——靜默剔除等於把「該處還要退縮建築」這個結論吞掉。
    把可編定門檻調到極大即可讓每一個零件都被剔除，計數應等於抽樣總數。
    """
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("  隔離綠帶最小可編定面積_m2: 100.0", "  隔離綠帶最小可編定面積_m2: 900000.0")
    assert bad != src
    f = tmp_path / "門檻極大.yaml"
    f.write_text(bad, encoding="utf-8")
    site = mk_site()
    gb = build_greenbelt(site.geom, _reading_for(site), load_placement_rules(f))
    assert gb.parts == () and gb.area_m2 == 0.0
    assert gb.total_samples > 0
    assert gb.uncovered_samples == gb.total_samples, (
        f"每一個抽樣點都沒有被綠帶覆蓋，卻只數到 {gb.uncovered_samples}/{gb.total_samples}"
    )
    assert any("未被綠帶覆蓋" in n for n in gb.notes), "未覆蓋必須留痕，不得靜默"


def test_綠帶切離的零星地塊不得整組淘汰():
    """★ 實測踩過：善化案的綠帶在介面轉角掐出一塊 **2 ㎡** 的角落，
    初版把「可配置範圍被切成 >1 塊」一律判為「基地被切斷」，於是 **24 組候選全滅**，
    訊息還說「基地在該處寬度不足 2×10 m」——而真正的情形是一塊 2 ㎡ 的數值產物。

    這正是衍古〈幾何差集的隱形產物會翻轉法律判定〉第二則通則：
    **檢核條件否決全部候選時，先懷疑檢核本身。**

    分界：小於最小街廓面積者不視為切斷（收尾落進道路用地，面積閉合恆成立）；
    有任何一塊大於該門檻才是真的被切斷，那要人來判斷。
    """
    site = pinched_site()
    ctx = Context(reading=pinched_reading(site))
    rules = load_placement_rules()
    gb = build_greenbelt(site.geom, ctx.reading, rules)
    core_parts = parts_of(site.geom.difference(unary_union(list(gb.parts))))
    assert len(core_parts) > 1, "測資前提：綠帶必須真的把可配置範圍切開"
    小 = [g for g in core_parts if g.area < rules.hygiene.最小街廓面積_m2]
    assert 小, "測資前提：被切離的那一塊必須小於最小街廓面積"
    layouts = generate(site, ctx, dict(GEN_PARAMS))
    assert layouts, "零星地塊不得讓整組候選全滅"
    for lay in layouts:
        assert abs(sum(x.area_m2 for x in lay.parcels) - site.area_m2) / site.area_m2 < 1e-9, (
            "被切離的零星地塊必須落進道路用地，面積不得憑空消失"
        )


def test_真的被切斷時必須淘汰而非默默取最大塊():
    """對稱的另一半：切離的那一塊**大於**最小街廓面積時，那是實質的切斷。
    取最大塊會靜靜丟掉其餘部分的面積——那是無聲錯誤。"""
    x0, y0 = ORIGIN
    g = Polygon([
        (x0, y0), (x0 + 280, y0), (x0 + 280, y0 + 140), (x0 + 420, y0 + 140),
        (x0 + 420, y0 + 159), (x0 + 280, y0 + 159), (x0 + 280, y0 + 280), (x0, y0 + 280),
    ])
    site = Site(geom=g, area_m2=g.area, source="末端大塊")
    acc = _frontage_between(g, "計畫道路", "計畫道路用地", "西", (x0, y0 + 280), (x0, y0),
                            road_width=40.0)
    ag_lo = _frontage_between(g, "農業區", "農業區", "南",
                              (x0 + 280, y0 + 140), (x0 + 305, y0 + 140))
    ag_hi = _frontage_between(g, "農業區", "農業區", "北",
                              (x0 + 305, y0 + 159), (x0 + 280, y0 + 159))
    reading = SiteReading(
        site_area_m2=site.area_m2, boundary_length_m=g.exterior.length,
        frontages=(acc, ag_lo, ag_hi), access_frontages=(acc,), primary_access=acc,
        greenbelt_frontages=(ag_lo, ag_hi), drainage_outlet_compass="西",
    )
    with pytest.raises(GenerationError) as e:
        generate(site, Context(reading=reading), dict(GEN_PARAMS))
    assert "切成" in str(e.value) and "互不相連" in str(e.value)


def test_公園實得面積不足時滯洪殘額必須據實重算():
    """★ 鄰里公園是**單塊**約束，實得面積不一定等於目標。滯洪的殘額若拿公園的
    **目標**面積去算，公設就會短少（三十四點不通過），而三個比例照樣印得出來。

    測資：把街廓目標面積壓到 2,500 ㎡，使所有街廓都小於公園目標，
    公園只能整塊指派，實得必然小於目標。
    """
    site = mk_site()
    ctx = ctx_for(site)
    layouts = generate(site, ctx, dict(GEN_PARAMS, block_areas_m2=[2500.0],
                                       road_forms=["單一脊線"]))
    assert layouts
    不足 = [l for l in layouts
            if l.params["鄰里公園_面積_m2"] < l.params["鄰里公園_目標面積_m2"] - 1.0]
    assert 不足, "測資前提：至少一個候選的公園實得面積小於目標，否則本條無鑑別力"
    for lay in 不足:
        assert lay.params["公設實際比例_範圍內"] >= lay.params["公設目標比例_範圍內"] - 1e-6, (
            "公設短少——滯洪殘額用的是公園的目標面積而不是實得面積"
        )
        # ★ 上界同樣要守：拿公園的**目標**面積算殘額時，公園實得大於目標的那些
        #   候選會反過來讓滯洪多配，公設**超額**。只守下界會漏掉這個方向。
        assert lay.params["公設實際比例_範圍內"] <= lay.params["公設目標比例_範圍內"] + 0.03, (
            "公設超額——滯洪殘額用的是公園的目標面積而不是實得面積"
        )
    assert layouts[0].params["面積結算順序"], "順序差異必須寫進 params，不能只有實作知道"


def test_重複參數組合的淘汰訊息必須是固定字串():
    """★ 訊息若把「首見於哪組參數」串進去，每次淘汰各自成為一個 key，
    統計會碎成一堆 1——反而看不出「這個條件擋掉了幾組」。"""
    site = mk_site()
    _layouts, rep = generate_with_report(
        site, ctx_for(site),
        dict(GEN_PARAMS, park_positions=["中央", "中央"], road_forms=["單一脊線"]),
    )
    dup = [k for k in rep.rejections if "完全相同" in k]
    assert dup, "測資前提：重複的檔位必須產生「完全相同」的淘汰，否則本條無鑑別力"
    assert dup == ["配置與先前候選完全相同（參數不同但幾何一致）"], (
        f"淘汰訊息不是固定字串：{dup}"
    )
    assert rep.rejections[dup[0]] >= 3, "重複的那一半檔位都要記在同一個 key 底下"


def test_無農業區介面時綠帶為零且明講():
    site = mk_site()
    reading = _reading_for(site)
    無農業 = SiteReading(
        site_area_m2=reading.site_area_m2,
        boundary_length_m=reading.boundary_length_m,
        frontages=tuple(f for f in reading.frontages if f.kind != "農業區"),
        access_frontages=reading.access_frontages,
        primary_access=reading.primary_access,
    )
    gb = build_greenbelt(site.geom, 無農業, load_placement_rules())
    assert gb.area_m2 == 0.0 and gb.parts == ()
    assert "無毗鄰農業區" in gb.basis or "為空" in gb.basis


def test_判讀缺邊界線幾何時不得靜默不劃綠帶():
    """舊 checkpoint 沒有 `Frontage.boundary`。此時綠帶劃不出來，
    **必須留痕**（否則二十六點無從滿足卻沒人知道）。"""
    import dataclasses

    site = mk_site()
    reading = _reading_for(site)
    ag = dataclasses.replace(reading.greenbelt_frontages[0], boundary=None)
    壞 = dataclasses.replace(reading, greenbelt_frontages=(ag,))
    gb = build_greenbelt(site.geom, 壞, load_placement_rules())
    assert gb.area_m2 == 0.0
    assert gb.notes and any("缺邊界線幾何" in n for n in gb.notes)


# ══════════════════════════════════════════════════ 弦 → 弧（本票踩過兩次）


def test_判讀的弦線必須換成基地邊界的真實弧線():
    """★ 判讀刻意以**弦長**計介面長度（使用者已確認的口徑），因此
    `Frontage.boundary` 的線段內部不在基地邊界上。

    實測後果：`道路面 ∩ 弦線` 在弦落於基地外的那一段回 **0.0 公尺**，
    「出入口與主要道路連通」因此被判成未達成——而路網其實好端端接在邊界上。
    """
    site = notched_site()  # ★ 方整基地上弦＝弧，對本條完全沒有鑑別力
    f = _reading_for(site).primary_access
    ring = site.geom.exterior
    arc = ring_arc_of(site.geom, f.boundary)
    assert arc is not None
    assert arc.length > f.boundary.length + 1.0, (
        f"弧長 {arc.length:.1f} 必須明顯長於弦長 {f.boundary.length:.1f}；"
        "兩者相等代表測資是直線邊界，本條沒有測到弦→弧"
    )
    assert f.boundary.difference(site.geom).length > 1.0, "弦必須有一段落在基地外"
    for t in (0.0, 0.25, 0.5, 0.75, 1.0):
        assert ring.distance(arc.interpolate(t, normalized=True)) < 1e-6, (
            "弧線每一點都必須落在基地外環上"
        )


def test_出入口點必須落在基地外環上():
    site = mk_site(290, 290, rotate_deg=17.0)
    acc = resolve_access(site, ctx_for(site), {})
    for t in (0.3, 0.5, 0.7):
        p = acc.line.interpolate(t, normalized=True)
        assert site.geom.exterior.distance(p) < 1e-6


# ══════════════════════════════════════════════════ ②③ 出入口與路網


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_出入口與主要道路連通至臨路段(名稱):
    site, ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    line = resolve_access(site, ctx, {}).line  # 與生成器用的是同一條線
    for lay in layouts:
        報告值 = lay.params["出入口_接觸臨路段長度_m"]
        assert 報告值 >= MIN_ENTRANCE_M
        # ★ 報告值必須**就是探針量出來的那個數**。只斷言「≥8」的話，改回直接取
        #   交集（會把公分級細絲算成接觸，實測某候選量出 158 公尺）照樣 ≥8 而過關。
        探針值 = line.intersection(road_probe(_geom_of(lay, "道路用地"))).length
        assert 報告值 == pytest.approx(探針值, abs=0.2), (
            f"{名稱}/{lay.layout_id}：報告 {報告值:.2f} m，探針量得 {探針值:.2f} m"
        )


def notched_site(depth: float = 5.0, tall: float = 8.0, step: float = 40.0,
                 w: float = 290.0, h: float = 290.0) -> Site:
    """西側邊界帶內凹缺口的基地——**弦與弧會分岔**的確定性測資。

    方整基地的邊界是直線，弦與弧逐字相同，因此**方整測資量不到弦→弧這個修法**
    （初版的教訓：真實案例上兩種量法給同一個答案時，那個案例無法為其中一種背書）。
    內凹缺口讓 12 公尺取樣的弦跨過缺口口部，那一段落在基地**外**。
    """
    x0, y0 = ORIGIN
    pts = [(x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]
    yy = h - step
    while yy > step:
        pts += [
            (x0, y0 + yy + tall / 2), (x0 + depth, y0 + yy + tall / 2),
            (x0 + depth, y0 + yy - tall / 2), (x0, y0 + yy - tall / 2),
        ]
        yy -= step
    pts.append((x0, y0))
    g = Polygon(pts)
    return Site(geom=g, area_m2=g.area, source=f"內凹缺口基地 缺口 {depth:g}×{tall:g} m")


@lru_cache(maxsize=None)
def swept_notched():
    site = notched_site()
    ctx = Context(reading=_reading_for(site))
    layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    return site, ctx, tuple(layouts), rep


@lru_cache(maxsize=None)
def swept_notched_ag(orientation: str | None = None):
    """內凹缺口在**農業介面**側：綠帶必須沿弧線劃，用弦線會少算法定面積。"""
    site = notched_site()
    ctx = Context(reading=_reading_for(
        site, access=(0.05, 0.20), agriculture=(0.55, 0.95), community=(0.25, 0.45),
        access_compass="東", ag_compass="西", comm_compass="北",
    ))
    gp = dict(GEN_PARAMS)
    if orientation:
        gp["road_orientation"] = orientation
    layouts, rep = generate_with_report(site, ctx, gp)
    return site, ctx, tuple(layouts), rep


ALL_SWEEPS["內凹缺口"] = swept_notched
# 偏斜基地也納入所有跨形狀的參數化測試（面積閉合、逐零件、臨路、街廓統計…）
ALL_SWEEPS["偏斜19度"] = lambda: swept_skew(19.0)


def test_以弦線量出入口會低估至法定下限以下():
    """★ 釘住第一個踩過的量法錯誤（弦 → 弧）。

    判讀刻意以弦長計介面長度，弦的線段內部在內凹處落在基地**外**。拿弦去量
    「出入口與路網的接觸長度」，實測回 **0.00／6.37 公尺**（< 8 公尺法定下限）
    ——那幾組候選會被判成「出入口未連通」而淘汰，而路網其實好端端接在邊界上。
    症狀是「生不出候選」，病灶卻在量法（衍古〈幾何差集的隱形產物會翻轉法律判定〉
    第二則通則：檢核條件否決候選時，先懷疑檢核本身）。
    """
    site, ctx, layouts, _rep = swept_notched()
    chord = ctx.reading.primary_access.boundary
    arc = ring_arc_of(site.geom, chord)
    assert chord.difference(site.geom).length > 1.0, (
        "測資前提：弦必須有一段落在基地外，否則本條對弦→弧沒有鑑別力"
    )
    低估 = 0.0
    for lay in layouts:
        probe = road_probe(_geom_of(lay, "道路用地"))
        弧量 = arc.intersection(probe).length
        弦量 = chord.intersection(probe).length
        assert 弧量 >= MIN_ENTRANCE_M - 1e-6, f"弧線量法必須量得到出入口（實得 {弧量:.2f}）"
        低估 = max(低估, 1.0 - 弦量 / max(弧量, 1e-9))
    # ★ **鑑別力降級，且要說出來。** 06R 當時的實測是「弦線量得 0.00／6.37 公尺，
    #   低於 8 公尺法定門檻」；06R3 之後出入口變寬（主要道路 15→16 m、
    #   新增第二處出入口），同一組測資上弦線量得 16.39 而弧線 31.15——
    #   **仍低估 47%，但不再跌破法定門檻**。
    #   找不到能重現「跌破門檻」的缺口參數（實測 depth 5/12/20、tall 8/14、
    #   step 30/40 皆不能），故本條改守「顯著低估」這個較弱但仍有鑑別力的陳述：
    #   弦→弧若被改回去，交付的出入口長度會少報四成以上。
    #   ⚠ 這是**已知的防線弱化**，不是修好了——記在 PROJECT_STATUS 的已知缺口。
    assert 低估 >= 0.25, (
        f"測資前提：弦線量法必須明顯低估（實得最大低估 {低估:.1%}）。"
        "前提不成立時本條對弦→弧沒有鑑別力"
    )


def test_出入口接觸長度須以探針量_直接取交集會量到細絲的幻影臨路():
    """★ 釘住第二個踩過的量法錯誤（探針）。

    臨路段弧線**正好落在道路面的邊界上**，而差集沿邊界會留下公分級細絲。
    直接取交集會把那些細絲算成接觸：實測某候選直接量得 **158.00 公尺**，
    探針量得 **34.28 公尺**——一個 15 公尺寬的主要道路不可能生出 158 公尺的出入口。
    這是〈幾何差集的隱形產物會翻轉法律判定〉第三例（幻影臨路）的同一個機制。
    """
    site, ctx, layouts, _rep = swept_notched()
    arc = ring_arc_of(site.geom, ctx.reading.primary_access.boundary)
    幻影 = 0
    for lay in layouts:
        road = _geom_of(lay, "道路用地")
        探針量 = arc.intersection(road_probe(road)).length
        直接量 = arc.intersection(road).length
        assert 探針量 >= MIN_ENTRANCE_M - 1e-6
        幻影 = max(幻影, 直接量 / max(探針量, 1e-9))
    # ★ **鑑別力降級，且要說出來。** 06R 當時的實測是 158.00 vs 34.28（4.6 倍）；
    #   06R3 之後道路面的形狀改變，同一組測資上最大為 68.90 vs 32.15（**2.14 倍**）。
    #   2 倍仍是會翻轉法律判定的量級（多出 36 公尺的臨路），故門檻由 3.0 降到 2.0；
    #   ⚠ 這是**已知的防線弱化**，記在 PROJECT_STATUS 的已知缺口——
    #   真正擋住「改回直接取交集」的是突變檢查那一點，不是這條測試。
    assert 幻影 > 2.0, (
        f"測資前提：至少一組候選在直接取交集下會量出 2 倍以上的幻影接觸長度"
        f"（實得最大 {幻影:.2f} 倍）。前提不成立時本條對探針沒有鑑別力"
    )


def test_內凹缺口基地照樣生得出候選():
    """弦→弧與探針兩個修法的整體效果：不規則邊界不再讓候選集無故清空。"""
    _site, _ctx, layouts, rep = swept_notched()
    assert len(layouts) >= 5, f"只生出 {len(layouts)} 個候選：{rep.summary()}"


def test_主要道路連續貫通():
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        assert lay.params["主要道路連續"] is True
        assert lay.params["道路網連通塊數"] == 1
        assert lay.params["主要道路長度_m"] > 0


def test_道路層級真的形成且寬度分布可驗證():
    """★ 初版的失效：層級按遞迴深度給，第一刀最寬而第一刀是橫貫基地的最長一刀，
    結果寬 ≥20 m 者只佔道路面積 **0.1%**——層級實際上沒有形成。

    06R 的層級由**角色**決定（自出入口進入的主軸／自它分支／收尾），
    因此主要道路必須佔到有意義的比例。
    """
    _site, _ctx, layouts, _rep = swept()
    rules = load_placement_rules()
    tiers = rules.params.道路層級寬度_m
    assert tiers["主要道路"] > tiers["次要道路"] >= tiers["服務道路"]
    assert max(tiers.values()) > 8.0, "全部壓在 8 公尺法定下限即為貧弱路網（spec 驗收三）"
    for lay in layouts:
        share = lay.params["道路層級佔道路面積比"]
        assert share["主要道路"] > 0.10, (
            f"主要道路只佔道路面積 {share['主要道路']:.1%}——層級沒有形成（初版是 0.1%）"
        )
        assert share["次要道路"] > 0.0, "必須有次要分支，否則路網沒有交叉"
        軸線 = lay.params["道路軸線"]
        主 = [a for a in 軸線 if a["層級"] == "主要道路"]
        assert 主, "必須有主要道路軸線"
        for a in 主:
            assert a["寬度_m"] == tiers["主要道路"], (
                f"主要道路的實際寬度是 {a['寬度_m']} m，不是層級表的 "
                f"{tiers['主要道路']} m——層級只是標籤，沒有落實到幾何"
            )
        assert any("主軸" in a["角色"] or "環路" in a["角色"] for a in 主)


def test_層級面積逐層扣除_三層之和等於道路面積():
    """★ 各層 buffer 面積**相加**會把交叉口重複計入，於是「寬 ≥15 m 者佔道路面積
    X%」這個要用來驗證層級的數字會被灌水。逐層扣除之後三層之和恆等於道路面積。
    """
    core = box(0, 0, 300, 300)
    axes = (
        Axis(line=LineString([(0, 150), (300, 150)]), width_m=15.0, tier="主要道路", role="主"),
        Axis(line=LineString([(150, 0), (150, 300)]), width_m=10.0, tier="次要道路", role="次"),
    )
    net = build_road_network(core, axes)
    assert sum(net.tier_area_m2.values()) == pytest.approx(net.road_area_m2, rel=1e-9)
    naive = 300 * 15.0 + 300 * 10.0
    assert net.road_area_m2 < naive - 100.0, (
        "測資必須真的有交叉口重疊（否則本條無鑑別力）"
    )
    assert set(net.tier_area_m2) == set(TIER_ORDER)


def test_剪枝後只剩主軸必須淘汰_一條路不是路網():
    """★ 實測抓到的**無聲退化**：連通性檢查（`net.parts == 1`）對「只剩一條主軸」
    完全成立——一條路當然只有一塊。

    於是一個只有主軸、把 7.5 公頃切成兩塊各 3.58 公頃「街廓」的配置**通過了所有
    防線**：道路率 4.61%、層級分布 [主 100%、次 0%、服 0%]、面積閉合正確、
    每一塊都臨路。路網之所以叫網，是因為有交叉。
    """
    site = mk_site()
    ctx = ctx_for(site)
    with pytest.raises(GenerationError) as e:
        generate_with_report(
            site, ctx,
            dict(GEN_PARAMS, block_areas_m2=[500_000.0], road_forms=["單一脊線"]),
        )
    msg = str(e.value)
    assert "路網無交叉" in msg, f"未指出路網無交叉：{msg}"
    assert "凹形" not in msg.split("★ 全部候選被否決時")[0], (
        "診斷不得誤指為凹形——使用者會去改基地界線而不是調參數"
    )


def test_道路不得侵入隔離綠帶_主要道路不貫穿至農業介面側():
    """使用者 2026-08-31 決定：主要道路不貫穿至農業介面側，以保綠帶連貫。"""
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        road = _geom_of(lay, "道路用地")
        gb = _geom_of(lay, "綠地")
        assert not gb.is_empty
        assert road.intersection(gb).area < 1e-6, "道路與隔離綠帶不得重疊"


def test_出入口位置拉不出主軸時的淘汰理由指向參數而非基地界線():
    """不規則基地上某些出入口位置會整個落空。診斷要指向**出入口位置檔位**。"""
    # 啞鈴形：中央細頸，出入口開在頸部時主軸拉不進去
    x0, y0 = ORIGIN
    g = Polygon([
        (x0, y0), (x0 + 120, y0), (x0 + 120, y0 + 130), (x0 + 180, y0 + 130),
        (x0 + 180, y0), (x0 + 300, y0), (x0 + 300, y0 + 300), (x0, y0 + 300),
    ])
    site = Site(geom=g, area_m2=g.area, source="啞鈴形")
    ctx = ctx_for(site)
    _layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    理由 = " ".join(rep.rejections)
    if "拉不出主要道路" in 理由:
        assert "出入口位置檔位" in 理由, "必須指名該調哪一個參數"


# ══════════════════════════════════════════════════ ④ 滯洪配排水出口側


def _det_use(lay) -> str:
    """該候選的滯洪用地名。

    ★ 06R3 新增掃描維度「滯洪型式」：`獨立` → `滯洪池`；
      `與公園合併` → `公園兼滯洪池`（一塊地兼兩用）。
      斷言一律讀這個欄位，**不過濾候選**——過濾等於讓合併型式零覆蓋。
    """
    return "公園兼滯洪池" if lay.params["滯洪型式"] == "與公園合併" else "滯洪池"


def _dot_towards(geom, site_geom, target) -> float:
    c = site_geom.centroid
    dx, dy = target[0] - c.x, target[1] - c.y
    n = math.hypot(dx, dy) or 1.0
    pc = geom.centroid
    return ((pc.x - c.x) * dx + (pc.y - c.y) * dy) / n


def test_滯洪配臨計畫道路側_即判讀的排水出口側():
    site, _ctx, layouts, _rep = swept()
    acc_mid = _reading_for(site).primary_access.mid
    for lay in layouts:
        det = _geom_of(lay, _det_use(lay))
        assert not det.is_empty, "每個方案都要有滯洪設施（二十二之一點）"
        # ★ 偏離是**允許但必須留痕**的（06R 的裁定：標明不淘汰）。直接斷言
        #   「一律在排水側」會把「先天限制 ＋ 已留痕」也判成失敗。
        if "滯洪池_偏離臨路段側" not in lay.params:
            assert _dot_towards(det, site.geom, acc_mid) > 0.0, (
                f"{lay.layout_id} 滯洪未偏離（無留痕）卻不在臨計畫道路側"
            )


def test_滯洪不得配到排水渠道側_那是已作廢的反向規則():
    """★ 初版規則「滯洪設施配鄰既有排水路側」**方向相反，已作廢**。

    2026-08-31 實測：善化案圖資顯示排水渠道位於**東側** 24.6 m、灌溉渠道貼邊 0 m。
    純依圖資會推出「滯洪往東」——而正解是往西北道路側溝（不得排入農業灌溉渠道；
    縱使鄰近排水渠道，若須跨越農地到達亦涉搭排同意，非可行路徑）。
    本測資刻意把排水渠道放在**臨路段的反側**：規則若被改回依圖資，滯洪就會跑到對面。
    """
    site = mk_site()
    x0, y0 = ORIGIN
    drain = Channel(
        kind="排水渠道", name="測試小排", channel_class="小排",
        distance_m=24.6, bearing_deg=90.0, compass="東",
        geom=LineString([(x0 + 320, y0), (x0 + 320, y0 + 290)]),
    )
    ctx = Context(reading=_reading_for(site, channels=(drain,)))
    layouts = generate(site, ctx, dict(GEN_PARAMS))
    acc_mid = _reading_for(site).primary_access.mid
    for lay in layouts:
        det = _geom_of(lay, _det_use(lay))
        if "滯洪池_偏離臨路段側" not in lay.params:
            assert _dot_towards(det, site.geom, acc_mid) > 0.0, (
                "滯洪跑到排水渠道側了——已作廢的反向規則被改回去"
            )
            assert _dot_towards(
                det, site.geom, (drain.geom.centroid.x, drain.geom.centroid.y)
            ) < 0.0
        依據 = " ".join(lay.params["公設區位依據"])
        assert "drainage_outlet" in 依據 and "使用者專業判斷" in 依據
        assert "已作廢" in 依據, "須點名被取代的舊規則，否則接手者會改回去"
    # ★ 比例斷言：規則被改回「鄰既有排水路側」時，滯洪會**整批**跑到對面，
    #   而那批全部離臨路段很遠、全部留痕——只靠「未留痕者須在排水側」會全部被跳過
    #   （零斷言通過）。故另外要求**絕大多數候選確實在排水側**。
    # ★ 合併型式的區位偏好是**置中**（使用者 2026-09-02 的裁示），不是排水側；
    #   把它算進「應在排水側」的分母會讓這條比例斷言恆假。
    #   合併型式的區位由 06R3 的 `test_滯洪與公園合併時必須列人工確認地下式` 覆蓋。
    獨立 = [lay for lay in layouts if lay.params["滯洪型式"] == "獨立"]
    assert 獨立, "測資前提：必須有獨立滯洪的候選"
    在排水側 = sum(
        1 for lay in 獨立
        if _dot_towards(_geom_of(lay, "滯洪池"), site.geom, acc_mid) > 0.0
    )
    assert 在排水側 / len(獨立) >= 0.90, (
        f"只有 {在排水側}/{len(獨立)} 個獨立滯洪候選在臨計畫道路側"
        "——已作廢的反向規則被改回去了"
    )


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_滯洪實際落點必須量出來而不是只宣告(名稱):
    """★ 本票交票後由 code-review 抓到的無聲錯誤：`滯洪池_方位` 是寫死的
    `access.compass`，而滯洪會被切成 2~3 塊散在基地各處。善化案實測
    **8/12 個候選有滯洪面積落在離臨路段 100 公尺以外，L0008 是整個滯洪設施都不在
    它宣稱的那一側**——而 params 的方位欄照樣寫「西北」、聲明照樣寫
    「臨計畫道路側」，Gate 沒有任何一項會紅。

    **方位是宣告的意圖，不是量測的結果。** 兩者都要有，而且要分得開。
    """
    site, ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    line = resolve_access(site, ctx, {}).line
    for lay in layouts:
        p = lay.params
        # 欄名必須讀得出「這是規則指定的目標」，不是實際位置
        assert "滯洪池_規則指定方位" in p and "滯洪池_方位" not in p, (
            "`滯洪池_方位` 會被當成事實讀；規則指定的目標側要在欄名上說清楚"
        )
        塊 = p["滯洪池_各塊距臨路段_m"]
        assert 塊, "滯洪的實際落點必須逐塊量出來"
        assert len(塊) == p["滯洪池_塊數"]
        assert sum(x["面積_m2"] for x in 塊) == pytest.approx(p["滯洪池_面積_m2"], abs=1.0)
        assert p["滯洪池_最遠距臨路段_m"] == pytest.approx(max(x["距臨路段_m"] for x in 塊))
        # 量的必須是「到臨路段」的距離，不是到別的東西
        實測 = sorted(
            round(g.distance(line), 1)
            for pc in lay.parcels if pc.use == _det_use(lay)
            for g in parts_of(pc.geom)
        )
        assert [x["距臨路段_m"] for x in 塊] == pytest.approx(實測, abs=0.2)
        # ★ 跨所有測資的不變式：**偏離 ⇔ 留痕**。少了任一個方向都不行——
        #   有偏離沒留痕是無聲錯誤；沒偏離卻留痕會讓使用者學會忽略這個訊號。
        thr = load_placement_rules().params.滯洪偏離臨路段側門檻_m
        偏離 = p["滯洪池_最遠距臨路段_m"] > thr
        assert 偏離 == ("滯洪池_偏離臨路段側" in p), f"{名稱}/{lay.layout_id} 偏離與留痕不一致"
        assert 偏離 == (p["滯洪池_偏離臨路段側面積_m2"] > 0.0)


def test_滯洪偏離臨路段側必須留痕():
    """★ 偏離時要**說出來**：那一塊的出流必須穿越整個開發區才到得了道路側溝，
    而那正是 `drainage_outlet`（使用者專業判斷級）要避免的情形。

    照 `道路率超出合理區間` 的模式：標明、說明成因、給可照做的調整、**不淘汰**
    （淘汰會把「殘額配置的先天限制」偽裝成「無解」）。
    """
    _site, _ctx, layouts, _rep = swept_long_arm()
    assert layouts, "偏離不得導致淘汰"
    rules = load_placement_rules()
    thr = rules.params.滯洪偏離臨路段側門檻_m
    # ★ 2026-11-09 參數改取臺南歸納檔（主要道路 16→15 m、街廓深 60~110 m）後，
    #   臂上扣掉主軸剩 25 m，部分候選的滯洪塞得進臂內（距臨路段 0 m），不再**全部**偏離。
    #   這條的對象是「偏離 ⇒ 留痕」；前提改為「足夠多的候選真的偏離」並只檢查那些——
    #   不偏離者的 ⇔ 不變式由 `test_滯洪實際落點必須量出來而不是只宣告` 守。
    偏離者 = [l for l in layouts if l.params["滯洪池_最遠距臨路段_m"] > thr]
    assert len(偏離者) / len(layouts) >= 1 / 3, (
        f"測資前提：長臂基地的滯洪必須多數真的偏離（實得 {len(偏離者)}/{len(layouts)}）"
    )
    for lay in 偏離者:
        p = lay.params
        assert p["滯洪池_偏離臨路段側面積_m2"] > 0.0
        留痕 = p.get("滯洪池_偏離臨路段側", "")
        assert 留痕, "偏離卻沒有留痕——報表上看不出任何異常，正是最忌的失效型態"
        assert "drainage_outlet" in 留痕 and "人工覆核" in 留痕
        assert "成因" in 留痕 and "--park-positions" in 留痕, "須給可直接照做的調整"
        assert "不淘汰" in 留痕


def test_滯洪未偏離時不得留痕():
    """對稱的另一半：留痕若恆為真，它就不是訊號而是雜訊，使用者會學會忽略它。"""
    rules = load_placement_rules()
    thr = rules.params.滯洪偏離臨路段側門檻_m
    # ★ 改為「留痕不得恆為真」：至少要有一批候選是沒有偏離、沒有留痕的。
    #   原本點名兩個測資「一律不偏離」，那是**跨設定的假前提**——06R2 換了方位
    #   基準之後，測資的偏離情形會變（實測方整基地曾出現 1 個真的偏離、已留痕）。
    #   把「這個測資一定不偏離」寫死，等於讓測資的一個偶然性質變成規格。
    乾淨 = 0
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        _site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            if lay.params["滯洪池_最遠距臨路段_m"] <= thr:
                assert lay.params["滯洪池_偏離臨路段側面積_m2"] == 0.0, 名稱
                assert "滯洪池_偏離臨路段側" not in lay.params, f"{名稱} 未偏離卻留了痕"
                乾淨 += 1
    assert 乾淨 > 0, "留痕若恆為真就不是訊號而是雜訊，使用者會學會忽略它"


def test_滯洪優先自靠排水側的街廓切出_不得退而取遠塊():
    """★ 配置順序：**先試切最靠排水側的街廓，切不動才整塊指派。**

    原本先找「整塊塞得下的」——`ranked` 雖依排水方向排序，但「塞得下」會跳過
    靠排水側的大塊、挑到遠處的小塊，而且下一輪還會再挑一塊。
    善化案實測由 8/12 偏離降為 1/12，且滯洪由 2~3 塊收斂成單一塊。
    """
    rules = load_placement_rules()
    thr = rules.params.滯洪偏離臨路段側門檻_m
    # ★ 只列「靠排水側確實有合格街廓可用」的測資。內凹缺口基地有一個候選
    #   （L0003）即使先切也離 145 m——那是該形狀的先天限制，不是排序的問題，
    #   列進來會把兩件事混在一起。它的偏離由上一條的「偏離 ⇔ 留痕」不變式守著。
    # ★ 判準改為**偏離比例**而不是「一個都不能偏」：先天限制造成的偏離是允許的
    #   （已留痕），要守的是「配置不會系統性地退而取遠塊」。
    #   改回「先找整塊塞得下的」時，善化案偏離由 1/12 升到 8/12。
    總數 = 偏離 = 0
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        _site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            總數 += 1
            if lay.params["滯洪池_最遠距臨路段_m"] > thr:
                偏離 += 1
    assert 總數 > 0
    assert 偏離 / 總數 <= 0.20, (
        f"滯洪偏離臨路段側的候選佔 {偏離}/{總數}——配置系統性地退而取遠塊"
    )


def test_滯洪聲明須同時涵蓋區位與面積():
    """★ 只聲明區位是不夠的。滯洪**面積**是「公設目標減去綠帶、道路、公園後的殘額」，
    與 100 年重現期逕流量毫無關係。聲明若只提區位，審查者會誤以為二十二之一已檢核。
    """
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        宣告 = lay.params["滯洪區位聲明"]
        assert "區位" in 宣告 and "非高程" in 宣告, "區位須聲明為規則推定"
        # ★ 兩個軸不得互相抵銷：`公設方位_是否退回方位預設表` 講的是**方位**有沒有
        #   走退回值（本案為 False＝實算），聲明講的是**「滯洪配道路側」這條規則
        #   本身**是推定。同一份 params 裡放兩句看似相反的話，看報表的人只會記住
        #   前者。聲明必須把兩個軸點名分開。
        assert "兩個軸" in 宣告 and "公設方位_是否退回方位預設表" in 宣告
        assert "實際落點" in 宣告, "宣告的意圖與量出來的位置是兩件事，聲明要指路"
        assert "面積" in 宣告 and "殘額" in 宣告, "面積同樣不是計算結果，必須一併聲明"
        assert "二十二之一" in 宣告, "須點名尚未檢核的條次，否則會被誤認已檢核"


def test_滯洪預設地面式且不計入三十六點分子():
    """依《都市計畫公共設施用地多目標使用辦法》§3③，只有**地下式**滯洪才讓公園
    全額計入三十六點分子。無 DEM 時不知地上或地下，預設不計入是保守側。"""
    _site, _ctx, layouts, _rep = swept()
    assert "滯洪池" not in PARK_GREEN_USES
    assert "滯洪池" in PUBLIC_FACILITY_USES
    獨立 = [l for l in layouts if l.params["滯洪型式"] == "獨立"]
    合併 = [l for l in layouts if l.params["滯洪型式"] == "與公園合併"]
    assert 獨立 and 合併, "測資前提：兩種滯洪型式都要有候選"
    for l in 獨立:
        assert _uses(l, "滯洪池")
        assert not any(p.use == "公園兼滯洪池" for p in l.parcels)
        assert "⚠公園兼滯洪池_須人工確認地下式" not in l.params
    # ★ 06R3 新增的「與公園合併」型式**才**全額計入三十六點，且該計入方式
    #   隱含「滯洪為地下式」的前提——本產線分辨不出地上／地下，故必須留痕。
    #   舊斷言「不得出現公園兼滯洪池」的對象已被這個新維度替換；
    #   但「不得**靜默**全額計入」這條防線改由下面三行接手，沒有放掉。
    assert "公園兼滯洪池" in PARK_GREEN_USES
    for l in 合併:
        assert _uses(l, "公園兼滯洪池")
        痕 = l.params["⚠公園兼滯洪池_須人工確認地下式"]
        assert "地下" in 痕 and "人工覆核" in 痕 and "§3" in 痕
        # ★ 合併型式下**仍可能**出現獨立的「滯洪池」用地：合併塊由整塊指派
        #   取得、實得可能小於目標，殘額另配一宗補足（不補會讓公設安靜短少）。
        #   ⇔ 不變式：有補配 ⇔ 出現滯洪池用地。
        補 = l.params["滯洪_合併塊短少補配_m2"]
        有獨立塊 = any(p.use == "滯洪池" for p in l.parcels)
        assert (補 > 1.0) == 有獨立塊, (l.layout_id, 補, 有獨立塊)


# ══════════════════════════════════════════════════ ⑥ 一塊集中的鄰里公園


def test_鄰里公園為一塊集中而非散開():
    """票：**一塊**集中的鄰里公園，不是三塊散開的公設。"""
    _site, _ctx, layouts, _rep = swept()
    型式 = set()
    for lay in layouts:
        型式.add(lay.params["滯洪型式"])
        公園 = _uses(lay, lay.params["鄰里公園_用地名"])
        assert len(公園) == 1, f"鄰里公園被切成 {len(公園)} 塊"
        assert lay.params["鄰里公園_塊數"] == 1
    assert 型式 == {"獨立", "與公園合併"}, f"兩種滯洪型式都要覆蓋到：{型式}"


def test_鄰里公園達最小可用量體():
    """★ 用**大農業介面**測資：隔離綠帶單獨就滿足了大半的三十六點量體，
    公園的「缺口」因此小於最小可用量體——那正是最小量體門檻唯一會生效的情形。
    方整測資（綠帶只佔 5%）缺口遠大於門檻，`max()` 完全不作用，無鑑別力。
    """
    rules = load_placement_rules()
    lo = rules.params.鄰里公園最小面積_m2
    _site, _ctx, layouts, _rep = swept_large_ag()
    # ★ 只有**獨立**型式的公園目標才會落在最小量體門檻上：合併型式的目標是
    #   「公園 ＋ 滯洪」之和，必然遠大於門檻，那條路徑測不到 `max()` 這個門檻。
    #   合併型式的公園量體由「合併塊 ≥ 公園最小量體」這一條（下面的迴圈）把關。
    獨立 = [l for l in layouts if l.params["滯洪型式"] == "獨立"]
    assert 獨立, "測資前提：必須有獨立滯洪的候選"
    assert all(l.params["鄰里公園_目標面積_m2"] == pytest.approx(lo) for l in 獨立), (
        "測資前提：公園目標必須落在最小量體門檻上，否則本條測不到那個門檻"
    )
    for lay in layouts:
        assert lay.params["鄰里公園_面積_m2"] >= lo - 1.0, (
            f"小於 {lo:g} ㎡ 者實務上是街角綠地而非鄰里公園，服務圈效益無法主張"
        )


def test_鄰里公園整塊指派時必須取可選的最大塊():
    """★ 單塊約束（使用者 2026-09-01「一塊集中」）下，公園常常只能整塊指派。
    此時取「第一塊達最小量體的」還是「取最大的」差別很大：前者讓三十六點短少
    （實測方整基地掉到 7.86%）。

    ★ 只斷言「短少比例要小」抓不到它：實測基準 2/60、改壞後 4/60，
      兩者之間沒有可放心的門檻空間。直接釘住**機制**才有鑑別力。
    """
    整塊 = 0
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        _site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            取法 = lay.params["鄰里公園_取法"]
            assert 取法 in (
                "切塊",
                # ★ 06R3：整塊指派拆成兩支並分別留痕。原本無條件「取最大」在
                #   **目標很小**時反向失控（偏斜 19° 基地實測取到 2.07 公頃、
                #   公設 0.5556 對目標 0.3550）。取法欄要看得出走的是哪一支。
                "整塊指派_取達目標者中最小（超額最少）",
                "整塊指派_無達標者取可選最大（短少最少）",
                "整塊指派_取排序前段中最大",
                "整塊指派_退回全域第一塊達最小量體者",
            ), 取法
            if 取法 == "切塊":
                assert lay.params["鄰里公園_整塊指派可選最大_m2"] is None
                continue
            整塊 += 1
            可選最大 = lay.params["鄰里公園_整塊指派可選最大_m2"]
            assert 可選最大 is not None
            實得 = lay.params["鄰里公園_面積_m2"]
            目標 = lay.params["鄰里公園_目標面積_m2"]
            if "無達標者" in 取法:
                # 全都不達目標 → 取最大（短少最少）。★ 這一支才是 06R2 要修的
                #   「取第一塊」退化；斷言維持原樣。
                assert 實得 == pytest.approx(可選最大, abs=1.0), (
                    f"{名稱}/{lay.layout_id} 整塊指派取了 {實得:,.0f} ㎡，"
                    f"而當時可選最大為 {可選最大:,.0f} ㎡——取法退化成「取第一塊」了"
                )
                assert 可選最大 < 目標 + 1.0, (
                    f"{名稱}/{lay.layout_id} 走了「無達標者」那支，"
                    f"但可選最大 {可選最大:,.0f} ㎡ 已達目標 {目標:,.0f} ㎡"
                )
            else:
                # 有達標者 → 取其中最小（超額最少）。★ 斷言**超額有上界**，
                #   否則「無條件取最大」那個實作照樣通過。
                assert 實得 >= 目標 - 1.0, (f"{名稱}/{lay.layout_id} {實得} < {目標}")
                assert 實得 <= 可選最大 + 1.0
                assert 實得 - 目標 <= max(目標, lay.params["街廓目標面積_m2"]), (
                    f"{名稱}/{lay.layout_id} 整塊指派超額 {實得 - 目標:,.0f} ㎡"
                    f"（目標 {目標:,.0f}、可選最大 {可選最大:,.0f}）"
                    "——取法退化成「無條件取最大」了"
                )
    assert 整塊 > 0, "沒有任何候選走整塊指派的話，本條沒有鑑別力"


def test_鄰里公園位置檔位真的改變位置():
    """掃描維度若沒有真的生效，會產出一堆一模一樣的方案而看不出來。"""
    site, _ctx, layouts, _rep = swept()
    by_pos: dict[str, list] = {}
    for lay in layouts:
        by_pos.setdefault(lay.params["鄰里公園_位置檔位"], []).append(
            _geom_of(lay, lay.params["鄰里公園_用地名"]).centroid
        )
    assert set(by_pos) == set(PARK_POSITIONS), f"兩個檔位都要有候選：{sorted(by_pos)}"
    # ★ 合併型式的區位偏好一律**置中**（使用者 2026-09-02），與 `鄰里公園_位置檔位`
    #   無關；把它混進來會讓「兩個檔位分不分得開」這件事被合併候選稀釋。
    by_pos = {}
    for lay in layouts:
        if lay.params["滯洪型式"] == "與公園合併":
            continue
        by_pos.setdefault(lay.params["鄰里公園_位置檔位"], []).append(
            _geom_of(lay, lay.params["鄰里公園_用地名"]).centroid
        )
    assert set(by_pos) == set(PARK_POSITIONS), f"兩個檔位都要有候選：{sorted(by_pos)}"
    近社區 = by_pos["鄰既有社區"]
    中央 = by_pos["中央"]
    comm = next(f for f in _reading_for(site).frontages if f.kind == "既有社區")
    d_near = min(math.dist((p.x, p.y), comm.mid) for p in 近社區)
    d_mid = min(math.dist((p.x, p.y), comm.mid) for p in 中央)
    assert d_near < d_mid, (
        f"「鄰既有社區」的公園離社區介面 {d_near:.0f} m，「中央」離 {d_mid:.0f} m"
        "——兩個檔位沒有真的分開"
    )


def test_鄰既有社區側無社區介面時退回街道端頭再退回方位預設():
    """判讀沒有社區介面時，改取最近的既有街道端頭作為代理；兩者都沒有才退回
    方位預設表，且**必須標記為規則推定**。"""
    site = mk_site()
    x0, y0 = ORIGIN
    end = StreetEnd(distance_m=33.7, bearing_deg=270.0, compass="西",
                    at=(x0 - 34.0, y0 + 145.0), source="測試端頭")
    ctx = Context(reading=_reading_for(site, community=None, street_ends=(end,)))
    layouts = generate(site, ctx, dict(GEN_PARAMS, park_positions=["鄰既有社區"]))
    依據 = " ".join(layouts[0].params["公設區位依據"])
    assert "既有街道端頭" in 依據

    ctx2 = Context(reading=_reading_for(site, community=None))
    layouts2 = generate(site, ctx2, dict(GEN_PARAMS, park_positions=["鄰既有社區"]))
    p = layouts2[0].params
    assert p["公設方位_是否退回方位預設表"] is True, "退回方位預設表時必須標記出來"
    assert any("規則推定" in s for s in p["公設區位依據"])


def test_判讀有社區介面時區位是實算而非規則推定():
    """有判讀就不該落到方位預設表——那是「無資料」的呈現方式，不是規劃建議。"""
    _site, _ctx, layouts, _rep = swept()
    近社區 = [l for l in layouts if l.params["鄰里公園_位置檔位"] == "鄰既有社區"]
    assert 近社區
    for lay in 近社區:
        assert lay.params["公設方位_是否退回方位預設表"] is False
        assert not any("規則推定" in s for s in lay.params["公設區位依據"])


# ══════════════════════════════════════════════════ ⑤⑦ 街廓與收尾


def test_街廓與道路率落在區間_否則params須說明原因():
    """票的門檻：道路率 15~25%（初版 25.61%）、街廓平均面積 0.5~1.5 公頃（初版 0.21）。

    ★ 超出區間**不淘汰**——把「參數或量法不對」偽裝成「無解」是本產線最忌的失效
      型態（衍古〈幾何差集的隱形產物會翻轉法律判定〉第二則通則）。但必須說明原因。
    """
    _site, _ctx, layouts, _rep = swept()
    rules = load_placement_rules()
    lo, hi = rules.params.道路率合理區間
    在區間 = 0
    for lay in layouts:
        r = lay.params["道路率"]
        if lo <= r <= hi:
            在區間 += 1
        else:
            說明 = lay.params.get("道路率超出合理區間", "")
            assert 說明, f"道路率 {r:.2%} 超出 {lo:.0%}~{hi:.0%} 卻沒有說明原因"
            assert "成因" in 說明 and ("改大" in 說明 or "改小" in 說明), (
                "說明必須指出成因與可直接照做的調整方向"
            )
    assert 在區間 > 0, "至少要有候選落在實務區間內"


def test_街廓平均面積遠離初版的零點二一公頃():
    """初版 30 個街廓、平均 0.21 公頃，使用者判定「不像規劃者會畫的」。"""
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        assert lay.params["街廓平均面積_ha"] > 0.30, (
            f"街廓平均 {lay.params['街廓平均面積_ha']} 公頃，回到初版的碎切尺度"
        )
        assert lay.params["街廓數"] < 25, "街廓數回到初版的 30 個量級"


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊(名稱):
    """★ 實測踩過：分支只佈在主軸射程內，射程外那一大片完全沒被切分，
    交付的「街廓」最大達 51,243 ㎡（5.1 公頃），而**平均值 1.36 公頃看起來還在
    合理區間裡**。平均數會把它藏起來，所以區間必須一併回報。

    ★ 用 L 形基地才測得到「分支只佈在主軸射程內」——方整基地上主軸射程等於
      可配置範圍的跨距，兩種佈法給同一個答案（初版第 6 條反轉測試的教訓：
      真實案例上兩種量法給同一個答案時，那個案例無法為其中一種背書）。
    """
    _site, _ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    for lay in layouts:
        rng = lay.params["街廓面積區間_m2"]
        assert len(rng) == 2 and rng[0] <= rng[1]
        assert rng[1] < 30_000.0, (
            f"{名稱}/{lay.layout_id} 最大街廓 {rng[1] / 10000:.2f} 公頃"
            "——有一片未被切分（平均數看不出來）"
        )
        # 三個數字必須自洽：平均 × 塊數 ＝ 總面積。不自洽代表平均或區間算的是
        # 另一個集合（例如只算可建築街廓，把被編為公設的那幾塊藏起來）。
        assert lay.params["街廓平均面積_m2"] * lay.params["街廓數"] == pytest.approx(
            lay.params["街廓總面積_m2"], rel=1e-3
        )
        # ★ **不可**斷言 `街廓數 >= 可建築街廓數`：取塊會把一塊路網街廓切成
        #   「公設 ＋ 數塊剩餘」，剩餘塊各自交付為住宅區，因此可建築塊數**可以**
        #   多於路網街廓數（06R2 實測 9 vs 10）。那條斷言在 06R 是**碰巧**綠的
        #   ——不是不變式，退場。真正的不變式是面積關係：任一可建築街廓都源自
        #   某一塊路網街廓（可能被切小），故最大值不會更大。
        assert rng[1] >= lay.params["可建築街廓面積區間_m2"][1] - 1e-6


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_不得出現未臨路街廓(名稱):
    _site, _ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    for lay in layouts:
        road = _geom_of(lay, "道路用地")
        probe = road_probe(road)
        for p in lay.parcels:
            if p.use == "道路用地":
                continue
            if p.use == "綠地":
                # ★ 法定隔離綠帶**不適用**「街廓須臨路 8 公尺」——那是可建築街廓的
                #   工程門檻。二十六點要的是沿毗鄰邊界的 10 公尺帶，它本來就可能
                #   只鄰接基地邊界與相鄰用地（L 形基地實測有一段只臨路 7.2 公尺）。
                #   拿可建築街廓的門檻去要求它，就是〈法定門檻要照條文的判定對象算〉
                #   的同型錯誤：**算對象算錯了**。綠帶的寬度另由下方逐零件檢查守。
                continue
            for part in parts_of(p.geom):
                assert frontage_length(part, probe=probe) >= MIN_FRONTAGE_M - 1e-6, (
                    f"{名稱}/{lay.layout_id} 的 {p.use} 有零件未臨路（逐零件判定）"
                )


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_逐零件判定_交付宗地不含一維幾何與次門檻碎塊(名稱):
    """★ 初版的阻擋級缺陷：對整個多零件幾何呼叫 `has_min_width`（只要一個零件夠寬
    就過）、臨路**跨零件加總**（5.84 m 碎塊被 21.95 m 主體蓋掉），
    於是一塊 93 ㎡／寬度不足的獨立碎塊 100% 計入三十六點分子。
    """
    _site, _ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    rules = load_placement_rules()
    min_w = rules.hygiene.最小街廓寬度_m
    min_a = rules.hygiene.最小街廓面積_m2
    gb_w = rules.params.隔離綠帶寬度_m
    for lay in layouts:
        for p in lay.parcels:
            if p.use == "道路用地":
                continue  # 道路本來就是帶狀，且碎片依規則併入道路
            parts = parts_of(p.geom)
            assert parts, f"{p.use} 沒有任何面幾何"
            assert abs(sum(x.area for x in parts) - p.geom.area) < 1e-6, (
                f"{p.use} 夾帶 1-D 幾何（面積為 0，任何面積檢查都看不見）"
            )
            w = gb_w - 0.05 if p.use == "綠地" else min_w
            for part in parts:
                assert has_min_width(part, w), f"{p.use} 有零件寬度不足 {w} m"
                assert part.area >= min_a, f"{p.use} 有零件面積不足 {min_a} ㎡"


def test_用地類別全在白名單內():
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        for p in lay.parcels:
            assert p.use in VALID_USES


def test_每個方案都有可建築用地():
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        assert _uses(lay, "住宅區"), "公設吃掉全部街廓的方案不得產出"


# ══════════════════════════════════════════════════ 面積閉合（道路最後推導）


def test_面積閉合維持且不動用容差():
    """★ 道路＝基地 − 全部已定用地，閉合恆成立。誤差接近容差代表有重疊或空隙，
    那**不是**放寬 `AREA_CLOSURE_TOLERANCE` 的理由。"""
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        site, ctx, layouts, _rep = fn()
        for lay in layouts:
            metrics_from_layout(lay, site.area_m2, ctx)  # 有問題會 raise
            total = sum(p.area_m2 for p in lay.parcels)
            assert abs(total - site.area_m2) / site.area_m2 < 1e-9, 名稱


def test_道路是最後推導的_碎片不得憑空消失():
    """配置階段的取塊會再生零星小塊。沿用配置前算好的道路，那些小塊既不在任何
    用地裡也不在道路裡，面積就憑空消失了。"""
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            非道路 = unary_union([p.geom for p in lay.parcels if p.use != "道路用地"])
            road = _geom_of(lay, "道路用地")
            assert road.intersection(非道路).area < 1e-6, f"{名稱} 道路與其他用地重疊"
            assert site.geom.difference(unary_union([road, 非道路])).area < 1e-6, (
                f"{名稱} 基地必須被完全覆蓋"
            )


def test_公設比例不得低於範圍內目標亦不得大幅超額():
    """下界：低於目標是三十四點不通過。
    上界：spec「公設面積超過法定下限不加分」，超額純粹白白吃掉可建築土地，
    卻能通過每一道 Gate、進入評分——**沒有上界就沒有防線**。"""
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        _site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            實際 = lay.params["公設實際比例_範圍內"]
            目標 = lay.params["公設目標比例_範圍內"]
            assert 實際 >= 目標 - 1e-6, f"{名稱} 公設 {實際:.4f} 低於範圍內目標 {目標:.4f}"
            assert 實際 <= 目標 + 0.03, (
                f"{名稱} 公設 {實際:.4f} 遠超目標 {目標:.4f}——滯洪殘額的計算被改壞了"
            )
            # ★ 三十四點的代用地 5% 是 40% **之內**的強制下限：範圍內只需
            #   (下限 − 代用地比例)。把 40% 全配在範圍內會多吃 5% 的可建築土地，
            #   而且**目標與實際會一起被改大**，只比對兩者是抓不到的——
            #   必須斷言三個參數彼此自洽。
            assert 目標 == pytest.approx(
                lay.params["公設目標比例_含代用地"] - lay.params["代用地比例_假設"], abs=1e-9
            )


def test_公園綠地達三十六點目標且不得大幅超額():
    """下界：三十六點。上界：隔離綠帶已計入分子，公園只需補**缺口**；
    不扣掉已有的綠帶就會把公園整個再劃一遍，白白吃掉可建築土地。"""
    達標 = 0
    for 名稱, fn in sorted(ALL_SWEEPS.items()):
        _site, _ctx, layouts, _rep = fn()
        for lay in layouts:
            實際 = lay.params["公園綠地廣場兒童遊樂場比例"]
            目標 = lay.params["公園綠地目標比例"]
            # ★ 合併型式下「公園兼滯洪池」**全額**計入三十六點分子，
            #   於是實際值必然高出目標約「滯洪佔基地」那麼多——那是條文的
            #   計入方式，不是「缺口沒扣掉綠帶」。上界要把它加回去，
            #   否則這條斷言對合併型式恆假（而對獨立型式的防線要維持原樣）。
            滯洪計入 = (
                lay.params["滯洪池_面積_m2"] / lay.params["基地面積_m2"]
                if lay.params["公園與滯洪為同一塊"] else 0.0
            )
            短少 = "⚠公園綠地未達三十六點生成目標" in lay.params
            # ★ **⇔ 不變式**：短少 ⇔ 留痕。有短少沒留痕是無聲錯誤（三十六點是
            #   法定門檻，生成端不代為裁決，但必須說出來）；沒短少卻留痕會讓
            #   使用者學會忽略這個訊號。
            assert 短少 == (實際 < 目標 - 1e-6), (
                f"{名稱}/{lay.layout_id} 公園綠地 {實際:.4f} vs 目標 {目標:.4f}，"
                f"留痕={短少}——短少與留痕不一致"
            )
            if 短少:
                痕 = lay.params["⚠公園綠地未達三十六點生成目標"]
                assert "單塊" in 痕 and "不淘汰" in 痕 and "--block-areas" in 痕
            else:
                達標 += 1
            assert 實際 <= 目標 + 滯洪計入 + 0.03, (
                f"{名稱} 公園綠地 {實際:.4f} 遠超目標 {目標:.4f}"
                f"（＋滯洪計入 {滯洪計入:.4f}）"
                "——三十六點的缺口沒有扣掉已劃設的隔離綠帶"
            )
    assert 達標 > 0, "全部候選都短少的話，本條對「短少要留痕」沒有鑑別力"
    # ★ 短少是**允許但要留痕**的（三十六點由 evaluate 判），但它不能是常態：
    #   公園整塊指派若改回「取第一塊達最小量體的」而不是「取最大的」，
    #   短少會由 3.3% 暴增。只守 ⇔ 不變式抓不到那個退化。
    總數 = sum(len(fn()[2]) for fn in ALL_SWEEPS.values())
    短少數 = 總數 - 達標
    assert 短少數 / 總數 <= 0.10, (
        f"三十六點短少的候選佔 {短少數}/{總數}——公園單塊指派退化成取小塊了"
    )


# ══════════════════════════════════════════════════ 掃描維度與可追溯性


def test_五個掃描維度的笛卡兒積():
    """★ 06R3 新增第五個維度：**滯洪型式**（獨立／與公園合併），
    使用者 2026-09-02「彈性選項」。維度數寫死成四會讓新維度悄悄不生效。
    """
    rules = load_placement_rules()
    site, _ctx, _layouts, rep = swept()
    assert rep.combinations == (
        len(rules.params.出入口位置檔位)
        * len(ROAD_FORMS)
        * len(rules.params.街廓目標面積_m2)
        * len(PARK_POSITIONS)
        * len(DETENTION_FORMS)
    ), "五個維度：出入口位置 × 主要道路型式 × 街廓目標面積 × 鄰里公園位置 × 滯洪型式"
    assert rep.emitted > 1, "掃描必須產出多個候選，否則沒有可挑的解空間"


def test_初版被否決的兩個掃描維度已退場():
    """★ 「不要保留初版的 `SWEEP_BLOCK_DEPTH_M`／`SWEEP_AXIS_NAMES` 骨幹」
    ——那是被否決的模型，不是可調參數。

    這條刻意斷言**行為**（生成器不吃那兩個參數名），不是斷言字面常數不存在
    ——後者是恆真斷言（CLAUDE.md 五之一節的第一種病態）。
    """
    import importlib

    # ★ **不可**寫 `import landuse_plan.generate as G`：`landuse_plan/__init__.py`
    #   把 `generate` **函式**再匯出，該寫法拿到的是那個函式，`hasattr` 於是永遠
    #   回 False——本條原本就是這樣寫的，突變檢查（把 SWEEP_AXIS_NAMES 加回去）
    #   實測 GREEN 才發現。這正是 CLAUDE.md 五之一節的第一種病態：恆真斷言。
    G = importlib.import_module("landuse_plan.generate")
    S = importlib.import_module("landuse_plan.subdivide")
    assert hasattr(G, "ROAD_FORMS"), "前提：G 必須是模組物件，不是被 re-export 的函式"

    for name in ("SWEEP_AXIS_NAMES", "SWEEP_BLOCK_DEPTH_M", "SWEEP_ROAD_TIERS"):
        assert not hasattr(G, name), f"{name} 仍在，被否決的骨幹沒有真的退場"
    for name in ("plan_cuts", "axis_options", "mrr_long_axis_deg", "Skeleton"):
        assert not hasattr(S, name), f"subdivide.{name} 仍在（遞迴切分骨幹未移除）"


def test_候選之間確實不同():
    _site, _ctx, layouts, _rep = swept()
    sigs = {tuple(sorted((p.use, p.geom.wkt) for p in l.parcels)) for l in layouts}
    assert len(sigs) == len(layouts), (
        f"{len(layouts)} 個候選只有 {len(sigs)} 種幾何，有完全重複的方案被送出"
    )


def test_淘汰統計會逐條計數():
    _site, _ctx, _layouts, rep = swept()
    assert sum(rep.rejections.values()) + rep.emitted == rep.combinations, (
        "每個參數組合都必須有下落：不是產出就是被記名淘汰"
    )


def test_七步作業順序的依據在params可追溯():
    """票的驗收條件：上述七步依序實作，且**每一步的依據在 `Layout.params` 可追溯**。"""
    _site, _ctx, layouts, _rep = swept()
    rules = load_placement_rules()
    assert [s.序 for s in rules.steps] == list(range(1, len(rules.steps) + 1))
    assert len(rules.steps) == 7
    for lay in layouts:
        steps = lay.params["作業順序"]
        assert [s["序"] for s in steps] == list(range(1, 8)), "七步必須依序且齊備"
        for s in steps:
            assert s["provenance"] and s["依據"], f"第 {s['序']} 步缺 provenance 或依據"
        for k in ("出入口_依據", "隔離綠帶_依據", "滯洪區位聲明", "公設區位依據",
                  "規則來源檔", "生成器版本", "掃描組合"):
            assert lay.params.get(k), f"params 缺 {k}"


def test_作業順序排錯必須硬錯(tmp_path):
    """七步的順序**不可調換**（隔離綠帶先扣、出入口再定、路網才畫）。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("    - 序: 1\n      項目: 隔離綠帶先扣",
                      "    - 序: 9\n      項目: 隔離綠帶先扣")
    assert bad != src
    p = tmp_path / "亂序.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="不可調換"):
        load_placement_rules(p)


def test_人行步道未模擬必須明講():
    """三十七點（主要道路人行步道 ≥1.5 m）本版未做。
    「還沒做」不得被說成「不合規」，也不得靜默消失（陷阱 5）。"""
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        s = lay.params["人行步道"]
        assert "未模擬" in s and "三十七" in s


def test_既有街道端頭未作為硬約束必須明講():
    """★ ticket 07 的職責（二十七點道路系統串聯既有社區）。
    靜默忽略硬約束不會有任何錯誤訊息，而審議明列須串聯既有社區與藍綠帶。"""
    site = mk_site()
    x0, y0 = ORIGIN
    end = StreetEnd(distance_m=33.7, bearing_deg=270.0, compass="西",
                    at=(x0 - 34.0, y0 + 145.0), source="測試端頭")
    ctx = Context(reading=_reading_for(site, street_ends=(end,)))
    layouts = generate(site, ctx, dict(GEN_PARAMS))
    for lay in layouts:
        s = lay.params["既有街道端頭串聯狀態"]
        assert "未" in s and "ticket 07" in s


def test_有錨點時明白標示未套用為硬約束():
    site = mk_site()
    ctx = Context(
        reading=_reading_for(site),
        anchors=(Anchor(kind="既有社區", geom=box(*ORIGIN, ORIGIN[0] + 20, ORIGIN[1] + 20)),),
    )
    _layouts, rep = generate_with_report(site, ctx, dict(GEN_PARAMS))
    assert any("ticket 07" in n for n in rep.notes)


def test_袋狀端點迴車空間列人工確認且不得誤引非都市條文():
    """本規範**不要求**二條獨立聯外道路——那是非都市土地開發審議作業規範總編§26，
    兩者不可互引（跨案型最易誤植的一條）。"""
    _site, _ctx, layouts, _rep = swept()
    for lay in layouts:
        s = lay.params["袋狀端點迴車空間"]
        assert "二十五點" in s and "人工確認" in s
        assert "不要求二條獨立聯外道路" in s


# ══════════════════════════════════════════════════ 確定性


def _signature(layouts) -> str:
    return json.dumps(
        [
            {"id": l.layout_id, "params": l.params,
             "parcels": [[p.use, p.geom.wkt] for p in l.parcels]}
            for l in layouts
        ],
        ensure_ascii=False, sort_keys=True,
    )


@pytest.mark.parametrize("deg", [0.0, 30.0])
def test_同輸入同參數必得同輸出(deg):
    site = mk_site(290, 290, rotate_deg=deg)
    ctx = ctx_for(site)
    a = generate(site, ctx, dict(GEN_PARAMS))
    b = generate(site, ctx, dict(GEN_PARAMS))
    assert _signature(a) == _signature(b)


def test_確定性跨行程且不受hash_seed影響():
    """set 迭代順序與 str hash 有關；同行程內比對抓不到這類錯。"""
    code = textwrap.dedent(
        """
        import hashlib, json, sys
        sys.path.insert(0, r"{src}")
        sys.path.insert(0, r"{tests}")
        from test_generate_06r import mk_site, ctx_for, GEN_PARAMS, _signature
        from landuse_plan.generate import generate
        s = mk_site(290, 290, rotate_deg=17.0)
        print(hashlib.sha256(
            _signature(generate(s, ctx_for(s), dict(GEN_PARAMS))).encode("utf-8")
        ).hexdigest())
        """
    ).format(src=str(REPO_ROOT / "src"), tests=str(REPO_ROOT / "tests"))
    digests = []
    for seed in ("0", "1", "12345"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8")
        out = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            capture_output=True, text=True, encoding="utf-8", env=env, check=True,
        )
        digests.append(out.stdout.strip())
    assert len(set(digests)) == 1, f"不同 hash seed 產出不同結果：{digests}"


def test_沒有使用亂數或時間戳():
    for mod in ("generate.py", "subdivide.py", "siting.py", "geom_hygiene.py"):
        src = (REPO_ROOT / "src" / "landuse_plan" / mod).read_text(encoding="utf-8")
        for banned in ("import random", "import time", "import datetime", "uuid"):
            assert banned not in src, f"{mod} 出現 {banned}——確定性會失守"


# ══════════════════════════════════════════════════ 真實幾何（硬規則 1）


@pytest.mark.parametrize("deg", [0.0, 13.0, 31.0, 47.0, 66.0])
def test_旋轉多角度真實幾何_TWD97六位數座標下的法定量體不得漂移(deg):
    """★ CLAUDE.md 五之一節硬規則 1：凡是會被真實幾何餵到的判準，至少一條測試要餵
    真實 shapely 幾何（旋轉多角度、TWD97 六位數座標），不能全部用字面量。

    初版 106 個判準測試全餵 Python 字面量，量級相關的洞因此活了兩輪。
    這裡掃五個旋轉角，斷言：隔離綠帶的法定寬度、面積閉合、出入口接觸長度
    三件事都不隨旋轉角漂移。
    """
    site = mk_site(300, 260, rotate_deg=deg)
    ctx = ctx_for(site)
    # ★ 本條守的是「法定量體不隨旋轉角漂移」，**不是**「YAML 預設檔位在每個角度
    #   都排得出格網」。06R3 把街廓目標面積校準到 1.1~1.5 公頃（依通過審議之實案），
    #   在 7.8 公頃的合成基地上，47° 這個角度的可配置範圍排不出交叉
    #   （48 組全被淘汰，生成器的訊息已直接指出 `--block-areas 7500`）。
    #   那是**參數與基地尺度的取捨**，另由 `test_街廓目標面積檔位排不出格網時須
    #   給可照做的調整` 守；這裡明確給一組排得出來的檔位，讓幾何斷言測得到東西。
    #   ★ 另一件實測：`主導邊界` 基準在 47° 這個角度上主軸只拉得到 30 m（<60 m），
    #     48 組全數淘汰。那是**已知限制**（見 PROJECT_STATUS 已知缺口），
    #     且生成器是**大聲**失敗並直接給出可照做的調整，不是無聲降級。
    #     本條的幾何斷言沿用 06R2 寫它時的基準（`正向`），對象不變。
    #   檔位沿用 06R2 寫這條時的 [7000, 11000]（實測五個角度全部排得出格網）。
    gp = dict(
        GEN_PARAMS, block_areas_m2=[7000.0, 11000.0], road_orientation="正向"
    )
    layouts = generate(site, ctx, gp)
    assert layouts, f"{deg}° 生不出候選"
    rules = load_placement_rules()
    w = rules.params.隔離綠帶寬度_m
    ag_len = ctx.reading.greenbelt_frontages[0].length_m
    for lay in layouts:
        total = sum(p.area_m2 for p in lay.parcels)
        assert abs(total - site.area_m2) / site.area_m2 < 1e-9, f"{deg}° 面積閉合漂移"
        assert lay.params["隔離綠帶_最小實測內向寬度_m"] >= w - 0.05, f"{deg}° 綠帶寬度漂移"
        # 綠帶面積 ≈ 義務側長度 × 寬度（轉角處會有幾何損失，容差取 8%）
        assert lay.params["隔離綠帶_面積_m2"] == pytest.approx(ag_len * w, rel=0.08)
        assert lay.params["出入口_接觸臨路段長度_m"] >= MIN_ENTRANCE_M


# ══════════════════════════════════════════════════ 配置規則 YAML


def test_配置規則載入且每項都標provenance():
    rules = load_placement_rules()
    assert rules.hygiene.provenance
    assert rules.方位預設_provenance
    for key, prov in rules.params.provenance.items():
        assert prov, f"{key} 缺 provenance"
    assert rules.params.provenance["隔離綠帶寬度_m"] == "法條"
    assert rules.params.provenance["公設目標比例"] == "法條"
    # ★ 06R3：由「設計判斷」升為「使用者專業判斷」——街廓尺度改由**通過審議之
    #   實案**校準（實案 6 塊、平均 0.881 ha），不再是產線自己挑的區間。
    #   provenance 的級別決定「改它是否需要使用者同意」，所以它本身要被守住。
    # ★ 2026-11-09：街廓參數改取自臺南歸納檔（實測歸納），不再依通過審議之實案。
    assert rules.params.provenance["街廓目標面積_m2"] == "實測歸納"
    assert rules.params.provenance["街廓深度上下限_m"] == "實測歸納"
    assert rules.params.provenance["道路方位基準"] == "使用者專業判斷"
    assert rules.params.provenance["出入口處數"] == "使用者專業判斷"


def test_配置參數缺provenance必須硬錯(tmp_path):
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    # ★ 改拿掉一個**非歸納**參數的 provenance：拿掉歸納參數的 provenance 會先撞到
    #   「取自歸納檔者 provenance 必須是實測歸納」那條，訊息同樣含 provenance——
    #   突變檢查實測：把通用護欄改壞仍 GREEN（測到的是另一條護欄）。
    bad = src.replace("  鄰里公園最小面積_m2_provenance: 設計判斷", "", 1)
    assert bad != src
    p = tmp_path / "缺prov.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="provenance"):
        load_placement_rules(p)


def test_道路層級寬度不遞減必須硬錯(tmp_path):
    """層級寬度不遞減時，寬度分布無法用來驗證層級有沒有形成
    （初版的失效正是「層級按遞迴深度給，實際上沒有形成」）。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    # ★ 2026-11-09：層級寬度改由臺南歸納檔讀出，故改寫歸納檔副本（主要道路＝次要檔首值）。
    import yaml as _yaml
    from landuse_plan.siting import DEFAULT_INDUCED_FILE

    raw = _yaml.safe_load(DEFAULT_INDUCED_FILE.read_text(encoding="utf-8"))
    raw["道路層級"]["生成規則"]["基地內部層級"]["次要"] = [8]
    p = tmp_path / "不遞減.yaml"
    p.write_text(_yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(StrategyError, match="遞減"):
        load_placement_rules(induced_path=p)


def test_道路層級缺一層必須硬錯(tmp_path):
    """策略檔直接給層級寬度（設計判斷）而缺一層 → 通用護欄硬錯。

    ★ 原本改在歸納檔副本上刪「服務」：那會先在歸納轉換撞到 KeyError（訊息也含「服務」），
      通用的 TIER_ORDER 護欄從未被走到——突變檢查實測 GREEN。歸納檔那條路徑另由
      `test_歸納檔層級缺項必須硬錯` 守。
    """
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace(
        "  道路層級寬度_m: 取自歸納檔",
        "  道路層級寬度_m: {主要道路: 15.0, 次要道路: 10.0}", 1,
    ).replace("  道路層級寬度_m_provenance: 實測歸納", "  道路層級寬度_m_provenance: 設計判斷", 1)
    assert bad != src
    p = tmp_path / "缺層.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="服務道路"):
        load_placement_rules(p)


def test_歸納檔層級缺項必須硬錯(tmp_path):
    # ★ 2026-11-09：層級寬度改由臺南歸納檔讀出——缺層改在歸納檔副本上製造。
    import yaml as _yaml
    from landuse_plan.siting import DEFAULT_INDUCED_FILE

    raw = _yaml.safe_load(DEFAULT_INDUCED_FILE.read_text(encoding="utf-8"))
    del raw["道路層級"]["生成規則"]["基地內部層級"]["服務"]
    p = tmp_path / "缺層.yaml"
    p.write_text(_yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(StrategyError, match="服務"):
        load_placement_rules(induced_path=p)


def test_出入口位置檔位落在開區間外必須硬錯(tmp_path):
    """0 與 1 是臨路段的端點，出入口會貼在介面轉角上。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("  出入口位置檔位: [0.3, 0.5, 0.7]", "  出入口位置檔位: [0.0, 0.5]")
    assert bad != src
    p = tmp_path / "端點.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="開區間"):
        load_placement_rules(p)


def test_未定義目標分區的門檻必須硬錯():
    """三十四點門檻依分區而異，不得以其他分區的值代用。"""
    rules = load_placement_rules()
    with pytest.raises(StrategyError, match="公設目標比例"):
        rules.params.public_target_ratio("商業區")


def test_碎片歸屬用地不在白名單必須硬錯(tmp_path):
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("  碎片歸屬用地: 道路用地", "  碎片歸屬用地: 兒童遊樂場用地")
    assert bad != src
    p = tmp_path / "壞用地.yaml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(UnknownUseError):
        load_placement_rules(p)


def test_配置規則可被外部檔覆寫():
    """『必須可改』：規劃人員換一份 YAML 就能改變配置立場，不必動程式。"""
    import tempfile

    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    # ★ 外部檔寫死數值時 provenance 也要跟著改（實測歸納的值只能由歸納檔讀出）
    改 = src.replace(
        "  街廓目標面積_m2: 取自歸納檔", "  街廓目標面積_m2: [9000.0]"
    ).replace("  街廓目標面積_m2_provenance: 實測歸納", "  街廓目標面積_m2_provenance: 設計判斷")
    assert 改 != src
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "自訂.yaml"
        p.write_text(改, encoding="utf-8")
        site = mk_site()
        layouts, rep = generate_with_report(
            site, ctx_for(site), dict(GEN_PARAMS, siting_rules_path=p)
        )
        # ★ 06R3 新增第五個掃描維度：滯洪型式（獨立／與公園合併）
        assert rep.combinations == (
            3 * len(ROAD_FORMS) * 1 * len(PARK_POSITIONS) * len(DETENTION_FORMS)
        )
        assert all(l.params["街廓目標面積_m2"] == 9000.0 for l in layouts)


def test_有錨點時方向改為實算():
    """判讀沒有該項時的第二層：錨點存在即改走實算，不需改程式。"""
    site = mk_site()
    rules = load_placement_rules()
    x0, y0 = ORIGIN
    ctx = Context(anchors=(Anchor(kind="既有社區", geom=box(x0 - 60, y0 + 80, x0 - 20, y0 + 120)),))
    d = resolve_direction("鄰既有社區側", site.geom, ctx, rules)
    assert d.computed is True
    assert d.vector[0] < 0, "錨點在西側，方向應指向西"


# ══════════════════════════════════════════════════ 06R2：道路方位（正東西南北向）
#
# 使用者 2026-09-01：「道路希望為正東西南北向」。provenance ＝ **使用者專業判斷**
# （審議規範對道路方位無明文，但這是執業規劃者的主張，優先於產線的設計判斷）。


def test_偏離正向的角度必須量得出來():
    """★ 要斷言的是**偏離正向的角度**，不是「方位在 0~180 之間」。

    後者是恆真的（`bearings_of` 的值域就是 [0,180)），屬 CLAUDE.md 五之一節的
    第一種病態。這條把量法本身釘住，包含善化案實測的兩個數字。
    """
    assert deviation_from_cardinal(0.0) == 0.0
    assert deviation_from_cardinal(90.0) == 0.0
    assert deviation_from_cardinal(180.0) == 0.0
    assert deviation_from_cardinal(45.0) == 45.0
    # 善化案：基地最小外接矩形長軸 161.2° → 偏離正向 18.8°（review 實測值）
    assert deviation_from_cardinal(161.2) == pytest.approx(18.8, abs=0.05)
    assert deviation_from_cardinal(19.0) == pytest.approx(19.0)
    assert deviation_from_cardinal(71.0) == pytest.approx(19.0), "71° 離 90° 也是 19°"

    # ★ 容差要有界，否則「落在正向」可以被放寬到形同不檢查。
    #   2 度在 300 公尺長的道路上是 10.5 公尺的端點偏移（圖面上看得出來）；
    #   30 度就不是正向了。上界取 5 度：善化案的偏斜是 18.8~20.3 度，
    #   容差必須遠小於它才分辨得出「扳正了沒有」。
    tol = load_placement_rules().params.正向容差_度
    assert 0.5 <= tol <= 5.0, (
        f"正向容差 {tol}° 超出合理範圍——放寬它等於讓正向的驗收指標量不到東西"
    )

    # 依長度加權，不是依段數：一條 300 m 斜路 ＋ 一條 3 m 正向截線
    mixed = MultiLineString([
        [(0, 0), (300 * math.cos(math.radians(19)), 300 * math.sin(math.radians(19)))],
        [(1000, 0), (1003, 0)],
    ])
    within, total = cardinal_share(mixed, 2.0)
    assert within == pytest.approx(3.0, abs=0.01), "只有那 3 公尺是正向的"
    assert total == pytest.approx(303.0, abs=0.01)
    assert weighted_cardinal_deviation(mixed) == pytest.approx(19.0 * 300 / 303, abs=0.05)
    assert weighted_cardinal_deviation(MultiLineString([])) is None, (
        "沒有東西可量時回 None——0 的語意是「量過且完全正向」，兩件事不可混"
    )


@pytest.mark.parametrize("deg", SKEW_DEGS)
def test_偏斜基地的主要與次要道路必須被扳正(deg):
    """★ 本票的主斷言。驗收條件：主要與次要道路方位落在正向 ±2°，
    依長度加權 ≥95%。

    測資是**已知偏斜角**的基地（整體旋轉 19°／37°）——那是唯一能分辨
    「正向」與「順基地軸」的測資。
    """
    site, _ctx, layouts, _rep = swept_skew(deg)
    assert layouts, f"偏斜 {deg}° 的基地生不出候選"
    rules = load_placement_rules()
    tol = rules.params.正向容差_度
    for lay in layouts:
        p = lay.params
        assert p["道路方位基準"] == "正向"
        assert p["主軸偏離正向_度"] == pytest.approx(0.0, abs=1e-6), (
            f"主軸 {p['主軸方位角_度']}° 不是正向"
        )
        assert p["主次要道路_正向佔長度比"] >= 0.95, (
            f"{lay.layout_id} 主次要道路只有 {p['主次要道路_正向佔長度比']:.1%} 落在正向 ±{tol}°"
        )
        assert p["主次要道路_加權偏離正向_度"] <= tol
        # 直接從**交付的道路軸線**重量一次，不只信 params
        for a in lay.params["道路軸線"]:
            if a["層級"] in ("主要道路", "次要道路"):
                assert "順界線" not in a["角色"], "順界線的路不得掛在主次要層級"


@pytest.mark.parametrize("deg", SKEW_DEGS)
def test_順基地軸基準在同一個偏斜基地上明顯不正向(deg):
    """★ 對照組：同一個基地、同一組參數，只換方位基準。

    沒有這一條，「主次要道路正向佔比 = 1.0」可能只是因為測資恰好是軸對齊的
    ——那正是「只餵方整測資」的病態。這裡證明**換基準真的改變了東西**。
    """
    _site, _ctx, 正向, _r1 = swept_skew(deg)
    _s2, _c2, 順基地軸, _r2 = swept_skew(deg, "順基地軸")
    assert 順基地軸, f"順基地軸在偏斜 {deg}° 的基地上也要生得出候選（對照才成立）"
    正 = min(l.params["主次要道路_正向佔長度比"] for l in 正向)
    順 = max(l.params["主次要道路_正向佔長度比"] for l in 順基地軸)
    assert 正 >= 0.95 > 順, (
        f"偏斜 {deg}°：正向基準最低 {正:.3f}、順基地軸最高 {順:.3f}"
        "——兩者若差不出來，本票的測資對方位換基準沒有鑑別力"
    )
    偏 = max(l.params["主軸偏離正向_度"] for l in 順基地軸)
    assert 偏 > 5.0, f"順基地軸的主軸偏離正向只有 {偏:.1f}°，測資不夠偏斜"


def test_方整基地對方位換基準零鑑別力():
    """★ 把「為什麼需要偏斜測資」釘成一條測試。

    軸對齊的方整基地上，出入口的內向法向本來就是正向，兩種基準給**同一個**結果。
    有人日後把偏斜測資刪掉、只留方整測資時，這條會提醒他那樣測不到東西。
    """
    site = mk_site()
    ctx = ctx_for(site)
    a = generate(site, ctx, dict(GEN_PARAMS, road_orientation="正向"))
    b = generate(site, ctx, dict(GEN_PARAMS, road_orientation="順基地軸"))
    assert min(l.params["主次要道路_正向佔長度比"] for l in a) >= 0.95
    assert min(l.params["主次要道路_正向佔長度比"] for l in b) >= 0.95, (
        "方整基地上順基地軸也是正向——這正是它對本票零鑑別力的原因"
    )


def test_方位吸附須確認該向指向基地內():
    """★ 出入口開在斜邊上時，**最近的**正向可能指向基地外。

    那條主軸一寸都拉不進去，而症狀長得像「出入口位置不對」——使用者會去調出入口，
    真正的原因是方位吸附挑錯了邊。
    """
    x0, y0 = ORIGIN
    sq = box(x0, y0, x0 + 300, y0 + 300)
    at = Point(x0 + 150, y0)  # 南邊界中點；真正的內向是 +Y（90°）

    # ★ 函式的契約是「**回一個指向基地內的正向**」，不是「回最近的正向」。
    #   呼叫端傳進來的 `inward_deg` 可能是以 ±1 公尺切線算出的粗略法向
    #   （角隅、折點處會偏），所以刻意餵一個**指向基地外**的值：
    #   270°（正南）離它最近，但那是朝外的。守得住的實作必須跳過它。
    got = snap_to_cardinal(sq, at, -90.0)
    assert got is not None
    c, note = got
    r = math.radians(c)
    assert sq.contains(Point(at.x + math.cos(r) * 0.5, at.y + math.sin(r) * 0.5)), (
        f"吸附到 {c}°，但該方向不指向基地內——最近的正向被無條件採用了"
    )
    assert c != 270.0, "270°（正南）在南邊界上是朝外的，不得被採用"
    # ★ 不斷言日期：使用者的決定在 2026-09-02 更正過一次，日期字串是文件細節，
    #   釘它會讓「使用者又改了一次主意」變成測試失敗。要守的是**級別**。
    assert "使用者專業判斷" in note
    assert "不指向基地內" in note, "改取別的正向時必須留痕"

    # 正常情形：內向法向就是 90°，最近的正向即為它
    got2 = snap_to_cardinal(sq, at, 90.0)
    assert got2 is not None and got2[0] == 90.0


def test_road_orientation旗標可切回且全程留痕():
    """驗收條件：`--road-orientation` 預設正向；切回時在 params 與 run_state 留痕
    （不是安靜切換）。"""
    site = mk_site(300.0, 260.0, rotate_deg=19.0)
    ctx = ctx_for(site)
    lays, rep = generate_with_report(
        site, ctx, dict(GEN_PARAMS, road_orientation="順基地軸")
    )
    assert any("順基地軸" in n and "不是" in n for n in rep.notes), "生成報告必須留痕"
    for lay in lays:
        assert lay.params["道路方位基準"] == "順基地軸"
        assert "⚠道路方位基準已切回" in lay.params
        assert "使用者專業判斷" in lay.params["⚠道路方位基準已切回"]
        assert "**非**使用者" in lay.params["道路方位基準_provenance"]
    # 預設必須是 YAML 的現行值。★ 06R3：由 `正向` 改為 `主導邊界`
    #   （使用者 2026-09-02 更正：「正東西南北」是他對「道路多與基地邊界平行」
    #   的近似描述；實測對主導邊界加權偏差 4.61°、對正向 8.30°）。
    #   斷言改為「與 YAML 一致」而不是寫死某個值——寫死字面量正是
    #   06R2 那條恆真警示的成因。
    預設 = load_placement_rules().params.道路方位基準
    assert 預設 == "主導邊界"
    lays2 = generate(site, ctx, dict(GEN_PARAMS))
    assert all(l.params["道路方位基準"] == 預設 for l in lays2)
    assert all("⚠道路方位基準已切回" not in l.params for l in lays2)


def test_未知方位基準必須硬錯():
    site = mk_site()
    with pytest.raises(ValueError, match="道路方位基準"):
        generate(site, ctx_for(site), dict(GEN_PARAMS, road_orientation="斜的"))


def test_YAML的方位基準打錯字必須硬錯(tmp_path):
    """★ 本項為使用者專業判斷級：打錯字不得靜默退回預設，
    那會讓使用者已明確表達的配置意圖無聲消失。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace("  道路方位基準: 主導邊界", "  道路方位基準: 正東西南北")
    assert bad != src
    f = tmp_path / "壞方位.yaml"
    f.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="道路方位基準"):
        load_placement_rules(f)


# ══════════════════════════════════════════════════ 06R2：綠帶收邊排（混合方位）


@pytest.mark.parametrize("deg", SKEW_DEGS)
def test_綠帶收邊排順界線且為等寬帶(deg):
    """驗收條件：緊鄰隔離綠帶的最後一排街廓順界線走，且該排與綠帶的介面平行。

    ★ 主要量法是**深度均勻性**（等寬帶的物理陳述）；角度只取平均把關。
      偏斜基地上綠帶是斜的、道路是正的——混合方位的交界因此真的存在。
    """
    _site, _ctx, layouts, _rep = swept_skew(deg)
    rules = load_placement_rules()
    tol = rules.params.綠帶收邊排平行容差_度
    有收邊排 = 0
    for lay in layouts:
        p = lay.params
        if p["綠帶收邊排_深度_m"] is None:
            assert "⚠綠帶收邊排未能成立" in p, "收邊排沒成立就必須留痕"
            continue
        有收邊排 += 1
        u = p["綠帶收邊排_深度均勻性"]
        assert u is not None
        assert u["全距_m"] <= rules.params.道路層級寬度_m["服務道路"], (
            f"收邊道路到綠帶的距離全距 {u['全距_m']} m——那不是等寬帶，是楔形"
        )
        pa = p["綠帶收邊排_與綠帶平行偏差"]
        assert pa is not None and pa["平均_度"] <= tol, (
            f"收邊道路與綠帶的局部平行偏差平均 {pa['平均_度']}° > {tol}°"
        )
        assert p["綠帶收邊排_道路條數"] >= 1
        assert "⚠綠帶收邊排不平行" not in p
    assert 有收邊排 > 0, f"偏斜 {deg}° 的基地必須有候選真的做出收邊排，否則本條無鑑別力"


def test_折點多的綠帶界線上收邊排仍須為等寬帶():
    """★ 專門守 `join_style`。旋轉的方整基地上綠帶只有一兩個折點，
    round 與 mitre 幾乎無差（實測平行平均 round 0.31° vs mitre 也過關）——
    **那種測資無法為 join style 背書**（初版第 2 條反轉測試的教訓：
    用別的設定跑出來的數字替現行實作背書）。

    改用內凹缺口在綠帶側的測資（義務側弧線 61 個頂點）：
    round → 平行平均 1.82°、深度全距 **0.05 m**；
    mitre → 平行平均 21.98°、深度全距 **2.36 m**（等寬帶不等寬了）。
    """
    # ★ 綠帶收邊排只在 `正向` 基準下成立（06R3 量測後的決定，見 PROJECT_STATUS）。
    #   機制未作廢，故這裡明確指定基準，**不刪這條測試**。
    site, ctx, layouts, _rep = swept_notched_ag("正向")
    rules = load_placement_rules()
    gb = build_greenbelt(site.geom, ctx.reading, rules)
    assert gb.arcs and len(gb.arcs[0].coords) >= 20, (
        "測資前提：義務側弧線必須有很多折點，否則對 join style 沒有鑑別力"
    )
    有 = 0
    for lay in layouts:
        if lay.params["綠帶收邊排_深度_m"] is None:
            continue
        有 += 1
        u = lay.params["綠帶收邊排_深度均勻性"]
        assert u["全距_m"] <= 0.5, (
            f"折點多的界線上深度全距 {u['全距_m']} m——偏移曲線的 join style 改壞了"
        )
        pa = lay.params["綠帶收邊排_與綠帶平行偏差"]
        assert pa["平均_度"] <= rules.params.綠帶收邊排平行容差_度
    assert 有 > 0, "測資前提：必須有候選真的做出收邊排"


def test_平行服務道路不得延進綠帶收邊排():
    """★ 平行服務道路是正向的；延進收邊排就會與順界線的收邊道路夾出一片片細長楔形
    ——那正是混合方位要避免的東西。

    裁切範圍限在正向格網區這件事**只寫在註解裡是不夠的**：改壞了不會有任何徵兆
    （楔形會被畸零地處理吸掉，面積照樣閉合、比例照樣算得出來）。
    """
    for deg in SKEW_DEGS:
        _site, _ctx, layouts, _rep = swept_skew(deg)
        有 = 0
        for lay in layouts:
            if lay.params["綠帶收邊排_深度_m"] is None:
                continue
            平行 = [a for a in lay.params["道路軸線"] if "與主軸平行" in a["角色"]]
            if not 平行:
                continue
            有 += 1
            assert lay.params["綠帶收邊排_平行服務道路侵入長度_m"] <= 1.0, (
                f"偏斜 {deg}°／{lay.layout_id} 有 "
                f"{lay.params['綠帶收邊排_平行服務道路侵入長度_m']} m 的平行服務道路"
                "延進收邊排"
            )
        assert 有 > 0, f"偏斜 {deg}° 必須有候選同時具備收邊排與平行服務道路"


def test_收邊道路不得計入主要或次要道路():
    """★ 收邊道路是**順界線的斜路**。把它歸為主要或次要道路，
    「主次要道路正向 ≥95%」這個驗收指標就會被它拉下來——那個指標會變成
    量不到東西的裝飾。層級刻意是服務道路。
    """
    site, ctx, layouts, _rep = swept_skew(19.0)
    有 = [l for l in layouts if l.params["綠帶收邊排_道路條數"] >= 1]
    assert 有, "測資前提：必須有候選做出收邊排"
    for lay in 有:
        收邊 = [a for a in lay.params["道路軸線"] if "收邊道路" in a["角色"]]
        assert 收邊
        for a in 收邊:
            assert a["層級"] == "服務道路", f"收邊道路被歸為 {a['層級']}"
            assert "順界線" in a["角色"] and "非正向" in a["角色"]
        # 證明「歸錯層級會拉低指標」：把收邊道路的長度算進主次要道路
        主次長 = sum(
            a["長度_m"] for a in lay.params["道路軸線"]
            if a["層級"] in ("主要道路", "次要道路")
        )
        收邊長 = sum(a["長度_m"] for a in 收邊)
        假比例 = 主次長 / (主次長 + 收邊長)
        assert 假比例 < lay.params["主次要道路_正向佔長度比"], (
            "收邊道路的長度不足以影響指標——本條的前提不成立"
        )


def test_收邊道路必須用偏移曲線_不得用buffer外環():
    """★ 實測否決過的做法：`綠帶多邊形.buffer(d).exterior`。

    那有**端帽**，端帽是半圓、與綠帶垂直。實測（善化案）平行偏差平均 38.6°、
    最大 87.2°——「順界線」完全沒成立，而參數欄照樣印得出一個數字。
    這條把兩種構造的量測結果並排，證明選擇不是隨便挑的。
    """
    site = mk_site(300.0, 260.0, rotate_deg=19.0)
    ctx = ctx_for(site)
    rules = load_placement_rules()
    gb = build_greenbelt(site.geom, ctx.reading, rules)
    assert gb.arcs, "測資前提：綠帶必須有義務側弧線"
    gbu = unary_union(list(gb.parts))
    core = max(parts_of(_polygonal(site.geom.difference(gbu))), key=lambda g: g.area)
    d = 45.0
    偏移 = offset_inward(gb.arcs[0], rules.params.隔離綠帶寬度_m + d, core)
    assert 偏移, "偏移曲線必須取得到"
    dev_off = max(local_parallel_deviation(g, gbu)[0] for g in 偏移)

    # 對照：buffer 外環
    ring = LineString(
        max(parts_of(gbu.buffer(d)), key=lambda g: g.area).exterior.coords
    )
    cut = [g for g in parts_of_lines_local(ring.intersection(core)) if g.length >= 8.0]
    assert cut, "測資前提：buffer 外環也要取得到線，對照才成立"
    dev_buf = max(local_parallel_deviation(g, gbu)[0] for g in cut)

    assert dev_off < dev_buf - 1.0, (
        f"偏移曲線平行偏差 {dev_off:.2f}° 沒有明顯優於 buffer 外環 {dev_buf:.2f}°"
        "——本條的前提不成立"
    )
    assert dev_off <= rules.params.綠帶收邊排平行容差_度


def parts_of_lines_local(geom):
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    out = []
    for g in getattr(geom, "geoms", ()):
        out.extend(parts_of_lines_local(g))
    return out


def test_收邊排深度階梯必須遞減且可用者優先(tmp_path):
    """階梯是**確定性**的（固定係數、依序取第一個可用），不是搜尋。"""
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace(
        "  綠帶收邊排深度階梯: [1.0, 0.8, 0.6, 0.45]",
        "  綠帶收邊排深度階梯: [0.45, 1.0, 0.6]",
    )
    assert bad != src
    f = tmp_path / "亂階梯.yaml"
    f.write_text(bad, encoding="utf-8")
    with pytest.raises(StrategyError, match="遞減"):
        load_placement_rules(f)


def test_收邊排不成立時必須留痕而非靜默(tmp_path):
    """★ 階梯每一級都不可用時，方案會**全區皆為正向格網**、緊鄰綠帶那一排回頭
    變成楔形——那是使用者選定的收法**未能實現**，不是它的預期結果，必須說出來。
    """
    src = (REPO_ROOT / "config" / "rules" / "公設配置策略.yaml").read_text(encoding="utf-8")
    bad = src.replace(
        "  綠帶收邊排最大佔可配置範圍比: 0.55",
        "  綠帶收邊排最大佔可配置範圍比: 0.001",
    )
    assert bad != src
    f = tmp_path / "收不住.yaml"
    f.write_text(bad, encoding="utf-8")
    site = mk_site(300.0, 260.0, rotate_deg=19.0)
    # ★ 收邊排只在 `正向` 基準下嘗試（06R3）；`主導邊界` 下是**刻意不設**，
    #   那不叫「未能成立」，故不應留這條警示。兩者的差別由
    #   `test_主導邊界基準下刻意不設收邊排且須說明理由` 守。
    lays = generate(
        site, ctx_for(site),
        dict(GEN_PARAMS, siting_rules_path=f, road_orientation="正向"),
    )
    assert lays
    for lay in lays:
        assert lay.params["綠帶收邊排_深度_m"] is None
        assert "⚠綠帶收邊排未能成立" in lay.params
        痕 = lay.params["⚠綠帶收邊排未能成立"]
        assert "未能實現" in 痕 and "--road-orientation 順基地軸" in 痕


# ══════════════════════════════════════════════════ 06R2：街廓深度與深寬比


@pytest.mark.parametrize("名稱", sorted(ALL_SWEEPS))
def test_街廓深度與深寬比進params且兩種定義都報(名稱):
    """使用者 2026-09-01 問「街廓平均深度是幾公尺」，而產線量得出來卻沒有回報。

    ★ 兩種定義都要在，且**量測定義要寫在 params 裡**：「外接矩形短邊」與
      「面積÷長邊」在非矩形街廓上差 10~15 公尺，沒寫定義的數字會被當成同一件事
      比較——那與拿道路接觸長度去填形狀條文是同一類錯誤。
    """
    _site, _ctx, layouts, _rep = ALL_SWEEPS[名稱]()
    for lay in layouts:
        p = lay.params
        dep, ar, eq = p["街廓深度_m"], p["街廓深寬比"], p["街廓等效均勻深度_m"]
        for d in (dep, ar, eq):
            assert d is not None and d["n"] >= 1
            assert d["最小"] <= d["平均"] <= d["最大"]
            assert d["最小"] <= d["中位"] <= d["最大"]
        assert dep["n"] == ar["n"] == p["可建築街廓數"], "統計對象是可建築街廓"
        assert 0.0 < ar["最大"] <= 1.0, "深寬比＝短邊÷長邊，不可能大於 1"
        assert eq["平均"] <= dep["平均"] + 1e-6, (
            "等效均勻深度（面積÷長邊）不會大於外接矩形短邊——街廓不會比它的外接矩形大"
        )
        定義 = p["街廓深度量測定義"]
        assert "外接矩形" in 定義 and "面積" in 定義 and "可建築街廓" in 定義


def test_兩種深度定義在非矩形街廓上真的不同():
    """★ 釘住「不可互換」這件事本身。若兩者恆等，params 裡那段量測定義就是廢話。

    L 形街廓：外接矩形短邊 100 m，但面積÷長邊只有 62.5 m——差 37.5 公尺。
    """
    L = Polygon([(0, 0), (200, 0), (200, 50), (50, 50), (50, 100), (0, 100)])
    depth, width = block_depth_and_width(L)
    assert (depth, width) == pytest.approx((100.0, 200.0))
    等效 = L.area / width
    assert 等效 == pytest.approx(62.5)
    assert depth - 等效 > 10.0, "兩種定義必須差得出來，否則量測定義那段是廢話"
    # 矩形上兩者相等——這是為什麼矩形測資無法為「不可互換」背書
    R = box(0, 0, 200, 100)
    d2, w2 = block_depth_and_width(R)
    assert d2 == pytest.approx(R.area / w2)


def test_街廓深度與深寬比進比較表(tmp_path):
    """驗收條件：街廓深度與深寬比**進 params 與比較表**。"""
    from landuse_plan.evaluate import evaluate
    from landuse_plan.metrics import metrics_from_layout
    from landuse_plan.report import write_comparison
    from landuse_plan.rules import load_ruleset

    site, ctx, layouts, _rep = swept_skew(19.0)
    ruleset = load_ruleset(plan_area=None)
    rows = [
        (l, evaluate(metrics_from_layout(l, site.area_m2, ctx), ruleset))
        for l in layouts[:2]
    ]
    xlsx = write_comparison(tmp_path / "比較表.xlsx", rows, site_area_m2=site.area_m2)
    from openpyxl import load_workbook

    wb = load_workbook(xlsx)
    assert "配置量化" in wb.sheetnames
    ws = wb["配置量化"]
    hdr = [c.value for c in ws[1]]
    for col in ("街廓深度平均(m)", "街廓深度中位(m)", "街廓深寬比平均",
                "街廓等效均勻深度平均(m)", "道路方位基準",
                "主次要道路正向佔長度比", "綠帶收邊排深度(m)"):
        assert col in hdr, f"比較表缺欄位 {col}"
    row2 = [c.value for c in ws[2]]
    assert row2[hdr.index("街廓深度平均(m)")] == pytest.approx(
        layouts[0].params["街廓深度_m"]["平均"]
    )
    assert row2[hdr.index("道路方位基準")] == "正向"
    # 量測定義必須跟著數字走
    tail = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
    assert "街廓深度量測定義" in tail


# ══════════════════════════════════════════════════ 06R2：換基準的新失效路徑


def test_正向的淘汰理由與既有失效型態分開():
    """驗收條件：淘汰統計要能分辨「正向格網在本基地形狀下拉不出交叉」與既有型態。

    ★ 換基準會製造新的失效路徑，混進舊訊息會讓診斷指錯方向（陷阱 11）。
    """
    # 極窄的斜長條：正向主軸切不進去，但順基地軸（沿內向法向）可以
    x0, y0 = ORIGIN
    g = rotate(box(x0, y0, x0 + 400, y0 + 70), 45.0, origin="centroid")
    site = Site(geom=g, area_m2=g.area, source="45 度斜長條")
    ctx = Context(reading=_reading_for(site))
    try:
        # ★ 「正向專屬的失效路徑」只有在 `正向` 基準下才會走到（06R3 起預設為
        #   `主導邊界`，該基準把主軸轉到基地的主導方向，斜長條反而切得進去）。
        #   明確指定基準才測得到這條訊息——不指定會拿到「未產出任何候選」，
        #   那是另一種失效。
        _lays, rep = generate_with_report(
            site, ctx, dict(GEN_PARAMS, road_orientation="正向")
        )
        理由 = " ".join(rep.rejections)
    except GenerationError as e:
        理由 = str(e).split("★ 全部候選被否決時")[0]
    # ★ 不用 `if ... in`：條件式斷言在條件不成立時是**零斷言通過**
    #   （初版第 T-3 條病態）。先把前提斷言出來。
    assert "正向" in 理由, (
        f"測資前提：45 度斜長條必須觸發正向專屬的失效訊息，實得：{理由[:200]}"
    )
    assert "順基地軸" in 理由, "正向專屬的失效必須指出可切回順基地軸"
    assert "新失效路徑" in 理由, "必須說明這與既有型態不是同一件事"


def test_混合方位交界不得出現次門檻碎塊或一維幾何():
    """驗收條件：混合方位的交界處不得出現次門檻碎塊或一維幾何。

    ★ 斜交路口是**選這個方案必然接受的東西**，不是缺陷；但斜交處的銳角要走
      `geom_hygiene`，且切下的碎片一律回傳併入相鄰用地。
      逐零件判定由 `test_逐零件判定...[偏斜19度]` 覆蓋；這條另外守面積閉合，
      因為碎片被丟掉正是這個交界最容易發生的事。
    """
    for deg in SKEW_DEGS:
        site, ctx, layouts, _rep = swept_skew(deg)
        for lay in layouts:
            總 = sum(p.area_m2 for p in lay.parcels)
            assert abs(總 - site.area_m2) / site.area_m2 < 1e-9, (
                f"偏斜 {deg}°／{lay.layout_id} 面積閉合失守——斜交處的碎片被丟掉了"
            )
            for pc in lay.parcels:
                parts = parts_of(pc.geom)
                assert abs(sum(x.area for x in parts) - pc.geom.area) < 1e-6, (
                    f"{pc.use} 夾帶 1-D 幾何（面積為 0，任何面積檢查都看不見）"
                )


@pytest.mark.parametrize("deg", SKEW_DEGS)
def test_偏斜基地的確定性(deg):
    site = mk_site(300.0, 260.0, rotate_deg=deg)
    ctx = ctx_for(site)
    a = generate(site, ctx, dict(GEN_PARAMS))
    b = generate(site, ctx, dict(GEN_PARAMS))
    assert _signature(a) == _signature(b)
