# -*- coding: utf-8 -*-
"""ticket 04b — 基地周邊條件判讀。

`build_context()`（ticket 04）回答的是「基地周邊**有什麼**」：分區組成、錨點清單、
坡度。本模組回答的是**「這些東西決定了什麼」**——出入口只能開在哪幾段、各多寬、
排水往哪、哪一側是隔離綠帶義務側、既有街道從哪裡接進來、藍綠帶在哪。

規劃者是從這些**決定性事實**開始畫圖的；生成器（06R）也必須。這張票存在的理由是
使用者看過初版產出後的判定「你沒有先去理解周邊的環境及都市計畫」——查證成立：
產線一直有資料，然後把它丟掉了（計畫道路是一筆 738,396 ㎡ 就放棄、錨點名稱取到
水利會工作站名、灌溉與排水渠道混為一類、從未讀 OSM）。

**規則權威來源：`config/rules/基地判讀規則.yaml`**（三級 provenance：法條 >
使用者專業判斷 > 設計判斷）。本模組不得以圖資推翻「使用者專業判斷」級的規則
——最顯著的一條是 `drainage_outlet`：圖資會告訴你排水渠道在東側 24.6 m，
而正解是往西北道路側溝排（不得排入農業灌溉渠道）。見 `drainage_outlet_basis`。

---

## 量測方法與其 provenance（★ 皆為本票新訂，待登記 `_判準登記表`）

| 量 | 方法 | 為什麼是這個方法 |
|---|---|---|
| 臨路段 | 邊界每 ~12 m 一段，段中點沿**外**法向外移 3 m 取探測點，該點距計畫道路 <3 m | 見 `_ACCESS_PROBE_M` 的說明：純距離會把「轉角另一側的路」誤收 |
| 該處路寬 | 自段中點沿外法向射 200 m，取**與起點最近的那一段連續截線**長度，全段取**中位數** | 見 `_local_road_width`；和路寬認定判準的關係見 `ROAD_WIDTH_CAVEAT` |
| 方位 | 該段中點群重心相對**基地重心**的方位角 | ★ **不得用法向算術平均**，見 `_compass_of_points` |
| 連接部分寬度（十三） | 侵蝕分裂法＋細片護欄；未分裂即消失者回報**消失寬度**作為「無狹頸」之保證下限 | 見 `neck_width` |
| 既有街道端頭 | 計畫道路距基地 3~60 m 之**局部極小**（沿邊界 0.5 m 取樣） | 見 `_STREET_END_MAX_M` |
| 隔離綠帶義務側（二十六） | 毗鄰**農業區**之邊界段；面臨永久性公共綠地空地者屬但書豁免 | 見 `_GREENBELT_*` |

## 本模組不做

- 不生成配置（06R）、不評分（08）、不碰 `evaluate()`（純函數紀律）
- 不以 OSM 作任何**法定**判定依據。OSM 只用於取得現況街道的**名稱與層級**與綠道
  位置（衍古教訓：OSM 標籤 ≠ 法律用語，不可硬對映；臺灣鄉間 OSM 覆蓋不完整）
"""
from __future__ import annotations

import json
import math
import statistics
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import geopandas as gpd
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, nearest_points, unary_union

from .context import (
    _CHANNEL_CLASS_FIELDS,
    _CHANNEL_NAME_FIELDS,
    _CHANNEL_SUB_SHPS,
    UNNAMED_ANCHOR,
    _channel_name,
    _first_field,
    _looks_like_road,
    _zone_value,
)
from .paths import DataPathError, DataPaths
from .seams import Channel, Frontage, OsmWay, Site, SiteReading, StreetEnd

# ---------------------------------------------------------------- 常數

# 逐段掃邊界的段長（公尺）。12 m 是原型值，並非隨意：太長會把一段短臨路面吃進
# 相鄰介面（善化的西北臨路面只有 153.7 m，13 段），太短會讓「外側 3 m 探測」在
# 折線轉角處抖動。
_SEG_LEN_M = 12.0

# 探測點自邊界中點沿**外**法向外移的距離，以及該點到計畫道路的命中門檻。
#
# ★ 為什麼不直接用 `road.distance(segment) < 3`：那是**純距離**，不含方向。
#   基地角隅處，另一側的道路可能距某段邊界 <3 m 卻位於該段的**內側方向**，
#   純距離會把它誤收成臨路段。實測（善化）：純距離法收到 15 段共 174.7 m，
#   外法向探測法收到 13 段共 **153.7 m**——後者與使用者確認的卷內事實一致。
_ACCESS_PROBE_M = 3.0
_ACCESS_HIT_M = 3.0

# 計畫道路裁切半徑。★ 全計畫區路網 dissolve 成一筆（善化 738,396 ㎡）時，
# 不裁切就只看得到一個巨大多邊形而放棄；裁到基地周邊即可還原局部路網與實際路寬。
_ROAD_CLIP_M = 250.0

# 射線長度。夠長才量得到寬路的另一側；不必更長（都市計畫道路少有 >200 m 寬）。
_WIDTH_RAY_M = 200.0

# 實體寬度過濾門檻（公尺）。衍古〈幾何差集的隱形產物會翻轉法律判定〉：法律判定用
# 的距離測試前面必須有「實體寬度」過濾，否則 1 公分寬的數值細縫會被量成臨路面。
# 這裡對裁切後的道路多邊形逐片檢查 `buffer(-_MIN_PHYSICAL_WIDTH_M/2)` 是否為空。
_MIN_PHYSICAL_WIDTH_M = 0.5

# 既有街道端頭：計畫道路距基地在此範圍內的**局部極小**視為延伸接入候選。
# 下限即臨路門檻（超過它就不是「臨接」而是「接近」）。
_STREET_END_MIN_M = _ACCESS_HIT_M
_STREET_END_MAX_M = 60.0
_STREET_END_SAMPLE_M = 0.5

# 渠道與 OSM 的搜尋半徑。
_CHANNEL_SEARCH_M = 250.0
_OSM_SEARCH_M = 300.0

# 隔離綠帶（二十六點）義務側判定。
_GREENBELT_WIDTH_M = 10.0
_GREENBELT_OBLIGED_KINDS = ("農業區",)
# 但書豁免：「面臨具隔離功能之海、湖、河等公共水域或山林、公園等永久性公共綠地
# 空地」。本產線能自動辨識的只有分區層面的公共綠地／公園與水域類分區。
_GREENBELT_EXEMPT_KINDS = ("公共綠地", "公共水域")

# 頸寬（十三點）演算法的殘片護欄：分裂出的較小部分小於此面積者視為雜訊，不算分裂。
#
# ★ 語意是「比任何一塊土地都小的殘片」。合成實測：9 公頃基地邊上一個 **64 ㎡** 的
#   疙瘩（8×8 m）以 6 公尺細頸相連，沒有護欄會回報「連接部分寬度 6.0 m」→
#   十三點**假性不通過**，而讓人去改一塊沒問題的基地。有護欄回報 300.0 m。
#
# ★ 這裡**不引用**「善化案 93 m／2 ㎡」那組數字作為依據：2026-08-31 反轉測試查明
#   那是 `join_style=2`（mitre）的產物，本模組用的是 round（見 `_EROSION_JOIN_STYLE`），
#   round 下善化案的首次分裂是 138.0 m／176.1 ㎡，護欄在該案並不觸發。
#   用一個別的演算法跑出來的數字替現行演算法背書，是假前提。
#
# ★★ 門檻是**絕對面積**，不是基地面積的比例。這是 2026-08-31 反轉測試（mutation）
#    逼出來的修正：初版用 `max(50 ㎡, 0.5% × 基地面積)`，在 9 公頃基地上等於 451 ㎡
#    ——一個 240 ㎡ 的小分肢以 5 公尺細頸相連（旗竿地，真實常見形態）會被整片濾掉，
#    回報「無狹頸 300 公尺」。方向是**假性通過**：依十三點那塊地的連接部分只有
#    5 公尺，本該不通過。
#    絕對門檻的語意是「比任何一塊土地都小的殘片」，那是**物理尺度**而非比例，
#    在 3 公頃與 100 公頃的基地上同樣成立。且它的失效方向在法律上要緊的區間
#    （w<30 公尺，即侵蝕 <15 公尺）是良性的：能撐過 15 公尺侵蝕還留 50 ㎡ 的，
#    原始分肢必然可觀，不會是殘片。
_NECK_MIN_PART_AREA_M2 = 50.0

# 「可能是殘片而非實質分肢」的**警示**門檻（不是過濾門檻）。
#
# 深度侵蝕任何非凸多邊形，最終都會沿中軸（skeleton）分支斷開——那是形狀的骨架
# 性質，不是法律意義上的「連接部分」。善化案實測：於 137.2 公尺處分裂為
# 9,075.7 ㎡ ＋ 176.1 ㎡，後者僅佔 1.9%。
# 本產線的處置是**取較嚴（較小）者並警示**，不是自行選一個：
# 過濾掉它會往假性通過的方向走，靜默採用它又可能讓人去改一塊沒問題的基地。
_NECK_SUSPECT_PART_RATIO = 0.10

