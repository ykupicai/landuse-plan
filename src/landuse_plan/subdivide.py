# -*- coding: utf-8 -*-
"""遞迴切分 — 以基地最小外接矩形遞迴切分為街廓，切分線 buffer 成道路。

## 演算法

1. 取基地**最小外接矩形**（`minimum_rotated_rectangle`）的長軸方位角 θ。
2. 把基地旋轉 −θ 進入軸對齊工作座標。所有切分在此座標系做，最後旋轉回來。
3. 對工作座標的**外框（bbox）**做二分遞迴：每層沿較長邊自中點切一刀，切到
   「再切下去街廓深度會小於目標」為止。遞迴層數決定道路層級（第 0 刀最寬）。
4. 切分線 buffer 成道路帶，與基地取交集得道路網。
5. 街廓 ＝ 基地 − 道路網。

## 這個演算法會在哪裡失效——**這是設計限制，不是待修的 bug**

切分是對**外接矩形**做的，不是對基地本身。對凹多邊形（L 形、狹長、不規則）：

- **L 形**：外框中點的那一刀可能整條落在缺口裡，該刀被剪成兩段或完全落空，
  於是「本該分隔兩個街廓的路」不存在，或道路網分裂成互不相連的兩塊。
  本模組會**偵測並回報**（`road_network_parts`），由 generate 端據以淘汰該候選，
  不會靜靜地產出一個斷頭路網。
- **狹長基地**（長寬比 > 4）：短邊方向永遠切不動，只會沿長邊切成一串，
  結果是「一條路兩排街廓」的線形聚落，多數參數組合產出相同結果。
- **凹多邊形的凹角**：街廓＝差集的產物，凹角處必然出現銳角與細條，
  完全依賴 `geom_hygiene` 收拾。收不乾淨的部分會出現在 `offcuts`。

**善化案基地即為不規則形**，因此以上不是理論顧慮。候選集在這類基地上會顯著
變少（多數組合被淘汰），淘汰統計會直接指出是哪個條件擋掉的。

## 給 ticket 07 的介面（既有紋理延伸硬約束）

`plan_cuts()` 收 `forced_axes: Sequence[LineString]`——**必須存在**的道路軸線，
由 ticket 07 從 `Context.anchors`（既有計畫道路端點、溝渠軸線）導出。
本票不實作其語意，傳入非空值時明確拋 `NotImplementedError`：
**靜默忽略硬約束正是本專案最高危害的錯誤型態**（審議明列須串聯既有社區與
藍綠帶，忽略了不會有任何錯誤訊息，會一路走到都委會）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from shapely.affinity import rotate
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .geom_hygiene import sorted_parts_list

# 遞迴層數上限。純粹是防呆：正常參數下停止條件會先生效。
MAX_LEVEL = 8

# 子格切分線兩端外延量的倍率——確保子路與親路實際重疊（有面積），不是點接觸。
_PAD_FACTOR = 1.0

# 小於此面積的子格不再遞迴（整格幾乎不在基地內）。
_MIN_CELL_AREA_M2 = 1.0


@dataclass(frozen=True)
class Cut:
    """一刀。`level` 0 為第一刀（最寬），數字越大層級越低。"""

    line: LineString
    width_m: float
    level: int


@dataclass(frozen=True)
class Skeleton:
    """切分結果。"""

    axis_deg: float
    cuts: tuple[Cut, ...]
    road: BaseGeometry  # 道路網（已與基地取交集）
    blocks: tuple[Polygon, ...]  # 街廓（尚未做畸零地處理）
    road_network_parts: int  # 道路網連通塊數；> 1 代表路網斷裂
    # 切分線的方向數（1 或 2）。狹長基地只會有 1——所有刀同向、彼此平行，
    # 路網永遠不相交。這與「凹形基地把刀切空」是兩種不同的失效原因，
    # 淘汰統計必須分開報，否則使用者會照錯誤的方向去調參數。
    orientations: int = 0

    @property
    def road_area_m2(self) -> float:
        return self.road.area


def mrr_long_axis_deg(geom: BaseGeometry) -> float:
    """最小外接矩形長軸方位角（度，自 +X 逆時針，值域 [0, 180)）。

    邊長相同時（正方形基地）取角度較小者——**確定性**所需，否則 GEOS 的頂點
    順序變動會讓同一塊基地在不同執行得到 0° 或 90°。
    """
    mrr = geom.minimum_rotated_rectangle
    if mrr.is_empty or mrr.geom_type != "Polygon":
        return 0.0
    cs = list(mrr.exterior.coords)[:-1]
    if len(cs) < 3:
        return 0.0
    best: tuple[float, float] | None = None
    for i in range(len(cs)):
        (x0, y0), (x1, y1) = cs[i], cs[(i + 1) % len(cs)]
        length = round(math.hypot(x1 - x0, y1 - y0), 6)
        ang = round(math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0, 6)
        key = (-length, ang)
        if best is None or key < (-best[0], best[1]):
            best = (length, ang)
    return best[1] if best else 0.0


def axis_options(geom: BaseGeometry) -> dict[str, float]:
    """三個切分方向檔位。值為方位角（度）。

    ★ 正方形或已軸對齊的基地會讓「長軸」與「正南北」重合。generate 端依角度
      去重並把重複計入淘汰統計，不產出兩個一模一樣的方案。
    """
    a = mrr_long_axis_deg(geom)
    return {
        "長軸": a,
        "短軸": (a + 90.0) % 180.0,
        "正南北": 0.0,
    }


def _road_width_at(road_widths: Sequence[float], level: int) -> float:
    return float(road_widths[min(level, len(road_widths) - 1)])


def plan_cuts(
    site_geom: BaseGeometry,
    *,
    axis_deg: float,
    block_depth_m: float,
    road_widths: Sequence[float],
    forced_axes: Sequence[LineString] = (),
    max_level: int = MAX_LEVEL,
) -> Skeleton:
    """對基地做遞迴切分，回傳骨架。

    `forced_axes` 為 ticket 07 的接點（見模組 docstring）。本票傳入非空即硬錯。
    """
    if forced_axes:
        raise NotImplementedError(
            "既有紋理延伸的錨定硬約束由 ticket 07 實作。"
            "本版收到 forced_axes 但無法保證其被滿足，"
            "因此明確拒絕而非靜默忽略——忽略硬約束不會有任何錯誤訊息，"
            "而審議明列須串聯既有社區與藍綠帶。"
        )
    if not road_widths:
        raise ValueError("road_widths 不得為空")
    if block_depth_m <= 0:
        raise ValueError("block_depth_m 必須為正")

    origin = site_geom.centroid
    work = rotate(site_geom, -axis_deg, origin=origin, use_radians=False)
    pad = max(road_widths) * _PAD_FACTOR

    raw: list[tuple[LineString, float, int]] = []
    seen_orient: set[bool] = set()

    def rec(bounds: tuple[float, float, float, float], level: int) -> None:
        if level > max_level:
            return
        minx, miny, maxx, maxy = bounds
        w, h = maxx - minx, maxy - miny
        if w <= 0 or h <= 0:
            return
        cell = box(minx, miny, maxx, maxy)
        # 整格幾乎不在基地內（L 形基地的缺口）就不必再切——這正是凹形基地
        # 產生「落空的刀」的地方，先在這裡剪掉，減少無謂的斷頭路。
        if cell.intersection(work).area < _MIN_CELL_AREA_M2:
            return
        rw = _road_width_at(road_widths, level)
        vertical = w >= h
        span = w if vertical else h
        # 停止條件：切完之後兩側都還要有一個目標深度的街廓，否則不切。
        if span < 2.0 * block_depth_m + rw:
            return
        if vertical:
            mid = (minx + maxx) / 2.0
            line = LineString([(mid, miny - pad), (mid, maxy + pad)])
            a = (minx, miny, mid - rw / 2.0, maxy)
            b = (mid + rw / 2.0, miny, maxx, maxy)
        else:
            mid = (miny + maxy) / 2.0
            line = LineString([(minx - pad, mid), (maxx + pad, mid)])
            a = (minx, miny, maxx, mid - rw / 2.0)
            b = (minx, mid + rw / 2.0, maxx, maxy)
        raw.append((line, rw, level))
        seen_orient.add(vertical)
        rec(a, level + 1)
        rec(b, level + 1)

    rec(work.bounds, 0)

    cuts = tuple(
        Cut(line=rotate(ln, axis_deg, origin=origin, use_radians=False), width_m=rw, level=lv)
        for ln, rw, lv in raw
    )

    if not cuts:
        return Skeleton(
            axis_deg=axis_deg,
            cuts=(),
            road=Polygon(),
            blocks=(),
            road_network_parts=0,
            orientations=0,
        )

    strips = [c.line.buffer(c.width_m / 2.0, cap_style=2) for c in cuts]
    road = unary_union(strips).intersection(site_geom)
    # 連通性以「幾何零件數」判定，不用 epsilon buffer。
    # 〈幾何差集的隱形產物會翻轉法律判定〉的教訓：拿趨近零的量做判定會出事。
    # 角點相觸的兩條路 unary_union 後仍是兩個零件——那本來就不是可用的連接。
    parts = sorted_parts_list(
        [p for p in _as_polys(road) if p.area > _MIN_CELL_AREA_M2]
    )
    blocks = tuple(sorted_parts_list(_as_polys(site_geom.difference(road))))

    return Skeleton(
        axis_deg=axis_deg,
        cuts=cuts,
        road=road,
        blocks=blocks,
        road_network_parts=len(parts),
        orientations=len(seen_orient),
    )


def _as_polys(geom: BaseGeometry) -> list[Polygon]:
    from .geom_hygiene import parts_of

    return parts_of(geom)


# ── 臨路量測的兩個工程常數。★ 皆為量測容差，不是法定門檻（門檻是 8 公尺）。
#
# **偽陰性**（少了 _FRONTAGE_PROBE_M 會發生）：街廓與道路是互補的差集產物，
#   理論上共用邊座標完全相同；但道路面在配置前後是兩次獨立的 difference，
#   共用邊差到 1e-13，「線落在多邊形邊界上」的交集就回傳空集。
#   實測：一塊公園配置時通過臨路檢查，輸出後量到 0.00 公尺。
#
# **偽陽性**（少了 _TRACE_M 會發生）：對只有幾公分寬的帶狀幾何外脹 5 公分，
#   會讓一塊**離實體道路 30 公尺**的地塊量到 20 公尺臨路而過關——
#   臨路檢核會過，但那條路不存在。先侵蝕再量即可消除。
#
# ★★ 這個常數的作用域要說清楚，不要高估它 ★★
#   `_TRACE_M` 只擋得掉**寬度 < 2×_TRACE_M ＝ 0.2 公尺**的帶狀幾何
#   （實測斷點：寬 0.19 m 擋掉、0.21 m 擋不掉）。
#   - 對 1e-13 量級的差集浮點殘渣有約 12 個數量級的餘裕，綽綽有餘。
#   - 但**幾何上真實存在、寬度 ≥0.2 公尺的窄帶擋不住**——那種情形要靠上游的
#     畸零地處理（`geom_hygiene`）與逐零件寬度／面積檢查，不是靠這裡。
#   - 另註：真正讓本產線不再產出幻影臨路的，主要是「道路最後才推導」
#     （generate 的收尾段）；侵蝕是**縱深防禦**，不是唯一防線。
#     早期把一個手寫自我接觸多邊形當測資的測試其實測不到侵蝕——
#     `buffer()` 的面化本來就會丟掉 1-D 零件，`trace_m=0` 也一樣過。
#     現行測試改用實體細條多邊形並掃 0.05／0.19／0.21 三點，才真的釘得住。
#
# 順序不可對調：先 buffer(-_TRACE_M) 消掉窄帶，再脹回來加探測距離。
# 道路寬度有法定下限 8 公尺，10 公分的侵蝕不會動到它。
_TRACE_M = 0.10
_FRONTAGE_PROBE_M = 0.05


def road_probe(
    road: BaseGeometry, *, trace_m: float = _TRACE_M, probe_m: float = _FRONTAGE_PROBE_M
) -> BaseGeometry:
    """把道路面整理成可安全量測臨路的探針：先消零寬度痕跡，再脹出探測距離。

    量很多塊街廓時請先算一次再用 `frontage_length(..., probe=)` 傳入，
    否則每次都要做兩次 buffer。
    """
    if road is None or road.is_empty:
        return road
    cleaned = road.buffer(-trace_m)
    if cleaned.is_empty:
        # 整條路都比 2×trace_m 窄——這已經不是道路了。不做痕跡消除，
        # 讓上層的寬度／連通性檢查去處理，這裡不擅自補救。
        return road.buffer(probe_m)
    return cleaned.buffer(trace_m + probe_m)


def frontage_length(
    block: BaseGeometry, road: BaseGeometry | None = None, *, probe: BaseGeometry | None = None
) -> float:
    """街廓與道路網共用邊界的長度（公尺）。

    量法見 `road_probe`。直接取邊界交集在數值上不可靠（偽陰性），
    直接對原始道路外脹則會被零寬度痕跡騙（偽陽性）。
    """
    if block is None or block.is_empty:
        return 0.0
    if probe is None:
        if road is None or road.is_empty:
            return 0.0
        probe = road_probe(road)
    if probe is None or probe.is_empty:
        return 0.0
    # 取塊後的用地可能是 MultiPolygon（凹形街廓被矩形切成兩塊），沒有 .exterior。
    # 逐零件加總，不要假設單一多邊形。
    total = 0.0
    for part in _as_polys(block):
        inter = part.exterior.intersection(probe)
        if not inter.is_empty:
            total += float(getattr(inter, "length", 0.0))
    return total


__all__ = [
    "Cut",
    "Skeleton",
    "MAX_LEVEL",
    "mrr_long_axis_deg",
    "axis_options",
    "plan_cuts",
    "frontage_length",
]