# 侵蝕用的 buffer join style。★ **必須明寫，不得沿用預設值。**
#
# 2026-08-31 反轉測試實測：同一個善化基地，`join_style` 不同會得到**不同的法定量值**
#   round（=1，shapely 預設）：首次分裂 w=138.0（176.1 ㎡），侵蝕消失於 213.0
#   mitre（=2）              ：首次分裂 w=**93.0**（**2.1 ㎡**），侵蝕消失於 209.0
# 差 45 公尺。mitre 在銳角折點上會把尖端拉得很遠，因而掐出 2 ㎡ 的假分裂——
# 那正是形態學侵蝕（Minkowski erosion by a disk）本來就該用 round 的原因。
# 沿用「預設值」而不明寫的風險：shapely 改預設，本產線的法定量值會**靜默改變**。
_EROSION_JOIN_STYLE = 1  # shapely JOIN_STYLE.round
_NECK_COARSE_STEP_M = 1.0
_NECK_MAX_M = 2000.0
_NECK_PRECISION_M = 0.05

# 路寬取樣離散旗標。衍古 `_工程教訓總表` 第 69 條：射線取**基地邊界法向**而非
# 道路法向，角隅處會沿道路軸拉長（實測 8 m 鄉道量出 22.48 m）。中位數已能吸收
# 少數離群樣本，但**離散本身要說出來**——量得出數字不等於那個數字可交付。
_WIDTH_DISPERSION_RATIO = 1.5

ROAD_WIDTH_CAVEAT = (
    "本值為**都市計畫道路用地之劃設寬度**（自基地邊界外法向射線量計畫道路多邊形的"
    "通過長度，全臨路段取中位數）。依衍古 `_判準登記表`「路寬認定方式」（2026-08-07 "
    "定案），可交付之路寬應為「劃設寬度」與「實景判讀已開闢寬度」**兩者並陳**；"
    "已開闢寬度本產線量不到，須人工以正射影像或現場實測補齊。實際臨路情形及已開闢"
    "之路寬以測量及地籍鑑界結果為準。"
)

OSM_CAVEAT = (
    "OSM 為志願者資料，僅用於取得現況街道之**名稱與層級**及綠道位置，"
    "**不作任何法定判定依據**（OSM 標籤非法律用語，不可硬對映；臺灣鄉間覆蓋不完整）。"
)

# Overpass 端點。主端點逾時／504 要換鏡像重試——實測 2026-08-31
# `overpass-api.de` 可用、`overpass.kumi.systems` 當時失敗。
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
)
_OVERPASS_TIMEOUT_S = 70

# 灌溉／排水渠道的子圖層、名稱欄位與**禁用欄位**一律沿用 `context.py` 的單一定義
# （`_CHANNEL_SUB_SHPS`／`_CHANNEL_NAME_FIELDS`／`FORBIDDEN_CHANNEL_NAME_FIELDS`）。
# ★ 不在本檔另寫一份：兩份各自維護會在其中一邊修改時悄悄漂移，而
#   「錨點名稱取到 `stn_cns`」正是這種漂移造成的錯誤型態（見 ticket 04 review S19
#   對 SLOPE_*_CAVEAT 的同一結論）。
UNNAMED = UNNAMED_ANCHOR

# 八方位。
_COMPASS = (
    (22.5, "北"), (67.5, "東北"), (112.5, "東"), (157.5, "東南"),
    (202.5, "南"), (247.5, "西南"), (292.5, "西"), (337.5, "西北"), (360.1, "北"),
)

_COMMUNITY_ZONE_HINTS = ("住宅區", "國宅專用區", "國民住宅專用區", "商業區")
_WATER_ZONE_HINTS = ("河川", "水域", "排水", "湖")
_GREEN_ZONE_HINTS = ("綠地", "公園", "兒童遊樂場", "廣場")

# 綠道／自行車道的 OSM highway 值。審議意見明列須串聯藍綠帶（善化東北 17.2 m
# 有山海圳綠道），初版產線完全不知其存在。
_GREENWAY_HIGHWAYS = ("cycleway",)


class ReadingError(RuntimeError):
    """判讀無法進行（基地幾何不可用等）。硬錯，不得回一個空判讀頂替。"""


# ---------------------------------------------------------------- 幾何小工具


def _bearing_math(p0, p1) -> float:
    """數學方位（0=東、逆時針為正），供法向計算用。"""
    return math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0])) % 360.0


def _compass_bearing(dx: float, dy: float) -> float:
    """羅盤方位角：正北 0、順時針。"""
    return (90.0 - math.degrees(math.atan2(dy, dx))) % 360.0


def _compass_name(bearing_deg: float) -> str:
    return next(name for lim, name in _COMPASS if bearing_deg % 360.0 < lim)


def _outward_normal_deg(site_geom: BaseGeometry, seg: LineString) -> float:
    """該段邊界由基地**向外**的法向（數學方位，度）。

    取段中點兩側各微移，落在基地外的那一側即為外側。用 2 m 而非極小值，是為了
    避開折線頂點附近的數值抖動。
    """
    b = _bearing_math(seg.coords[0], seg.coords[-1])
    c = seg.interpolate(0.5, normalized=True)
    for cand in (b + 90.0, b - 90.0):
        r = math.radians(cand)
        probe = Point(c.x + 2.0 * math.cos(r), c.y + 2.0 * math.sin(r))
        if not site_geom.contains(probe):
            return cand % 360.0
    return (b + 90.0) % 360.0


def _compass_of_points(site_geom: BaseGeometry, pts: list[tuple[float, float]]) -> tuple[float, str]:
    """★ 方位由**幾何位置**判定：該段中點群的重心相對基地重心的方位角。

    **不得用法向的算術平均。** 不規則邊界上一段介面本身是折線，各小段的外法向
    散布在一個大扇形裡，算術平均會落在扇形**外**——實測踩過：善化案**西側**的
    路段被算成「外法向 159°（南南東）」。方位是規劃者用來溝通位置的詞
    （「基地東側」），它問的是「那一段在基地的哪一邊」，不是「那一段朝哪裡」。
    """
    cx, cy = site_geom.centroid.x, site_geom.centroid.y
    px = sum(p[0] for p in pts) / len(pts)
    py = sum(p[1] for p in pts) / len(pts)
    brg = _compass_bearing(px - cx, py - cy)
    return brg, _compass_name(brg)


def _polygons(geom: BaseGeometry) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, MultiPolygon):
        return [g for g in geom.geoms if not g.is_empty]
    if isinstance(geom, Polygon):
        return [geom]
    return [g for g in getattr(geom, "geoms", []) if isinstance(g, Polygon) and not g.is_empty]


def _drop_hairline_parts(geom: BaseGeometry, min_width_m: float = _MIN_PHYSICAL_WIDTH_M) -> BaseGeometry:
    """剔除寬度不足 `min_width_m` 的細片（實體寬度過濾）。

    ★ 衍古〈幾何差集的隱形產物會翻轉法律判定〉：零寬度／公分級細縫的**面積是 0**
      但 bounds 一路伸到角落，對它做距離測試會量出「幻影臨路」。裁切（intersection）
      同樣會沿裁切邊界產生細片。這裡逐片以 `buffer(-w/2)` 是否為空判斷實體寬度，
      **保留通過者的原幾何**（不做 erode-then-dilate，那會把轉角磨圓而改變量到的路寬）。
    """
    keep = [p for p in _polygons(geom) if not p.buffer(-min_width_m / 2.0).is_empty]
    if not keep:
        return Polygon()
    return unary_union(keep)


def _local_road_width(road_geom: BaseGeometry, at: Point, outward_deg: float) -> float | None:
    """自邊界點沿外法向射線，量該方向上**與起點最近的那一段連續截線**長度＝該處路寬。

    ★ 取「最近的連續段」而非 `intersection.length`：射線 200 m 可能穿過本側道路後
      再穿到更外側的另一條路，兩段長度相加會把 40 m 的路量成 60 m。取最近段才是
      「該處」的路寬。
    """
    r = math.radians(outward_deg)
    ray = LineString([(at.x, at.y), (at.x + _WIDTH_RAY_M * math.cos(r), at.y + _WIDTH_RAY_M * math.sin(r))])
    inter = ray.intersection(road_geom)
    if inter.is_empty:
        return None
    parts = (
        list(inter.geoms)
        if inter.geom_type.startswith("Multi") or inter.geom_type == "GeometryCollection"
        else [inter]
    )
    parts = [g for g in parts if getattr(g, "length", 0.0) > 0.0]
    if not parts:
        return None
    nearest = min(parts, key=lambda g: g.distance(at))
    return nearest.length


# ---------------------------------------------------------------- 十三點：連接部分寬度


def neck_width(site_geom: BaseGeometry) -> tuple[float | None, str]:
    """審議規範**十三點**「形狀之連接部分最小寬度」的量測。

    回傳 `(寬度_m, 依據說明)`。

    演算法：對基地做逐步侵蝕（`buffer(-w/2)`，即以直徑 w 的圓做形態學侵蝕），
    找出最小的 w 使得

      (a) 侵蝕結果**分裂**成 ≥2 個**實質**部分 → 該 w 即狹頸寬度（真正的「連接部分」）；
      (b) 侵蝕結果**消失** → 基地不存在比 w 更窄的狹頸。此時回報該消失寬度，
          它是「任何連接部分寬度」的**保證下限**（若存在寬度 c 的狹頸，
          侵蝕必在 w≈c＜消失寬度時先分裂）。

    ★ 為什麼不用最小外接矩形短邊：那是**假性通過方向**的錯。兩個 200 m 圓塊以
      10 m 細頸相連的啞鈴，最小外接矩形短邊是 200 → 判「通過」，而真正的連接部分
      只有 10 m。實測本演算法對該啞鈴回 10.0、對 40 m 頸回 40.0。

    ★ 殘片護欄見 `_NECK_MIN_PART_AREA_M2`（**絕對**面積，不是基地面積的比例——
      比例門檻在大基地上會把真實的小分肢整片濾掉，方向是假性通過）。
    ★ 侵蝕的 `join_style` **明寫為 round**，見 `_EROSION_JOIN_STYLE`：mitre 會在
      善化案上得出 93.0 m 而非 138.0 m，差 45 公尺。

    ★ 分裂出的較小部分佔比過低時（`_NECK_SUSPECT_PART_RATIO`）**警示但不過濾**：
      取較嚴（較小）者以避免假性通過，並在 basis 要求人工覆核。

    ★ 基地本身不相連（MultiPolygon）時回 `(0.0, ...)`——十三點前段「應完整連接」
      已不成立，這不是「量不到」。
    """
    parts = _polygons(site_geom)
    if not parts:
        raise ReadingError("基地幾何為空，無法量測連接部分寬度。")
    if len(parts) > 1:
        return 0.0, (
            f"基地由 {len(parts)} 個**不相連**部分組成，十三點前段「申請變更之土地應完整"
            "連接」即不成立（連接部分寬度以 0 計）。若各部分係為既成道路或都市計畫道路"
            "所分隔，屬十三點後段之法定擬制「視同完整連接」，須由人工認定"
            "（`--connection-severed-by-road`），產線不得代為認定。"
        )

    site = parts[0]

    def probe(w: float) -> tuple[str, list[float]]:
        """回傳 (狀態, 各部分面積由大到小)。狀態：empty／split／one。"""
        eroded = site.buffer(-w / 2.0, join_style=_EROSION_JOIN_STYLE)
        if eroded.is_empty:
            return "empty", []
        areas = sorted((p.area for p in _polygons(eroded)), reverse=True)
        substantial = sum(1 for a in areas if a >= _NECK_MIN_PART_AREA_M2)
        return ("split" if substantial >= 2 else "one"), areas

    prev = 0.0
    w = _NECK_COARSE_STEP_M
    while w <= _NECK_MAX_M:
        state, _ = probe(w)
        if state in ("split", "empty"):
            lo, hi = prev, w
            while hi - lo > _NECK_PRECISION_M:
                mid = (lo + hi) / 2.0
                if probe(mid)[0] == "one":
                    lo = mid
                else:
                    hi = mid
            width = round(hi, 1)
            if state == "split":
                _, areas = probe(hi + _NECK_PRECISION_M)
                total = sum(areas) or 1.0
                second = areas[1] if len(areas) > 1 else 0.0
                basis = (
                    f"侵蝕分裂法：基地於寬度 {width:.1f} m 處分裂為 "
                    + " ＋ ".join(f"{a:,.1f} ㎡" for a in areas[:3])
                    + f"，該處即十三點所稱之「連接部分」"
                    f"（殘片門檻 {_NECK_MIN_PART_AREA_M2:,.0f} ㎡ 絕對面積，"
                    "用以排除邊界折點掐出的殘片）。"
                )
                if second / total < _NECK_SUSPECT_PART_RATIO:
                    basis += (
                        f"⚠ 較小部分僅佔侵蝕後總面積 {second / total:.1%}，"
                        "**可能是邊界折點掐出的殘片而非實質分肢**"
                        "（深度侵蝕任何非凸多邊形都會沿中軸分支斷開，那是形狀的骨架性質，"
                        "不是法律意義上的連接部分）。本產線取較嚴（較小）者以避免假性通過，"
                        "請人工覆核基地形狀是否確有此狹頸；若否，實際連接寬度會比本值更大。"
                    )
            else:
                basis = (
                    f"侵蝕未分裂即消失於寬度 {width:.1f} m：基地**無狹頸**，"
                    f"不存在比 {width:.1f} m 更窄的連接部分。本值為「任何連接部分寬度」"
                    "之保證下限，非實際存在的頸寬。"
                )
            return width, basis
        prev = w
        w += _NECK_COARSE_STEP_M
    return None, f"侵蝕法在 {_NECK_MAX_M:,.0f} m 內未分裂亦未消失，量測失敗，須人工判讀。"


# ---------------------------------------------------------------- 逐段邊界介面


def _classify_zone(zone: str) -> str:
    if _looks_like_road(zone):
        return "計畫道路"
    if any(h in zone for h in _COMMUNITY_ZONE_HINTS):
        return "既有社區"
    if "農業" in zone:
        return "農業區"
    if "工業" in zone:
        return "工業區"
    if any(h in zone for h in _WATER_ZONE_HINTS):
        return "公共水域"
    if any(h in zone for h in _GREEN_ZONE_HINTS):
        return "公共綠地"
    return "其他分區"


def _ring_segments(ring: LineString, seg_len: float = _SEG_LEN_M) -> list[LineString]:
    n = max(8, int(ring.length // seg_len))
    out = []
    for i in range(n):
        a = ring.interpolate(i / n, normalized=True)
        b = ring.interpolate((i + 1) / n, normalized=True)
        out.append(LineString([a, b]))
    return out


def measure_frontages(
    site_geom: BaseGeometry,
    zone_gdf: gpd.GeoDataFrame | None,
    road_local: BaseGeometry,
    *,
    zone_fields: tuple[str, ...] = ("zone", "zone_s"),
) -> tuple[list[Frontage], list[str]]:
    """逐段掃基地邊界，判讀每一段對到什麼；相鄰同類合併（**含首尾接回**）。

    ★ 首尾接回：邊界是環，第一段與最後一段在幾何上相鄰。不接回的話，一段跨越
      起點的介面會被切成兩筆（例如 904.8 m 的農業區介面變成 700 m ＋ 200 m 兩段），
      「最長介面」與「佔周長比例」全部失真，而兩筆加起來仍等於總長——看不出錯。
    """
    notes: list[str] = []
    polys = _polygons(site_geom)
    if not polys:
        raise ReadingError("基地幾何為空，無法判讀邊界介面。")
    if len(polys) > 1:
        notes.append(
            f"⚠ 基地由 {len(polys)} 個不相連部分組成：逐段介面判讀對各部分分別環繞，"
            "首尾接回僅在同一部分內進行；佔周長比例的分母為各部分周長之和。"
        )

    frontages: list[Frontage] = []
    for poly in polys:
        merged = _frontages_for_ring(site_geom, poly.exterior, zone_gdf, road_local, zone_fields)
        frontages.extend(merged)

    total = sum(p.exterior.length for p in polys)
    out: list[Frontage] = []
    for f in frontages:
        out.append(
            Frontage(
                kind=f.kind,
                zone=f.zone,
                length_m=f.length_m,
                perimeter_share=round(f.length_m / total, 4) if total > 0 else 0.0,
                compass=f.compass,
                bearing_deg=f.bearing_deg,
                mid=f.mid,
                segment_count=f.segment_count,
                road_width_m=f.road_width_m,
                road_width_min_m=f.road_width_min_m,
                road_width_max_m=f.road_width_max_m,
                road_width_dispersed=f.road_width_dispersed,
                boundary=f.boundary,
            )
        )
    measured = sum(f.length_m for f in out)
    if total > 0 and measured / total < 0.97:
        notes.append(
            f"⚠ 逐段介面長度合計 {measured:,.1f} m 僅為邊界周長 {total:,.1f} m 的 "
            f"{measured / total:.1%}，落差超過 3%——可能有邊界段落未被判讀，請覆核。"
        )
    return out, notes


def _frontages_for_ring(
    site_geom: BaseGeometry,
    ring: LineString,
    zone_gdf: gpd.GeoDataFrame | None,
    road_local: BaseGeometry,
    zone_fields: tuple[str, ...],
) -> list[Frontage]:
    segs = _ring_segments(ring)
    raw: list[dict] = []
    for seg in segs:
        out_deg = _outward_normal_deg(site_geom, seg)
        r = math.radians(out_deg)
        mid = seg.interpolate(0.5, normalized=True)
        probe = Point(
            mid.x + _ACCESS_PROBE_M * math.cos(r),
            mid.y + _ACCESS_PROBE_M * math.sin(r),
        )

        kind, zone, width = "未對到圖資", "", None
        if not road_local.is_empty and road_local.distance(probe) < _ACCESS_HIT_M:
            kind, zone = "計畫道路", "計畫道路用地"
            width = _local_road_width(road_local, mid, out_deg)
        elif zone_gdf is not None and not zone_gdf.empty:
            hit = zone_gdf[zone_gdf.geometry.distance(probe) < _ACCESS_HIT_M]
            if len(hit):
                zone = _zone_value(hit.iloc[0], *zone_fields)
                kind = _classify_zone(zone)
        raw.append(
            {
                # ★ 以段的**弦長**計長（LineString 兩端點連線）。這是善化案使用者
                #   已逐項確認的口徑（西北 153.7 m、東側 904.8 m ＝ 周長 63.2%），
                #   對隔離綠帶這種近似直帶的量體也是較貼近的量。弦長合計會略小於
                #   真實弧長（善化 1,403.3 m vs 1,430.7 m，98.1%），故 measure_frontages
                #   另以 97% 為界檢查覆蓋率，落差過大才是漏判。
                "kind": kind,
                "zone": zone,
                "length_m": seg.length,
                "mid": (mid.x, mid.y),
                "width": width,
                "seg": seg,
            }
        )

    groups: list[dict] = []
    for s in raw:
        if groups and groups[-1]["kind"] == s["kind"] and groups[-1]["zone"] == s["zone"]:
            g = groups[-1]
        else:
            groups.append({"kind": s["kind"], "zone": s["zone"], "length_m": 0.0,
                           "segs": 0, "pts": [], "widths": [], "lines": []})
            g = groups[-1]
        g["length_m"] += s["length_m"]
        g["segs"] += 1
        g["pts"].append(s["mid"])
        g["lines"].append(s["seg"])
        if s["width"] is not None:
            g["widths"].append(s["width"])

    if len(groups) > 1 and groups[0]["kind"] == groups[-1]["kind"] and groups[0]["zone"] == groups[-1]["zone"]:
        tail = groups.pop()
        groups[0]["length_m"] += tail["length_m"]
        groups[0]["segs"] += tail["segs"]
        groups[0]["pts"] = tail["pts"] + groups[0]["pts"]
        groups[0]["widths"] = tail["widths"] + groups[0]["widths"]
        # ★ 線也要一起接回，且順序必須是「尾段在前」——`linemerge` 只有在相鄰
        #   端點真的相接時才會併成一條，順序錯了會得到兩條 LineString，
        #   而 06R 拿它去沿線取出入口位置時，比例位置就會落在錯的地方。
        groups[0]["lines"] = tail["lines"] + groups[0]["lines"]

    out: list[Frontage] = []
    for g in groups:
        brg, name = _compass_of_points(site_geom, g["pts"])
        ws = g["widths"]
        width = round(statistics.median(ws), 1) if ws else None
        wmin = round(min(ws), 1) if ws else None
        wmax = round(max(ws), 1) if ws else None
        dispersed = bool(ws) and width is not None and width > 0 and (
            max(ws) / width > _WIDTH_DISPERSION_RATIO or width / max(min(ws), 1e-9) > _WIDTH_DISPERSION_RATIO
        )
        px = sum(p[0] for p in g["pts"]) / len(g["pts"])
        py = sum(p[1] for p in g["pts"]) / len(g["pts"])
        out.append(
            Frontage(
                kind=g["kind"],
                zone=g["zone"],
                length_m=round(g["length_m"], 1),
                perimeter_share=0.0,  # 由 measure_frontages 以總周長回填
                compass=name,
                bearing_deg=round(brg, 1),
                mid=(round(px, 1), round(py, 1)),
                segment_count=g["segs"],
                road_width_m=width,
                road_width_min_m=wmin,
                road_width_max_m=wmax,
                road_width_dispersed=dispersed,
                boundary=linemerge(g["lines"]) if g["lines"] else None,
            )
        )
    return out


def longest_access_frontage(
    reading: SiteReading, min_road_width_m: float
) -> tuple[float | None, str]:
    """臨**寬度 ≥`min_road_width_m` 計畫道路**之**最長單一連續**邊界段長度。

    回 `(長度, 依據字串)`；沒有任何合格段時回 `(None, 理由)`——**不回 0.0**。
    0.0 的語意是「量過且為零」，那與「這條規定不適用／量不到」是兩件事。

    ★ 這是 **Layer 2**（善化四通 2(3)「其連接部分不小於 100 公尺，且應完整連接」）
      的量值，**不是** Layer 1 十三點的頸部寬度。兩者量的是不同對象；
      共用一個欄位就等於把兩個條文合併。

    ★ 兩個子決定（`layer2_善化都市計畫.yaml` 的 `子決定_多段臨路如何合計`）：
      ①**取最長的單一連續段，不加總**——依原款末句「且應完整連接」；
        否則三段各 40 公尺的零星臨路會合計成 120 公尺而通過。
      ②**僅計臨寬度 ≥15 公尺計畫道路者**——同款前半之限定。
      ⚠ 善化案只有一段臨路（153.7 公尺），**該案無法驗證這兩個子決定**，
        由合成幾何測試釘住。

    ★ 「連續」以**邊界線的連通零件**判定，不是以判讀的介面分組判定：
      同一組介面的邊界線可能是不相接的兩段（判讀依「相鄰同類」合併，
      而首尾接回只在同一個環內進行）。拿分組長度當連續段長度會高估。
    """
    if reading is None or not reading.access_frontages:
        return None, "查無臨計畫道路之邊界段，Layer 2 連接部分長度無量值。"
    合格: list[tuple[float, Frontage]] = []
    不合格: list[str] = []
    for f in reading.access_frontages:
        if f.road_width_m is None:
            不合格.append(f"{f.compass}側 {f.length_m:,.1f} m（該處路寬未量得）")
            continue
        if f.road_width_m < min_road_width_m:
            不合格.append(
                f"{f.compass}側 {f.length_m:,.1f} m（該處路寬 {f.road_width_m:,.1f} m "
                f"< {min_road_width_m:g} m）"
            )
            continue
        if f.boundary is None:
            不合格.append(f"{f.compass}側 {f.length_m:,.1f} m（缺邊界線幾何）")
            continue
        for part in _line_parts(f.boundary):
            合格.append((part.length, f))
    if not 合格:
        return None, (
            f"無臨寬度 ≥{min_road_width_m:g} 公尺計畫道路之邊界段"
            + ("；已排除：" + "、".join(不合格) if 不合格 else "")
            + "。Layer 2 連接部分長度無量值（≠ 為零）。"
        )
    合格.sort(key=lambda t: (-round(t[0], 6), t[1].compass))
    best_len, best_f = 合格[0]
    basis = (
        f"取最長的**單一連續**臨路段：{best_f.compass}側 {best_len:,.1f} m"
        f"（該處劃設路寬 {best_f.road_width_m:,.1f} m ≥ {min_road_width_m:g} m）。"
        f"合格段共 {len(合格)} 段"
        + ("（長度：" + "、".join(f"{L:,.1f}" for L, _ in 合格[:5]) + " m）" if len(合格) > 1 else "")
        + "。★ **不加總**：依善化四通 2(3) 末句「且應完整連接」，"
        "三段各 40 公尺的零星臨路不得合計成 120 公尺而通過。"
        + ("　已排除：" + "、".join(不合格) + "。" if 不合格 else "")
    )
    return round(best_len, 1), basis


def _line_parts(geom: BaseGeometry) -> list[LineString]:
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    out: list[LineString] = []
    for g in getattr(geom, "geoms", ()):
        out.extend(_line_parts(g))
    return out


# ---------------------------------------------------------------- 既有街道端頭


def find_street_ends(site_geom: BaseGeometry, road_local: BaseGeometry) -> list[StreetEnd]:
    """既有街道**端頭**：計畫道路距基地 3~60 m 之局部極小點。

    那是「現況街道走到這裡就停了」的位置，也就是道路系統延伸接入基地的候選點
    （二十七點：道路系統應串聯既有社區）。實測善化案西側 33.7 m 即為既有街道端頭。

    ★ 為什麼要取**局部極小**而不是「最近距離」：一個基地周邊可能有數個端頭
      （不同方向的街道各自到底），只取全域最近的一個會漏掉其餘接點。
    ★ 為什麼不能以「道路多邊形的分片」找：整個計畫區路網 dissolve 成一筆，
      端頭與臨路面屬同一個多邊形，分片找不出來。
    """
    if road_local.is_empty:
        return []
    ends: list[StreetEnd] = []
    for poly in _polygons(site_geom):
        ring = poly.exterior
        n = max(8, int(ring.length / _STREET_END_SAMPLE_M))
        dists = []
        pts = []
        for i in range(n):
            p = ring.interpolate(i / n, normalized=True)
            pts.append(p)
            dists.append(road_local.distance(p))
        for i in range(n):
            prev, cur, nxt = dists[i - 1], dists[i], dists[(i + 1) % n]
            if not (_STREET_END_MIN_M < cur <= _STREET_END_MAX_M):
                continue
            if not (cur < prev and cur <= nxt):
                continue
            p = pts[i]
            cx, cy = site_geom.centroid.x, site_geom.centroid.y
            brg = _compass_bearing(p.x - cx, p.y - cy)
            ends.append(
                StreetEnd(
                    distance_m=round(cur, 1),
                    bearing_deg=round(brg, 1),
                    compass=_compass_name(brg),
                    at=(round(p.x, 1), round(p.y, 1)),
                    source="計畫道路用地（都市計畫分區 shp，裁切至基地周邊）",
                )
            )
    # 同一端頭可能被相鄰取樣點重複命中，依位置去重（1 m 網格）。
    dedup: dict[tuple[int, int], StreetEnd] = {}
    for e in ends:
        key = (int(e.at[0]), int(e.at[1]))
        if key not in dedup or e.distance_m < dedup[key].distance_m:
            dedup[key] = e
    return sorted(dedup.values(), key=lambda e: e.distance_m)


# ---------------------------------------------------------------- 灌溉／排水渠道


def read_channels(site_geom: BaseGeometry, paths: DataPaths) -> tuple[list[Channel], list[str]]:
    """灌溉渠道與排水渠道，**分開**判讀。名稱取 `sys_cns`，禁用 `stn_cns`。"""
    notes: list[str] = []
    try:
        base = paths.layer("農田水利灌排")
    except DataPathError as e:
        return [], [f"⚠ 農田水利灌排圖層不可用：{e}——灌溉／排水渠道判讀本次未執行（非「查無渠道」）。"]

    minx, miny, maxx, maxy = site_geom.bounds
    bbox = (minx - _CHANNEL_SEARCH_M, miny - _CHANNEL_SEARCH_M,
            maxx + _CHANNEL_SEARCH_M, maxy + _CHANNEL_SEARCH_M)
    cx, cy = site_geom.centroid.x, site_geom.centroid.y

    out: list[Channel] = []
    for kind, rel in _CHANNEL_SUB_SHPS:
        shp = base / rel
        if not shp.exists():
            notes.append(f"⚠ {kind}子圖層不存在：{shp}——該類渠道本次未判讀（非「查無」）。")
            continue
        try:
            gdf = gpd.read_file(shp, bbox=bbox)
        except Exception as e:  # noqa: BLE001
            notes.append(f"⚠ {kind}讀檔失敗（{type(e).__name__}: {e}）——該類渠道本次未判讀。")
            continue
        found = 0
        for _, row in gdf.iterrows():
            geom = row.geometry
            if geom is None or geom.is_empty:
                continue
            dist = geom.distance(site_geom)
            if dist > _CHANNEL_SEARCH_M:
                continue
            # ★ 名稱一律走 context 的單一實作（只取 `sys_cns`，禁用 `stn_cns`）。
            name = _channel_name(row)
            cls = _first_field(row, _CHANNEL_CLASS_FIELDS)
            # 方位取渠道上**距基地最近**的那一點相對基地重心的方位角。
            # ★ 不用 `interpolate(project(centroid))`：那是「參數投影最近點」，
            #   對彎折的長渠道會落在別的位置上，方位就跟著錯（實測東側 24.6 m 的
            #   排水渠道被標成東北）。
            rep = nearest_points(site_geom, geom)[1]
            brg = _compass_bearing(rep.x - cx, rep.y - cy)
            out.append(
                Channel(
                    kind=kind,
                    name=name,
                    channel_class=cls,
                    distance_m=round(dist, 1),
                    bearing_deg=round(brg, 1),
                    compass=_compass_name(brg),
                    geom=geom,
                )
            )
            found += 1
        if found == 0:
            notes.append(f"基地 {_CHANNEL_SEARCH_M:.0f} 公尺範圍內查無{kind}。")
    return sorted(out, key=lambda c: (c.kind, c.distance_m)), notes


# ---------------------------------------------------------------- OSM


def _wgs84_bbox(site_geom: BaseGeometry, margin_m: float) -> tuple[float, float, float, float]:
    from pyproj import Transformer

    tf = Transformer.from_crs("EPSG:3826", "EPSG:4326", always_xy=True)
    minx, miny, maxx, maxy = site_geom.buffer(margin_m).bounds
    lon0, lat0 = tf.transform(minx, miny)
    lon1, lat1 = tf.transform(maxx, maxy)
    return (lat0, lon0, lat1, lon1)


def fetch_overpass(bbox_wgs84: tuple[float, float, float, float]) -> tuple[dict | None, list[str]]:
    """向 Overpass 取 `highway=*`，主端點失敗即換鏡像。

    回傳 `(資料 or None, 各端點嘗試結果)`。**任何失敗都留痕**——不得靜默降級成
    「查無 OSM 道路」，那與「OSM 真的沒有道路」在報告上長得一模一樣。

    ★★ **回 0 筆 ≠ 該地沒有道路。** 2026-09-01 實測踩到：主端點失敗後換到
       `overpass.osm.ch`，它以 **HTTP 200 回 0 個 element**（同一個 bbox 主端點回
       56 條）。若把它當成成功，判讀會報告「OSM 範圍內查無自行車道／綠道」——
       而善化案東北 17.2 公尺就有山海圳綠道，**正是本票要修的那個錯誤**，
       只是這次由鏡像的空回應重新製造出來。
       故：**0 筆一律視為該端點不可用，換下一個鏡像**；全部端點都回 0 筆時回
       `None`（＝取得失敗），不回「查無」。臺灣的開發基地周邊 highway 為 0 筆
       幾乎不可能為真，判成服務異常才是安全方向。
    """
    lat0, lon0, lat1, lon1 = bbox_wgs84
    query = (
        f"[out:json][timeout:60];"
        f"way[highway]({lat0:.6f},{lon0:.6f},{lat1:.6f},{lon1:.6f});"
        f"out geom tags;"
    )
    attempts: list[str] = []
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            req = urllib.request.Request(
                endpoint,
                data=query.encode("utf-8"),
                # ★ User-Agent 必須是 **ASCII**：urllib 以 latin-1 編 header，
                #   中文會拋 UnicodeEncodeError，而它會被下面的 except 吞成
                #   「該端點失敗」——三個鏡像全部「失敗」，看起來像網路不通。
                #   2026-08-31 實測踩過（原字串含「土地使用計畫產線」）。
                headers={"User-Agent": "landuse-plan-04b/1.0 (+urban-plan pipeline)"},
            )
            with urllib.request.urlopen(req, timeout=_OVERPASS_TIMEOUT_S) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            n = len(payload.get("elements") or ())
            if n == 0:
                # ★ 見 docstring：0 筆視為該端點不可用，不是「該地沒有道路」。
                attempts.append(f"{endpoint}：HTTP 200 但回 0 條 highway（視為該端點不可用，換鏡像）")
                continue
            attempts.append(f"{endpoint}：取得 {n} 條 highway")
            return payload, attempts
        except urllib.error.HTTPError as e:
            attempts.append(f"{endpoint}：HTTP {e.code}")
        except Exception as e:  # noqa: BLE001 — 逾時／DNS／JSON 皆歸為該端點失敗
            attempts.append(f"{endpoint}：{type(e).__name__}: {e}")
    return None, attempts


_OSM_CACHE_SCHEMA = "osm-overpass-cache/v1"


def _bbox_key(bbox_wgs84: tuple[float, float, float, float]) -> str:
    """快取鍵＝送給 Overpass 的那串座標本身（同 6 位小數）。

    ★ 必須與 `fetch_overpass` 的 query 用**同一個格式**：鍵若比 query 粗，
      兩個不同基地會撞同一鍵，於是 B 案讀到 A 案的 OSM——**判讀會照常產出、
      沒有任何錯誤訊息**，正是本產線最怕的那種錯。
    """
    lat0, lon0, lat1, lon1 = bbox_wgs84
    return f"{lat0:.6f},{lon0:.6f},{lat1:.6f},{lon1:.6f}"


def cached_overpass(cache_path, fetcher=fetch_overpass, *, refresh: bool = False):
    """把 Overpass 回應按案件快取，包成一個 fetcher 回傳。

    為什麼要有這層：Overpass 是**不穩定的外部服務**（實測主端點 504、鏡像以
    HTTP 200 回 0 筆）。沒有快取時，同一個案子重跑兩次可能一次有山海圳綠道、
    一次沒有——而「沒有」是降級不是事實，於是**產線的產出不可複現**，
    審議答詢時無法回答「你這張判讀圖是依據什麼畫的」。

    紀律三條，每一條都是為了避免無聲錯誤：

    1. **只快取成功的回應。** 取得失敗不寫快取——否則一次網路不通會把
       「查無綠道」凍結成永久事實。
    2. **鍵為 bbox 本身**（見 `_bbox_key`）：基地換了就是 cache miss，
       不會安靜地拿別的基地的路網來用。
    3. **命中一律留痕**：回傳的 attempts 末項寫明「自快取」與**原始取得時間**，
       它會成為 `SiteReading.osm_status` 進報告與 run_state。快取可能過時
       （OSM 是活的圖資），所以看報告的人必須看得到這是幾號取的。

    `refresh=True` 強制重新取得（取得成功才覆寫快取；失敗時**回退用舊快取**，
    因為舊資料仍優於「沒有資料」，但留痕會說明是回退）。
    """
    cache_path = Path(cache_path)

    def _read_cache() -> dict | None:
        try:
            d = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — 快取壞掉就當沒有，不讓它擋住判讀
            return None
        if not isinstance(d, dict) or d.get("schema") != _OSM_CACHE_SCHEMA:
            return None
        return d

    def _fetch(bbox_wgs84: tuple[float, float, float, float]):
        key = _bbox_key(bbox_wgs84)
        cached = _read_cache()
        hit = cached if cached is not None and cached.get("bbox_key") == key else None

        if hit is not None and not refresh:
            payload = hit.get("payload")
            n = len(((payload or {}).get("elements")) or ())
            return payload, [
                f"自快取（{cache_path.name}，原始取得時間 {hit.get('fetched_at', '未記錄')}）"
                f"：{n} 條 highway"
            ]

        payload, attempts = fetcher(bbox_wgs84)
        if payload is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(
                    {
                        "schema": _OSM_CACHE_SCHEMA,
                        "bbox_key": key,
                        "fetched_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "endpoint": attempts[-1] if attempts else "",
                        "payload": payload,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return payload, attempts

        if hit is not None:
            # 取得失敗但手上有同 bbox 的舊快取：用它，並且說清楚是回退。
            old = hit.get("payload")
            n = len(((old or {}).get("elements")) or ())
            return old, list(attempts) + [
                f"⚠ 本次取得失敗，**回退**用快取（{cache_path.name}，"
                f"原始取得時間 {hit.get('fetched_at', '未記錄')}）：{n} 條 highway"
            ]
        return None, attempts

    return _fetch


def read_osm(
    site_geom: BaseGeometry,
    *,
    fetcher=fetch_overpass,
) -> tuple[list[OsmWay], list[str], str]:
    """OSM 現況道路：名稱、層級、ref、距基地距離與方位。

    回傳 `(ways, notes, status)`。`status` 一律寫進報告與 run_state。
    """
    from pyproj import Transformer

    bbox = _wgs84_bbox(site_geom, _OSM_SEARCH_M)
    payload, attempts = fetcher(bbox)
    if payload is None:
        all_empty = bool(attempts) and all("回 0 條" in a for a in attempts)
        extra = (
            "★ 全部端點皆以 HTTP 200 回 **0 條 highway**：臺灣的開發基地周邊不可能"
            "真的沒有任何道路，本產線判成**服務異常**而非「查無」——把它當成查無，"
            "報告就會漏掉綠道等藍綠帶串聯對象（本票要修的正是這種漏掉）。"
            if all_empty else ""
        )
        return [], [
            "⚠ OSM（Overpass）取得失敗，本次判讀**沒有**現況街道名稱與層級、"
            "**也沒有**綠道（自行車道）資訊——這不是「周邊查無街道或綠道」。"
            + extra
            + "已嘗試端點：" + "；".join(attempts),
        ], "取得失敗（已降級，見備註）"

    back = Transformer.from_crs("EPSG:4326", "EPSG:3826", always_xy=True)
    cx, cy = site_geom.centroid.x, site_geom.centroid.y
    ways: list[OsmWay] = []
    for el in payload.get("elements") or ():
        coords = el.get("geometry") or []
        if len(coords) < 2:
            continue
        tags = el.get("tags") or {}
        highway = str(tags.get("highway") or "")
        if not highway:
            continue
        line = LineString([back.transform(p["lon"], p["lat"]) for p in coords])
        dist = line.distance(site_geom)
        # 方位同渠道：取該路線上距基地最近的一點（不用參數投影最近點）。
        rep = nearest_points(site_geom, line)[1]
        brg = _compass_bearing(rep.x - cx, rep.y - cy)
        ways.append(
            OsmWay(
                name=str(tags.get("name") or "").strip() or UNNAMED,
                highway=highway,
                ref=str(tags.get("ref") or "").strip(),
                distance_m=round(dist, 1),
                bearing_deg=round(brg, 1),
                compass=_compass_name(brg),
                geom=line,
            )
        )
    ways.sort(key=lambda w: w.distance_m)
    named = sum(1 for w in ways if w.name != UNNAMED)
    notes = [
        f"OSM 取得 {len(ways)} 條 highway、{named} 條具名稱（來源：{attempts[-1]}）。" + OSM_CAVEAT
    ]
    if len(attempts) > 1:
        notes.append("⚠ Overpass 主端點失敗、已換鏡像：" + "；".join(attempts[:-1]))
    return ways, notes, attempts[-1]


# ---------------------------------------------------------------- 主入口


def _load_local_zoning(
    site_geom: BaseGeometry, paths: DataPaths
) -> tuple[gpd.GeoDataFrame | None, list[str], str]:
    """回傳 `(gdf, notes, 降級原因)`。降級原因為空字串＝正常取得。

    ★ 「圖層不可用／讀檔失敗」與「圖層可用但範圍內查無圖徵」必須分開講：
      前者是本次少做了一件事（要修環境），後者是事實（基地可能不在都市計畫區內）。
      寫成同一句降級訊息，使用者無從判斷該修什麼。
    """
    try:
        path = paths.layer("都市計畫分區")
    except DataPathError as e:
        return None, [
            f"⚠ 都市計畫分區圖層不可用：{e}——邊界介面與臨路判讀本次**未執行**。"
        ], "都市計畫分區圖層不可用，邊界介面與臨路判讀未執行"
    minx, miny, maxx, maxy = site_geom.bounds
    bbox = (minx - _ROAD_CLIP_M - 50, miny - _ROAD_CLIP_M - 50,
            maxx + _ROAD_CLIP_M + 50, maxy + _ROAD_CLIP_M + 50)
    try:
        gdf = gpd.read_file(path, bbox=bbox)
    except Exception as e:  # noqa: BLE001
        return None, [
            f"⚠ 都市計畫分區讀檔失敗（{type(e).__name__}: {e}）——邊界介面與臨路判讀本次**未執行**。"
        ], "都市計畫分區讀檔失敗，邊界介面與臨路判讀未執行"
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    if gdf.empty:
        return None, [
            "⚠ 基地周邊查無都市計畫分區圖徵：基地可能不在都市計畫區內，或超出本機圖資"
            "涵蓋範圍。★ 這是**判讀後的事實**，不是判讀未執行——但本機 shp 為 2019 版，"
            "新訂都市計畫在此不會有圖徵，仍須人工覆核。"
        ], ""
    return gdf, [
        "邊界介面與計畫道路採**本機 2019 舊版、粗版**"
        "`全台都市計畫土地使用分區.shp`：截角與細長道路會判錯，"
        "涉及法定幾何門檻（十三、十四、二十六）之判定須以縣市都發局正式圖資或實測覆核。"
    ], ""


def read_surroundings(
    site: Site,
    paths: DataPaths | None = None,
    *,
    use_osm: bool = True,
    osm_fetcher=fetch_overpass,
    # ticket 04b 後補：Overpass 回應的案件快取路徑。給值即啟用（見 `cached_overpass`），
    # 目的是讓同一案件重跑可複現——Overpass 不穩，兩次跑出不同判讀圖無法答詢。
    osm_cache=None,
    osm_refresh: bool = False,
) -> SiteReading:
    """基地周邊條件判讀主入口 — 產出**決定性事實**。

    `paths=None` 時回一個全空判讀（誠實空值，不臆測），沿用 ticket 01 立下的紀律。
    """
    if osm_cache is not None:
        osm_fetcher = cached_overpass(osm_cache, osm_fetcher, refresh=osm_refresh)
    site_geom = site.geom
    if site_geom is None or site_geom.is_empty:
        raise ReadingError("基地幾何為空，無法判讀。")

    boundary_length = sum(p.exterior.length for p in _polygons(site_geom))

    if paths is None:
        return SiteReading(
            site_area_m2=round(site.area_m2, 2),
            boundary_length_m=round(boundary_length, 1),
            notes=(
                "⚠ 資料層路徑未提供（--skip-path-check 或呼叫端未載入）：本次**未執行**"
                "周邊條件判讀，所有欄位均為空值，不得誤讀為「周邊查無計畫道路／渠道／綠道」。",
            ),
            degradations=("資料層未載入，判讀全數未執行",),
        )

    notes: list[str] = []
    degradations: list[str] = []

    zone_gdf, zone_notes, zone_degradation = _load_local_zoning(site_geom, paths)
    notes.extend(zone_notes)
    if zone_degradation:
        degradations.append(zone_degradation)

    # ── 計畫道路：★ 裁到基地周邊再用
    road_local = Polygon()
    if zone_gdf is not None:
        road_polys = [
            g for z, g in zip(zone_gdf["zone"], zone_gdf.geometry)
            if g is not None and not g.is_empty and _looks_like_road(str(z))
        ]
        if road_polys:
            road_all = unary_union(road_polys)
            clipped = road_all.intersection(site_geom.buffer(_ROAD_CLIP_M))
            road_local = _drop_hairline_parts(clipped)
            notes.append(
                f"計畫道路：全計畫區道路用地 {road_all.area:,.0f} ㎡（dissolve 後 "
                f"{len(road_polys)} 筆）裁切至基地周邊 {_ROAD_CLIP_M:.0f} m 後為 "
                f"{road_local.area:,.0f} ㎡，據此還原局部路網與該處路寬。"
                "★ 全計畫區路網 dissolve 成一筆並非放棄的理由。"
            )
        else:
            notes.append("⚠ 基地周邊查無計畫道路用地分區（本機 shp）。")

    frontages: list[Frontage] = []
    if zone_gdf is not None:
        frontages, fnotes = measure_frontages(site_geom, zone_gdf, road_local)
        notes.extend(fnotes)

    access = tuple(f for f in frontages if f.kind == "計畫道路")
    primary = max(access, key=lambda f: f.length_m) if access else None
    access_width = primary.road_width_m if primary else None
    if access:
        notes.append(ROAD_WIDTH_CAVEAT)
        for f in access:
            if f.road_width_dispersed:
                notes.append(
                    f"⚠ {f.compass}側臨路段路寬取樣離散"
                    f"（最小 {f.road_width_min_m}／中位 {f.road_width_m}／最大 {f.road_width_max_m} m）："
                    "射線取基地邊界法向，於角隅處會沿道路軸拉長（衍古工程教訓：8 m 鄉道曾量出 "
                    "22.48 m）。本值降為初判，須人工覆核。"
                )
    else:
        notes.append(
            "⚠⚠ 基地**無**臨計畫道路之邊界段。依 `基地判讀規則.yaml`「出入口」（法條級，"
            "審議規範十四點）主要出入口只能開設於臨計畫道路之邊界段，本案型於此圖資下"
            "**無法成立**；且不得以「現況有路可通」替代（現況農路或社區巷弄不是計畫道路）。"
            "★ 本產線**不在此硬錯**：本機分區 shp 為 2019 粗版，細長道路會判錯，"
            "以圖資缺漏觸發硬錯屬假性硬錯（使用者會去改一個沒壞的東西）。"
            "十四點因此回「未完成判定」，Gate 結論不會通過——安全網在判準層而非此處。"
        )
        degradations.append("查無臨計畫道路邊界段（十四點無量值）")

    connection_width, connection_basis = neck_width(site_geom)

    street_ends = tuple(find_street_ends(site_geom, road_local))
    if not street_ends and not road_local.is_empty:
        notes.append(
            f"基地 {_STREET_END_MIN_M:.0f}~{_STREET_END_MAX_M:.0f} 公尺範圍內查無既有街道端頭"
            "（計畫道路距基地之局部極小）。"
        )

    channels, cnotes = read_channels(site_geom, paths)
    notes.extend(cnotes)
    if any(n.startswith("⚠") for n in cnotes):
        degradations.append("灌溉／排水渠道判讀部分未執行")

    osm_ways: tuple[OsmWay, ...] = ()
    greenways: tuple[OsmWay, ...] = ()
    osm_status = "未查詢"
    if use_osm:
        ways, onotes, osm_status = read_osm(site_geom, fetcher=osm_fetcher)
        notes.extend(onotes)
        osm_ways = tuple(ways)
        greenways = tuple(w for w in ways if w.highway in _GREENWAY_HIGHWAYS)
        if not ways:
            degradations.append("OSM 未取得（現況街道名稱／層級與綠道均缺）")
        elif not greenways:
            notes.append("OSM 範圍內查無自行車道／綠道（`highway=cycleway`）。")
    else:
        notes.append(
            "⚠ 本次執行停用 OSM 查詢（use_osm=False）：現況街道名稱與層級、綠道"
            "（藍綠帶串聯對象）均未判讀。本機「市區道路（路街／巷弄）」圖層在部分地區"
            "為 0 筆（善化一帶實測即是），**不可**據以判定「無既有街道」。"
        )
        degradations.append("OSM 查詢已停用")

    # ── 排水出口側：★ 判讀規則 YAML `drainage_outlet`（使用者專業判斷級）
    if primary is not None:
        outlet_compass = primary.compass
        outlet_basis = (
            f"臨計畫道路側（{primary.compass}，{primary.length_m:,.1f} m）。"
            "依 `基地判讀規則.yaml` `drainage_outlet`（**使用者專業判斷**級，"
            "優先於設計判斷）：開發後排水**不得排入農業灌溉渠道**，須排往道路側溝，"
            "故滯洪設施與排水出口應配置於臨計畫道路側。"
            "★ **本條不得依圖資改寫**——圖資會指向鄰近的排水渠道側，那是相反的方向："
            "縱使鄰近排水渠道，若須跨越農地到達，亦涉搭排同意與用地取得，非可行路徑。"
        )
        nearest_drain = next((c for c in channels if c.kind == "排水渠道"), None)
        nearest_irrig = next((c for c in channels if c.kind == "灌溉渠道"), None)
        if nearest_drain is not None and nearest_drain.compass != outlet_compass:
            outlet_basis += (
                f"（本案圖資實況：最近排水渠道位於{nearest_drain.compass}側 "
                f"{nearest_drain.distance_m:.1f} m"
                + (
                    f"、灌溉渠道{nearest_irrig.compass}側 {nearest_irrig.distance_m:.1f} m"
                    if nearest_irrig is not None else ""
                )
                + "——與判讀結論方向不同，係規則刻意覆蓋圖資，非判讀錯誤。）"
            )
    else:
        outlet_compass = None
        outlet_basis = (
            "⚠ 無臨計畫道路側，排水出口側**無法判定**（不得預設任一方位）。"
            "依 `drainage_outlet` 規則，道路側溝是唯一受納路徑；無臨路段即須人工"
            "確認可行的受納水體與搭排同意可能性。"
        )

    # ── 隔離綠帶義務側（二十六點）
    obliged = tuple(f for f in frontages if f.kind in _GREENBELT_OBLIGED_KINDS)
    exempt = tuple(f for f in frontages if f.kind in _GREENBELT_EXEMPT_KINDS)
    gb_len = round(sum(f.length_m for f in obliged), 1)
    gb_area = round(gb_len * _GREENBELT_WIDTH_M, 1)
    gb_share = round(gb_area / site.area_m2, 4) if site.area_m2 > 0 else None
    if obliged:
        notes.append(
            f"隔離綠帶義務側：毗鄰農業區之邊界段共 {gb_len:,.1f} m"
            f"（佔周長 {gb_len / boundary_length:.1%}）；依審議規範二十六點以 "
            f"{_GREENBELT_WIDTH_M:.0f} m 寬計，面積 {gb_area:,.1f} ㎡"
            + (f"＝基地 {gb_share:.2%}。" if gb_share is not None else "。")
            + "★ 隔離綠帶編為「綠地」用地者計入三十六點分子"
            "（`基地判讀規則.yaml`「隔離綠帶」編定條，使用者專業判斷級）。"
        )
    else:
        notes.append("基地無毗鄰農業區之邊界段，二十六點隔離綠帶義務側為 0。")
    if exempt:
        notes.append(
            "二十六點但書候選（面臨永久性公共綠地空地或公共水域）："
            + "、".join(f"{f.compass}側{f.zone} {f.length_m:,.1f} m" for f in exempt)
            + "。★ 但書之**認定**須人工確認該綠地／水域是否具隔離功能且為永久性，"
            "產線不得代為豁免。"
        )

    zone_polys = ()
    if zone_gdf is not None:
        clip = site_geom.buffer(_ROAD_CLIP_M)
        zp = []
        for z, g in zip(zone_gdf["zone"], zone_gdf.geometry):
            if g is None or g.is_empty:
                continue
            piece = g.intersection(clip)
            if piece.is_empty:
                continue
            zp.append({"zone": str(z), "geom": piece})
        zone_polys = tuple(zp)

    return SiteReading(
        site_area_m2=round(site.area_m2, 2),
        boundary_length_m=round(boundary_length, 1),
        frontages=tuple(frontages),
        access_frontages=access,
        primary_access=primary,
        access_road_width_m=access_width,
        connection_width_m=connection_width,
        connection_width_basis=connection_basis,
        street_ends=street_ends,
        channels=tuple(channels),
        osm_ways=osm_ways,
        greenways=greenways,
        osm_status=osm_status,
        drainage_outlet_compass=outlet_compass,
        drainage_outlet_basis=outlet_basis,
        greenbelt_frontages=obliged,
        greenbelt_exempt_frontages=exempt,
        greenbelt_length_m=gb_len,
        greenbelt_area_m2=gb_area,
        greenbelt_share_of_site=gb_share,
        road_local=road_local if not road_local.is_empty else None,
        zone_polys=zone_polys,
        notes=tuple(n for n in notes if n),
        degradations=tuple(degradations),
    )


# ---------------------------------------------------------------- 序列化


def reading_to_dict(reading: SiteReading, *, with_geometry: bool = True) -> dict:
    """判讀結果 → 可 JSON 化的 dict。`with_geometry=False` 供 run_state 用
    （只留決定性事實的純量，不塞 WKT）。"""

    def frontage(f: Frontage) -> dict:
        d = {
            "介面": f.kind, "分區": f.zone, "長度_m": f.length_m,
            "佔周長": f.perimeter_share, "方位": f.compass, "方位角": f.bearing_deg,
            "中點": list(f.mid), "段數": f.segment_count,
            "路寬_m": f.road_width_m, "路寬最小_m": f.road_width_min_m,
            "路寬最大_m": f.road_width_max_m, "路寬離散": f.road_width_dispersed,
        }
        # ★ 介面的邊界線幾何只在 with_geometry 時序列化，但**續跑必須帶著它**：
        #   少了它，續跑時 06R 拿到的臨路段沒有線，出入口就無處可開、綠帶無處可劃
        #   ——會退化成「硬錯：無有效臨路段」，而真正的原因是 checkpoint 掉了一個欄位。
        #   run_state 那份（with_geometry=False）不塞 WKT，它只是給人看的。
        if with_geometry:
            d["邊界_wkt"] = f.boundary.wkt if f.boundary is not None else None
        return d

    out: dict = {
        "基地面積_m2": reading.site_area_m2,
        "邊界周長_m": reading.boundary_length_m,
        "邊界介面": [frontage(f) for f in reading.frontages],
        "臨計畫道路段": [frontage(f) for f in reading.access_frontages],
        "主要出入口面": frontage(reading.primary_access) if reading.primary_access else None,
        "聯外道路寬度_m": reading.access_road_width_m,
        "連接部分寬度_m": reading.connection_width_m,
        "連接部分寬度依據": reading.connection_width_basis,
        "既有街道端頭": [
            {"距離_m": e.distance_m, "方位": e.compass, "方位角": e.bearing_deg,
             "位置": list(e.at), "來源": e.source}
            for e in reading.street_ends
        ],
        "渠道": [
            {"類別": c.kind, "名稱": c.name, "級別": c.channel_class,
             "距離_m": c.distance_m, "方位": c.compass}
            for c in reading.channels
        ],
        "OSM狀態": reading.osm_status,
        "OSM道路": [
            {"名稱": w.name, "層級": w.highway, "編號": w.ref,
             "距離_m": w.distance_m, "方位": w.compass}
            for w in reading.osm_ways
        ],
        "綠道": [
            {"名稱": w.name, "層級": w.highway, "距離_m": w.distance_m, "方位": w.compass}
            for w in reading.greenways
        ],
        "排水出口側": reading.drainage_outlet_compass,
        "排水出口側依據": reading.drainage_outlet_basis,
        "隔離綠帶義務側": [frontage(f) for f in reading.greenbelt_frontages],
        "隔離綠帶但書候選": [frontage(f) for f in reading.greenbelt_exempt_frontages],
        "隔離綠帶長度_m": reading.greenbelt_length_m,
        "隔離綠帶面積_m2": reading.greenbelt_area_m2,
        "隔離綠帶佔基地": reading.greenbelt_share_of_site,
        "備註": list(reading.notes),
        "降級紀錄": list(reading.degradations),
    }
    if with_geometry:
        out["計畫道路_wkt"] = reading.road_local.wkt if reading.road_local is not None else None
        out["分區_wkt"] = [{"zone": z["zone"], "wkt": z["geom"].wkt} for z in reading.zone_polys]
        out["OSM道路_wkt"] = [
            {"名稱": w.name, "層級": w.highway, "wkt": w.geom.wkt} for w in reading.osm_ways
        ]
        out["渠道_wkt"] = [
            {"類別": c.kind, "名稱": c.name, "wkt": c.geom.wkt} for c in reading.channels
        ]
    return out


def write_reading_json(path: Path, reading: SiteReading) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(reading_to_dict(reading), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def _frontage_from_dict(d: dict) -> Frontage:
    from shapely import wkt as _w

    bw = d.get("邊界_wkt")
    return Frontage(
        kind=d["介面"], zone=d["分區"], length_m=d["長度_m"],
        perimeter_share=d["佔周長"], compass=d["方位"], bearing_deg=d["方位角"],
        mid=tuple(d["中點"]), segment_count=d["段數"],
        road_width_m=d.get("路寬_m"), road_width_min_m=d.get("路寬最小_m"),
        road_width_max_m=d.get("路寬最大_m"), road_width_dispersed=bool(d.get("路寬離散")),
        boundary=_w.loads(bw) if bw else None,
    )


def reading_from_dict(d: dict) -> SiteReading:
    """`reading_to_dict()` 的逆運算（含幾何）。

    ★ 續跑必須能完整還原判讀。少還原任何一項（例如漏了綠道或街道端頭），
      續跑時該項會**安靜歸零**，而 06R 會拿著「周邊查無綠道」的假結果跑下去——
      與 ticket 04 的 `test_續跑不得遺失neighbor_zones與anchors` 同一種錯誤型態。
    """
    from shapely import wkt as _w

    road_wkt = d.get("計畫道路_wkt")
    osm_geoms = {}
    for row in d.get("OSM道路_wkt") or ():
        osm_geoms.setdefault((row["名稱"], row["層級"]), []).append(_w.loads(row["wkt"]))
    ch_geoms = {}
    for row in d.get("渠道_wkt") or ():
        ch_geoms.setdefault((row["類別"], row["名稱"]), []).append(_w.loads(row["wkt"]))

    def take(store: dict, key) -> object | None:
        lst = store.get(key)
        if not lst:
            return None
        return lst.pop(0)

    ways = tuple(
        OsmWay(
            name=w["名稱"], highway=w["層級"], ref=w["編號"], distance_m=w["距離_m"],
            bearing_deg=w.get("方位角", 0.0), compass=w["方位"],
            geom=take(osm_geoms, (w["名稱"], w["層級"])),
        )
        for w in d.get("OSM道路") or ()
    )
    channels = tuple(
        Channel(
            kind=c["類別"], name=c["名稱"], channel_class=c["級別"],
            distance_m=c["距離_m"], bearing_deg=c.get("方位角", 0.0), compass=c["方位"],
            geom=take(ch_geoms, (c["類別"], c["名稱"])),
        )
        for c in d.get("渠道") or ()
    )
    primary = d.get("主要出入口面")
    return SiteReading(
        site_area_m2=d["基地面積_m2"],
        boundary_length_m=d["邊界周長_m"],
        frontages=tuple(_frontage_from_dict(f) for f in d.get("邊界介面") or ()),
        access_frontages=tuple(_frontage_from_dict(f) for f in d.get("臨計畫道路段") or ()),
        primary_access=_frontage_from_dict(primary) if primary else None,
        access_road_width_m=d.get("聯外道路寬度_m"),
        connection_width_m=d.get("連接部分寬度_m"),
        connection_width_basis=d.get("連接部分寬度依據", ""),
        street_ends=tuple(
            StreetEnd(distance_m=e["距離_m"], bearing_deg=e["方位角"], compass=e["方位"],
                      at=tuple(e["位置"]), source=e["來源"])
            for e in d.get("既有街道端頭") or ()
        ),
        channels=channels,
        osm_ways=ways,
        greenways=tuple(w for w in ways if w.highway in _GREENWAY_HIGHWAYS),
        osm_status=d.get("OSM狀態", "未查詢"),
        drainage_outlet_compass=d.get("排水出口側"),
        drainage_outlet_basis=d.get("排水出口側依據", ""),
        greenbelt_frontages=tuple(_frontage_from_dict(f) for f in d.get("隔離綠帶義務側") or ()),
        greenbelt_exempt_frontages=tuple(
            _frontage_from_dict(f) for f in d.get("隔離綠帶但書候選") or ()
        ),
        greenbelt_length_m=d.get("隔離綠帶長度_m", 0.0),
        greenbelt_area_m2=d.get("隔離綠帶面積_m2", 0.0),
        greenbelt_share_of_site=d.get("隔離綠帶佔基地"),
        road_local=_w.loads(road_wkt) if road_wkt else None,
        zone_polys=tuple(
            {"zone": z["zone"], "geom": _w.loads(z["wkt"])} for z in d.get("分區_wkt") or ()
        ),
        notes=tuple(d.get("備註") or ()),
        degradations=tuple(d.get("降級紀錄") or ()),
    )
