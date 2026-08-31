# -*- coding: utf-8 -*-
"""ticket 04b — 基地周邊條件判讀。

分四類：

1. **量測方法的合成幾何測試**（快、離線、確定性）。每一條都針對一個**已知會出錯
   的量法**設計，斷言的是數值而不是「回傳的 dict 有某個鍵」——後者守不到東西。
2. **降級與留痕**：OSM 取得失敗、無臨路段、圖層不可用時，必須留痕且不得靜默，
   也不得假性硬錯。
3. **善化案真實圖資 fixture**（使用者已逐項確認的數值）。★ 善化案**不是回測樣本**
   （使用者明確決定），這裡只用它驗**量測方法**是否量得到已知的事實。
4. **接線**：十三／十四接進 `metrics`、判讀進 run_state、續跑不得遺失判讀。

每條測試都跑過「反轉檢查」：把它宣稱在守的機制拿掉會不會紅。反轉點寫在各測試的
docstring 裡（`反轉：`），供接手者驗證這些測試不是裝飾。
"""
from __future__ import annotations

import json
import math
import re
import urllib.error
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union

from landuse_plan.context import (
    UNNAMED_ANCHOR,
    _channel_name,
    _looks_like_road,
    build_context,
)
from landuse_plan.paths import load_data_paths
from landuse_plan.readmap import H as MAP_H
from landuse_plan.readmap import W as MAP_W
from landuse_plan.readmap import write_reading_map
from landuse_plan.reading import (
    _classify_zone,
    _drop_hairline_parts,
    _local_road_width,
    fetch_overpass,
    find_street_ends,
    measure_frontages,
    neck_width,
    read_osm,
    read_surroundings,
    reading_to_dict,
)
from landuse_plan.report import write_site_analysis
from landuse_plan.seams import Channel, Context, Frontage, OsmWay, Site, SiteReading, StreetEnd
from landuse_plan.site import read_site

# ★ 絕對路徑：測試的 cwd 不保證是 worktree 根目錄。
_REPO_ROOT = Path(__file__).resolve().parents[1]
SHANHUA_SHP = _REPO_ROOT / "SHANHUA" / "20210720基地範圍外框.shp"


def _zone_gdf(rows: list[tuple[str, Polygon]]) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(
        {"zone": [r[0] for r in rows]},
        geometry=[r[1] for r in rows],
        crs="EPSG:3826",
    )


# ==================================================================== 一、方位：不得用法向平均


def _sawtooth_east_site() -> Polygon:
    """東側為鋸齒的基地。

    鋸齒使各小段的外法向在 45° 與 315° 之間交替——**算術平均落在 180°（西）**，
    與真實方位（東）差 180°。這正是初版踩到的失效型態（善化案西側路段被算成
    「外法向 159°（南南東）」，因為法向散布在跨 0/360 的扇形裡）。
    """
    pts = [(0.0, 0.0)]
    y = 0.0
    east = True
    while y < 200.0:
        pts.append((300.0 if east else 275.0, y))
        y += 25.0
        east = not east
    pts.append((300.0, 200.0))
    pts.append((0.0, 200.0))
    return Polygon(pts)


def test_方位由幾何位置判定_不得用法向算術平均():
    """反轉：把 `_compass_of_points` 換成「各小段外法向的算術平均」，
    本測試會紅（鋸齒側會被算成西向）。

    ★ 這條的價值在於它重現了初版的失效型態：對稱鋸齒的法向算術平均其實是對的，
      只有法向散布在**跨 0/360** 的扇形裡才會落在扇形外——善化案西側的路段被算成
      「外法向 159°（南南東）」正是如此。本例東側鋸齒的法向在 45° 與 315° 之間
      交替，算術平均落在 180°（西），與真實方位差 180°。
    """
    from landuse_plan.reading import (
        _compass_bearing,
        _compass_name,
        _outward_normal_deg,
        _ring_segments,
    )

    site_geom = _sawtooth_east_site()
    farm = box(272.0, 5.0, 420.0, 195.0).difference(site_geom)
    gdf = _zone_gdf([("特定農業區", farm)])
    frontages, _ = measure_frontages(site_geom, gdf, Polygon())

    farm_fronts = [f for f in frontages if f.kind == "農業區"]
    assert farm_fronts, "鋸齒側外 3 公尺探測點應落在農業區內"

    # 前提檢查：把外法向做算術平均，得到的方位**不是**東。
    flanks = []
    for seg in _ring_segments(site_geom.exterior):
        mid = seg.interpolate(0.5, normalized=True)
        if 272.0 < mid.x < 301.0 and 5.0 < mid.y < 195.0:
            flanks.append(_outward_normal_deg(site_geom, seg))
    assert len(flanks) >= 6, "測試前提：鋸齒側須有足夠的小段"
    assert min(flanks) < 60.0 and max(flanks) > 300.0, "測試前提：法向須跨 0/360"
    naive_math = sum(flanks) / len(flanks)
    naive_compass = _compass_name(
        _compass_bearing(math.cos(math.radians(naive_math)), math.sin(math.radians(naive_math)))
    )
    assert naive_compass != "東", (
        f"測試前提：法向算術平均須算錯方位（實得 {naive_math:.0f}° → 「{naive_compass}」）"
    )

    # 本體：每一段鋸齒介面都必須落在東半側，最長者為「東」。
    assert all(f.compass in ("東", "東北", "東南") for f in farm_fronts), (
        f"鋸齒側在基地東方，所有介面方位都必須是東半側，"
        f"實得 {[(f.compass, round(f.length_m, 1)) for f in farm_fronts]}"
    )
    longest = max(farm_fronts, key=lambda f: f.length_m)
    assert longest.compass == "東"
    assert 60.0 <= longest.bearing_deg <= 120.0


# ==================================================================== 二、十三點：連接部分寬度


def _dumbbell(neck_m: float) -> Polygon:
    half = neck_m / 2.0
    return unary_union(
        [
            box(0, 0, 200, 200),
            box(200, 100 - half, 260, 100 + half),
            box(260, 0, 460, 200),
        ]
    )


@pytest.mark.parametrize("neck", [10.0, 25.0, 40.0])
def test_連接部分寬度量到真實狹頸(neck):
    """反轉：改用「最小外接矩形短邊」，本測試會得到 200 而紅——那是**假性通過**
    方向的錯（10 公尺細頸的啞鈴會被判為連接寬度 200 公尺、遠超 30 公尺門檻）。
    """
    site_geom = _dumbbell(neck)
    width, basis = neck_width(site_geom)

    mrr = site_geom.minimum_rotated_rectangle
    cs = list(mrr.exterior.coords)
    mrr_short = min(Point(cs[i]).distance(Point(cs[i + 1])) for i in range(2))
    assert mrr_short > neck + 100, "測試前提：錯誤量法（外接矩形短邊）必須明顯不同"

    assert width == pytest.approx(neck, abs=0.6), f"啞鈴頸寬 {neck} 應量到 {neck}，實得 {width}"
    assert "分裂" in basis


def test_連接部分寬度_實質小分肢必須被量到而非濾掉():
    """★ 這條是 2026-08-31 反轉測試（mutation）逼出來的。

    初版的殘片護欄是 `max(50 ㎡, 0.5% × 基地面積)`——在 9 公頃基地上等於 451 ㎡，
    於是一個 240 ㎡ 的小分肢以 5 公尺細頸相連（旗竿地，真實常見形態）被整片濾掉，
    回報「無狹頸 300 公尺」。**方向是假性通過**：依十三點那塊地的連接部分只有
    5 公尺，本該不通過。門檻已改為**絕對面積** 50 ㎡。

    反轉：把 `_NECK_MIN_PART_AREA_M2` 換回含比例項的
    `max(50, 0.005 * area)`，本測試會得到 300.0 而紅。
    """
    site_geom = unary_union([
        box(0.0, 0.0, 300.0, 300.0),          # 主體 9 公頃
        box(300.0, 147.5, 305.0, 152.5),      # 5 公尺細頸
        box(305.0, 140.0, 317.0, 160.0),      # 240 ㎡ 小分肢
    ])
    width, basis = neck_width(site_geom)
    assert width == pytest.approx(5.0, abs=0.6), (
        f"5 公尺細頸相連的小分肢必須被量到（實得 {width}）——殘片護欄過度激進，"
        "方向是假性通過"
    )
    assert width < 30.0, "本形狀依十三點應不通過，判讀必須讓它不通過"
    assert "分裂" in basis


def test_連接部分寬度_雜訊尺度的疙瘩不得決定答案():
    """殘片護欄的**真正**用途，以能證明危害的合成形驗證。

    9 公頃基地邊上一個 **64 ㎡**（8×8 m）的疙瘩、以 6 公尺細頸相連。沒有護欄會回報
    「連接部分寬度 6.0 m」→ 十三點**假性不通過**，讓人去改一塊沒問題的基地。

    反轉：把 `substantial` 改成 `len(areas)`（不看面積），本測試會得到 6.0 而紅。

    ★ 本測試取代了初版的「善化案 93 m／2 ㎡」測試——2026-08-31 反轉測試查明那組
      數字是 `join_style=2`（mitre）的產物，本模組用 round，護欄在該案根本不觸發。
      拿別的演算法跑出來的數字替現行演算法背書，是假前提（本輪抓到的第三條）。
    """
    site_geom = unary_union([
        box(0.0, 0.0, 300.0, 300.0),        # 主體 9 公頃
        box(300.0, 147.0, 306.0, 153.0),    # 6 公尺細頸
        box(306.0, 146.0, 314.0, 154.0),    # 64 ㎡ 疙瘩
    ])
    width, basis = neck_width(site_geom)
    assert width == pytest.approx(300.0, abs=1.0), (
        f"64 ㎡ 的疙瘩是雜訊，不得決定連接部分寬度（實得 {width}）"
    )
    assert "無狹頸" in basis


def test_連接部分寬度_無狹頸時回報消失寬度作為保證下限():
    """凸形基地沒有狹頸；此時回報「侵蝕消失寬度」，它是任何連接部分寬度的
    **保證下限**（若存在寬度 c 的狹頸，侵蝕必在 w≈c＜消失寬度時先分裂）。

    反轉：回 `None`，十三點會停在「未完成判定」——而 PROJECT_STATUS 明列這一項
    原本就是「無人負責」，本票的目的正是讓它有量值。
    """
    width, basis = neck_width(box(0, 0, 300, 300))
    assert width == pytest.approx(300.0, abs=0.6)
    assert "無狹頸" in basis and "保證下限" in basis


def test_連接部分寬度_不相連基地為0且指向法定擬制():
    """十三點前段「應完整連接」在不相連基地上即不成立，量值為 0——這**不是**
    「量不到」。後段的「為既成道路或都市計畫道路分隔者視同完整連接」屬法定擬制
    之事實認定，須人工認定，產線不得代為認定。

    反轉：對 MultiPolygon 回 `None`（或對其中最大一塊量寬度），本測試會紅。
    """
    site_geom = MultiPolygon([box(0, 0, 100, 100), box(500, 500, 600, 600)])
    width, basis = neck_width(site_geom)
    assert width == 0.0
    assert "不相連" in basis and "視同完整連接" in basis


# ==================================================================== 三、路寬


def test_路寬取最近的連續截線_不把兩條路加起來():
    """反轉：改用 `ray.intersection(road).length`（把射線穿過的所有道路長度相加），
    本測試會得到 30.0 而紅——一條 10 公尺的路會被量成 30 公尺（假性通過方向）。
    """
    near = box(-1, 100.5, 101, 110.5)   # 緊鄰基地、10 公尺寬
    far = box(-1, 140.0, 101, 160.0)    # 更外側、20 公尺寬
    road = unary_union([near, far])
    at = Point(50.0, 100.0)

    ray = LineString([(50.0, 100.0), (50.0, 300.0)])
    assert ray.intersection(road).length == pytest.approx(30.0), "測試前提：錯誤量法為 30"

    assert _local_road_width(road, at, 90.0) == pytest.approx(10.0, abs=0.05)


def test_路寬取中位數而非最小值_且離散必須被標示():
    """★ 這條是反轉測試（mutation）第三輪逼出來的：把實作改成 `min(ws)`，
    善化案的斷言**照樣綠**（該案 13 段取樣全是 40.0~40.3，min 與中位數相同），
    所以「取中位數而非最小值」這個已寫進交付文件的設計決定**完全沒有測試**。

    這裡用一段兩端都異常的計畫道路把三者分開：主段 20 公尺寬、東端窄縮為 5 公尺、
    西端交岔口外擴為 33 公尺。中位數 20.0 是該處道路的**代表寬度**（劃設寬度）；
    最小值 5.0 是端末窄縮段（用它會讓十四點在一條 20 公尺計畫道路上假性不通過）；
    最大值 33.0 是交岔口外擴（用它是**假性通過**方向）。

    反轉：`statistics.median(ws)` 改 `min(ws)` 或 `max(ws)`，第一段斷言都會紅；
    `road_width_dispersed` 恆為 False，最後一段會紅；min/max 不回報，中間兩段會紅。

    ★ 同時修正一項假前提：交付文件原本引用「最小值會被角隅擦邊拉低（實測 8.2）」
      ——那個 8.2 是**純距離**選段變體下的觀測，不是正式實作（外法向探測選段）的行為。
      用別的設定跑出來的數字替現行實作背書，與本輪抓到的第 2 條同型。
    """
    site_geom = box(0, 0, 100, 100)
    road = unary_union([
        box(-10.0, 100.5, 70.0, 120.5),   # 主段：20 公尺寬
        box(70.0, 100.5, 110.0, 105.5),   # 東端：窄縮為 5 公尺
        box(-10.0, 100.5, 25.0, 133.5),   # 西端：交岔口外擴為 33 公尺
    ])
    frontages, _ = measure_frontages(site_geom, None, road)
    access = [f for f in frontages if f.kind == "計畫道路"]
    assert len(access) == 1
    f = access[0]

    # ★ 三個值刻意都不相同，中位數才分得出來——只有窄縮段時 max 與中位數相同，
    #   「取最大值」的突變會照樣綠（反轉測試第四輪抓到）。
    assert f.road_width_m == pytest.approx(20.0, abs=0.1), (
        f"應取中位數 20.0（實得 {f.road_width_m}）"
        "——得到 5.0 代表改用了最小值，得到 33.0 代表改用了最大值（假性通過方向）"
    )
    # 極值必須一併回報：只給一個數字，讀者無從判斷它可不可信
    assert f.road_width_min_m == pytest.approx(5.0, abs=0.1)
    assert f.road_width_max_m == pytest.approx(33.0, abs=0.1)
    assert f.road_width_dispersed is True, (
        "min/median 差 4 倍時必須標示離散並降為初判，否則 20.0 會被當成可交付的路寬"
    )


def test_實體寬度過濾_公分級細絲不得被量成臨路面():
    """衍古〈幾何差集的隱形產物會翻轉法律判定〉：零寬度／公分級細縫的面積是 0，
    但 bounds 一路伸到角落，對它做距離測試會量出「幻影臨路」——檢核會過，
    但那條路不存在，且全程沒有任何錯誤訊息。

    反轉：拿掉 `_drop_hairline_parts`，下面第二段斷言（細絲不得產生臨路段）會紅。
    """
    site_geom = box(0, 0, 100, 100)
    hairline = box(0.0, 100.02, 100.0, 100.03)  # 1 公分寬
    real_road = box(-1.0, 100.5, 101.0, 110.5)

    assert _drop_hairline_parts(hairline).is_empty, "1 公分寬細絲必須被剔除"
    assert not _drop_hairline_parts(real_road).is_empty, "10 公尺寬真實道路不得被剔除"

    # 未過濾：細絲會產生臨路段（這就是要擋的錯誤）
    raw, _ = measure_frontages(site_geom, None, hairline)
    assert any(f.kind == "計畫道路" for f in raw), "測試前提：未過濾時細絲確實會量出臨路段"

    # 過濾後：沒有臨路段
    filtered, _ = measure_frontages(site_geom, None, _drop_hairline_parts(hairline))
    assert not any(f.kind == "計畫道路" for f in filtered)


def test_臨路段須在邊界外側_純距離會誤收轉角另一側的路():
    """反轉：把臨路判定改成 `road.distance(segment) < 3`（純距離、不含方向），
    本測試會因為東側邊界近角隅處被誤收而紅（總長 > 110）。

    實測對照：善化案純距離法收到 15 段共 174.7 公尺、外法向探測法收到 13 段共
    153.7 公尺，後者與使用者確認的卷內事實一致。
    """
    site_geom = box(0, 0, 100, 100)
    # 道路貼在北側 0.5 公尺外，並向東越過角隅 30 公尺
    road = box(0.0, 100.5, 130.0, 110.5)

    east_seg = LineString([(100.0, 88.0), (100.0, 100.0)])
    assert road.distance(east_seg) < 3.0, "測試前提：東側邊界段在純距離下會被誤收"

    frontages, _ = measure_frontages(site_geom, None, road)
    access = [f for f in frontages if f.kind == "計畫道路"]
    total = sum(f.length_m for f in access)

    # ★ 上界是**有原則的**，不是為了讓測試綠而配出來的：道路只在北側，而北邊界
    #   全長 100 公尺——臨路段長度在幾何上不可能超過它。純距離法會把東側近角隅的
    #   一段（12 公尺）一併收進來，總長 106.5 > 100.5 而紅。
    #   下界 92 才是離散化容差（段長 ~12 公尺，100 公尺不是整數段，角隅段跨兩側）。
    assert len(access) == 1, f"應只有一段臨路面，實得 {len(access)}"
    assert total <= 100.5, (
        f"臨路段不得超過北邊界全長 100 公尺（實得 {total:.1f}）"
        "——超過代表收進了非外側方向的道路"
    )
    assert total >= 92.0, f"北側 100 公尺應被收到（實得 {total:.1f}）"
    assert access[0].compass == "北"


# ==================================================================== 四、首尾接回


def test_首尾接回_跨越環起點的介面不得被切成兩筆():
    """邊界是環，第一段與最後一段在幾何上相鄰。不接回的話，一段跨越起點的介面
    會被切成兩筆，「最長介面」與「佔周長比例」全部失真，而兩筆加起來仍等於總長
    ——看不出錯。

    反轉：刪掉 `_frontages_for_ring` 末段的首尾合併，本測試會得到 2 筆而紅。
    """
    # ★ 測試前提：`box()` 的環是**逆時針、自 SE 角 (100,0) 起**——
    #   第一段是東邊界向北，最後一段是南邊界向東接回起點。
    #   因此介面必須同時涵蓋**東側與南側**才會跨越環起點。
    #   （初版只放南側農業區，那一段落在環的尾端、不跨起點，
    #   拿掉首尾合併照樣是 1 筆——反轉測試抓到這是假前提。）
    site_geom = box(0, 0, 100, 100)
    ring = list(site_geom.exterior.coords)
    assert ring[0] == (100.0, 0.0) and ring[1] == (100.0, 100.0), (
        f"測試前提：環須自 SE 角起、首段為東邊界（實得 {ring[:2]}）"
    )

    farm = unary_union([
        box(-60.0, -60.0, 160.0, -0.5),    # 南側
        box(100.5, -60.0, 160.0, 160.0),   # 東側
    ])
    gdf = _zone_gdf([("農業區", farm)])
    frontages, _ = measure_frontages(site_geom, gdf, Polygon())
    farm_fronts = [f for f in frontages if f.kind == "農業區"]
    assert len(farm_fronts) == 1, (
        f"跨越環起點的東＋南介面應合併為 1 筆，實得 {len(farm_fronts)} 筆"
        f"（{[(f.compass, round(f.length_m, 1)) for f in farm_fronts]}）——首尾未接回"
    )
    assert farm_fronts[0].length_m == pytest.approx(194.0, abs=6.0), (
        "合併後長度應約為東＋南兩邊之和（弦長 ~194 公尺）"
    )
    assert farm_fronts[0].compass == "東南"


# ==================================================================== 五、既有街道端頭


def test_街道端頭取局部極小_不只取全域最近():
    """一個基地周邊可能有數個街道端頭（不同方向的街道各自到底），只取全域最近的
    一個會漏掉其餘接點，而路網骨架就少一個可接的方向。

    反轉：改成「只回全域最近的一個端頭」，本測試會只得到 1 筆而紅。
    """
    site_geom = box(0, 0, 100, 100)
    road = unary_union([
        box(-50.0, 120.0, 40.0, 130.0),    # 北側 20 公尺外
        box(60.0, 140.0, 150.0, 150.0),    # 北側 40 公尺外
    ])
    ends = find_street_ends(site_geom, road)
    dists = sorted({e.distance_m for e in ends})
    assert dists == [20.0, 40.0], f"應找到 20 與 40 公尺兩個端頭，實得 {dists}"


def test_街道端頭排除已臨接與過遠者():
    """端頭的定義是「接近但未臨接」：距離 ≤3 公尺者屬臨路段（不是端頭），
    >60 公尺者已不是延伸接入的候選。

    反轉：把上下限拿掉，臨接的道路會同時被算成端頭（一段邊界既臨路又「有端頭」），
    或 200 公尺外的道路被列為接入候選。
    """
    site_geom = box(0, 0, 100, 100)
    touching = box(-50.0, 100.5, 150.0, 110.5)   # 貼邊 0.5 公尺 → 臨路，不是端頭
    far = box(-50.0, 300.0, 150.0, 310.0)        # 200 公尺外 → 不是候選
    assert find_street_ends(site_geom, touching) == []
    assert find_street_ends(site_geom, far) == []


# ==================================================================== 六、渠道名稱：禁用 stn_cns


def test_渠道名稱無sys_cns時標無名_不得回退到工作站名():
    """★★ 初版把渠道名取自 `stn_cns`（農田水利會「工作站」名），善化一帶所有渠道的
    工作站都是「善化站」，於是 31 個錨點**全叫「善化站」**——欄位有值、程式不報錯、
    報告印得出來，而識別資訊為零。

    反轉：把 `_channel_name` 改回 `row.get("sys_cns") or row.get("stn_cns")`，
    本測試會得到「善化站」而紅。
    """
    row_named = {"sys_cns": "善化支線", "sys_cls": "支線", "stn_cns": "善化站"}
    assert _channel_name(row_named) == "善化支線"
    assert _channel_name(row_named, with_class=True) == "善化支線（支線）"

    row_unnamed = {"sys_cns": None, "sys_cls": None, "stn_cns": "善化站"}
    assert _channel_name(row_unnamed) == UNNAMED_ANCHOR
    assert "善化站" not in _channel_name(row_unnamed)


# ==================================================================== 七、分區分類


@pytest.mark.parametrize(
    "zone,expected",
    [
        ("特定農業區", "農業區"),
        ("農業區", "農業區"),
        ("第一種住宅區", "既有社區"),
        ("國宅專用區", "既有社區"),
        ("商業區", "既有社區"),
        ("計畫道路用地", "計畫道路"),
        ("道路兼供高速公路使用", "計畫道路"),
        ("綠地", "公共綠地"),
        ("公園兼兒童遊樂場用地", "公共綠地"),
        ("河川區", "公共水域"),
        ("甲種工業區", "工業區"),
        ("保存區", "其他分區"),
    ],
)
def test_邊界介面分類(zone, expected):
    """反轉：把「農業區」與「既有社區」合為一類，隔離綠帶義務側（二十六點）就會
    把住宅區介面也算進去——善化案會從 904.8 公尺變成 1,228.4 公尺，綠帶面積
    多算 3,236 ㎡（假性通過三十六點）。
    """
    assert _classify_zone(zone) == expected


@pytest.mark.parametrize(
    "zone,expected",
    [
        # ticket 04b 新增：單「道」字結尾的國道／省道等（衍古既有缺口：原關鍵字表
        # 接不到，造成基地緊鄰省道、距離 0 公尺卻算出「不臨路」）
        ("省道用地", True),
        ("國道用地", True),
        ("縣道用地", True),
        ("鄉道用地", True),
        # ticket 04 已守著的反例，補這五詞後必須仍為 False
        ("人行步道用地", False),
        ("行人專用道", False),
        ("鐵路用地兼供道路使用", False),
    ],
)
def test_道路關鍵字補國道省道後仍排除步道與鐵路(zone, expected):
    assert _looks_like_road(zone) is expected


# ==================================================================== 八、OSM：失敗留痕與鏡像重試


def test_OSM取得失敗必須留痕且不得寫成查無綠道():
    """反轉：把 `read_osm` 的失敗分支改成靜默回空清單，本測試會紅。

    「取得失敗」與「周邊查無綠道」在報告上長得一模一樣，而後果完全不同：
    善化案東北 17.2 公尺有山海圳綠道，審議意見明列要串聯——初版產線不知其存在。
    """
    def failing(_bbox):
        return None, ["主端點：HTTP 504", "鏡像：TimeoutError"]

    ways, notes, status = read_osm(box(180000, 2558000, 180100, 2558100), fetcher=failing)
    assert ways == []
    assert "失敗" in status
    joined = "\n".join(notes)
    assert "取得失敗" in joined
    assert "不是「周邊查無街道或綠道」" in joined
    assert "504" in joined, "各端點的失敗原因必須留痕，不得只說『失敗』"


def test_Overpass回0筆須視為該端點不可用而換鏡像(monkeypatch):
    """★★ 2026-09-01 實測踩到的真實情形：主端點失敗後換到 `overpass.osm.ch`，
    它以 **HTTP 200 回 0 個 element**（同一個 bbox 主端點回 56 條）。

    把它當成成功，判讀就會報告「OSM 範圍內查無自行車道／綠道」——而善化案東北
    17.2 公尺就有山海圳綠道。**那正是本票要修的那個錯誤，只是這次由鏡像的空回應
    重新製造出來。**

    反轉：把 `fetch_overpass` 裡 `if n == 0: continue` 拿掉，第一段斷言會紅
    （會拿到空 payload 當成功）；把全端點皆空的分支改成回「查無」，
    第二段會紅。
    """
    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    # 情境一：第一個端點回 0 筆，第二個有資料 → 必須換鏡像並採用第二個
    calls: list[str] = []

    def two_endpoints(req, timeout=None):
        calls.append(req.full_url)
        if len(calls) == 1:
            return _Resp({"elements": []})
        return _Resp({"elements": [{"type": "way", "tags": {"highway": "cycleway"},
                                    "geometry": [{"lat": 23.0, "lon": 120.0},
                                                 {"lat": 23.001, "lon": 120.001}]}]})

    monkeypatch.setattr("landuse_plan.reading.urllib.request.urlopen", two_endpoints)
    payload, attempts = fetch_overpass((23.0, 120.0, 23.01, 120.01))
    assert payload is not None and len(payload["elements"]) == 1, (
        "回 0 筆的端點必須被視為不可用並換鏡像，不得當成「該地沒有道路」"
    )
    assert "回 0 條" in attempts[0]
    assert len(calls) == 2

    # 情境二：所有端點都回 0 筆 → 取得失敗（不是「查無」），且要說出這件事
    def all_empty(req, timeout=None):
        return _Resp({"elements": []})

    monkeypatch.setattr("landuse_plan.reading.urllib.request.urlopen", all_empty)
    payload2, attempts2 = fetch_overpass((23.0, 120.0, 23.01, 120.01))
    assert payload2 is None, "全部端點都回 0 筆時必須判成取得失敗"

    ways, notes, status = read_osm(
        box(180000, 2558000, 180100, 2558100),
        fetcher=lambda _b: (None, attempts2),
    )
    joined = "; ".join(notes)
    assert "服務異常" in joined and "不是「周邊查無街道或綠道」" in joined
    assert "失敗" in status


def test_Overpass主端點失敗要換鏡像且User_Agent須為ASCII(monkeypatch):
    """票明列：主端點逾時要換鏡像重試（實測 `overpass-api.de` 可用、
    `overpass.kumi.systems` 當時失敗）。

    另守一個實際踩過的坑：urllib 以 latin-1 編 HTTP header，User-Agent 含中文會拋
    `UnicodeEncodeError`，而它會被「該端點失敗」的 except 吞掉——三個鏡像全部
    「失敗」，看起來像網路不通。

    反轉：把 `OVERPASS_ENDPOINTS` 縮成單一端點（或移除迴圈），第一段斷言會紅；
    把 User-Agent 改回含中文，第二段（由假 urlopen 代為檢查）會紅。
    """
    calls: list[str] = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def read(self):
            return json.dumps(self._payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        # ★ header 必須是 latin-1 可編碼（真實 urllib 就是這樣編的）
        for k, v in req.header_items():
            str(v).encode("latin-1")
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 504, "Gateway Timeout", {}, None)
        return _Resp({"elements": [{"type": "way", "tags": {"highway": "residential"}}]})

    monkeypatch.setattr("landuse_plan.reading.urllib.request.urlopen", fake_urlopen)
    payload, attempts = fetch_overpass((23.0, 120.0, 23.01, 120.01))

    assert payload is not None, "主端點失敗後必須換鏡像重試"
    assert len(calls) == 2, f"應嘗試 2 個端點，實得 {len(calls)}"
    assert "504" in attempts[0]
    assert "取得 1 條" in attempts[1]


# ==================================================================== 九、無臨路段：留痕但不假性硬錯


@pytest.fixture(scope="module")
def real_paths():
    return load_data_paths()


# 臺灣海峽內的座標（EPSG:3826，落在 site.py 的合理範圍內但無都市計畫分區）。
# 用它測「查無計畫道路」的行為，全程無網路、確定性。
_OFFSHORE = box(60000.0, 2600000.0, 60100.0, 2600100.0)


def test_無臨路段時留痕且不硬錯(real_paths):
    """判讀規則 YAML 的「出入口」條寫「無此段落者，本案型無法成立，應硬錯」。
    本產線**刻意不在判讀層硬錯**：本機分區 shp 為 2019 粗版、細長道路會判錯，
    以圖資缺漏觸發硬錯屬**假性硬錯**（使用者會去改一個沒壞的東西，見 site.py
    金馬座標範圍的同類前例）。安全網在判準層——十四點無量值即「未完成判定」，
    Gate 結論不會通過。

    反轉：把「無臨路段」改成靜默（不寫 note、不寫 degradation），本測試會紅；
    改成拋例外，本測試也會紅（`read_surroundings` 呼叫本身就會失敗）。
    """
    site = Site(geom=_OFFSHORE, area_m2=_OFFSHORE.area, source="測試（海上，無都市計畫）")
    rd = read_surroundings(site, real_paths, use_osm=False)

    assert rd.primary_access is None
    assert rd.access_road_width_m is None, "無臨路段時不得給任何路寬預設值"
    assert rd.drainage_outlet_compass is None, "無臨路段時排水出口側不得預設任一方位"
    assert any("無法成立" in n for n in rd.notes)
    assert any("十四點無量值" in d for d in rd.degradations)


def test_停用OSM必須留痕(real_paths):
    """反轉：把 `use_osm=False` 改成安靜跳過，本測試會紅。

    ★ 本機「市區道路（路街／巷弄）」圖層在善化一帶為 **0 筆**，不可據以判定
      「無既有街道」——停用 OSM 等於放棄這項判讀，必須說出來。
    """
    site = Site(geom=_OFFSHORE, area_m2=_OFFSHORE.area, source="測試")
    rd = read_surroundings(site, real_paths, use_osm=False)
    assert rd.osm_status == "未查詢"
    assert any("OSM 查詢已停用" in d for d in rd.degradations)
    assert any("不可**據以判定「無既有街道」" in n or "無既有街道" in n for n in rd.notes)


def test_無paths時為誠實空值而非查無條件():
    """延續 ticket 01 紀律：資料層未載入時回誠實空值＋留痕，不臆測。

    反轉：把 `paths=None` 分支改成回一個沒有 notes 的空 SiteReading，本測試會紅
    ——那個空判讀在報告上與「周邊查無計畫道路／渠道／綠道」無法分辨。
    """
    site = Site(geom=box(0, 0, 100, 100), area_m2=10_000.0, source="t")
    rd = read_surroundings(site, None)
    assert rd.frontages == ()
    assert rd.connection_width_m is None
    assert any("未**執行**" in n or "未執行" in n for n in rd.notes)
    assert rd.degradations


# ==================================================================== 十、善化案真實圖資（使用者已確認之事實）


@pytest.fixture(scope="module")
def shanhua_site():
    return read_site(SHANHUA_SHP)


@pytest.fixture(scope="module")
def shanhua_reading_offline(real_paths, shanhua_site):
    """不打網路的判讀（OSM 另有測試）。約 1.5 秒。"""
    return read_surroundings(shanhua_site, real_paths, use_osm=False)


def test_善化案基地量體(shanhua_reading_offline):
    rd = shanhua_reading_offline
    assert rd.site_area_m2 == pytest.approx(84_535.63, abs=0.01)
    assert rd.boundary_length_m == pytest.approx(1_430.7, abs=0.1)


def test_善化案唯一臨路段與該處路寬(real_paths, shanhua_site, shanhua_reading_offline):
    """使用者已確認的決定性事實：西北 153.7 公尺臨台1線、該處劃設路寬 40.0 公尺
    （與卷內「台1線路寬 40 公尺」吻合）、佔周長 10.7%。

    ★ **前提是輸入真的是一筆巨大的 dissolve 多邊形**——這一節下面第一段斷言把它
      執行出來（直接讀本機 shp 核對），因為初版失敗的根因正是「看到一筆 738,396 ㎡
      的東西就放棄」。反轉：把判讀改成「道路多邊形面積過大就跳過」，本測試會紅。

    （2026-08-31 反轉測試更正：原本這裡宣稱「拿掉 `_ROAD_CLIP_M` 裁切會紅」——
      **不會**，實測 GREEN。裁切的作用是限縮範圍與計算量，不是讓量測成立；
      射線本來就只取最近的連續截線。錯誤的反轉宣稱比沒有宣稱更糟，故更正。）
    """
    import geopandas as _gpd
    from shapely.ops import unary_union as _uu

    from landuse_plan.context import _looks_like_road as _is_road

    urban = _gpd.read_file(
        real_paths.layer("都市計畫分區"), bbox=shanhua_site.geom.buffer(300).bounds
    )
    road_features = [
        g for z, g in zip(urban["zone"], urban.geometry)
        if g is not None and not g.is_empty and _is_road(str(z))
    ]
    biggest = max(g.area for g in road_features)
    assert biggest > 700_000, (
        f"測試前提：本機 shp 的計畫道路確實 dissolve 成一筆巨大多邊形"
        f"（實測最大 {biggest:,.0f} ㎡）——初版就是看到這個數字放棄的"
    )
    assert _uu(road_features).area > 700_000

    rd = shanhua_reading_offline
    assert len(rd.access_frontages) == 1, "善化案只有一段臨計畫道路面"
    pa = rd.primary_access
    assert pa is not None
    assert pa.compass == "西北"
    assert pa.length_m == pytest.approx(153.7, abs=0.5)
    assert pa.perimeter_share == pytest.approx(0.107, abs=0.002)
    assert pa.road_width_m == pytest.approx(40.0, abs=0.3)
    assert rd.access_road_width_m == pytest.approx(40.0, abs=0.3)
    assert pa.road_width_dispersed is False, "本案取樣 40.0~40.3 公尺，不得標為離散"


def test_善化案農業區介面為隔離綠帶義務側(shanhua_reading_offline):
    """東側 904.8 公尺（佔周長 63.2%）農業區介面 → 二十六點隔離綠帶義務側。
    904.8 × 10 公尺 ＝ 9,048 ㎡ ＝ 基地 10.70%，**單獨即超過三十六點的 10% 下限**。

    ★ 斷言 904.8 而非 1,228.4（＝904.8＋住宅區 323.6）：義務側只算毗鄰**農業區**者。
      反轉：把住宅區也算進義務側，本測試會紅。
    """
    rd = shanhua_reading_offline
    farm = [f for f in rd.frontages if f.kind == "農業區"]
    assert len(farm) == 1
    assert farm[0].compass == "東"
    assert farm[0].length_m == pytest.approx(904.8, abs=0.5)
    assert farm[0].perimeter_share == pytest.approx(0.632, abs=0.002)

    assert rd.greenbelt_length_m == pytest.approx(904.8, abs=0.5)
    assert rd.greenbelt_area_m2 == pytest.approx(9_048.0, abs=5.0)
    assert rd.greenbelt_share_of_site == pytest.approx(0.1070, abs=0.0005)
    assert rd.greenbelt_share_of_site > 0.10, "本案隔離綠帶單獨即超過三十六點 10% 下限"


def test_善化案其餘邊界介面(shanhua_reading_offline):
    """西側 323.6 公尺住宅區（綠生活社區）、西南 9.5 公尺國宅專用區（成功新村）、
    西側 11.7 公尺綠地。★ 綠地屬二十六點但書**候選**，須人工認定，產線不得代為豁免。
    """
    rd = shanhua_reading_offline
    by = {(f.compass, f.zone): f.length_m for f in rd.frontages}
    assert by[("西", "住宅區")] == pytest.approx(323.6, abs=0.5)
    assert by[("西南", "國宅專用區")] == pytest.approx(9.5, abs=0.5)
    assert by[("西", "綠地")] == pytest.approx(11.7, abs=0.5)

    exempt_zones = {f.zone for f in rd.greenbelt_exempt_frontages}
    assert "綠地" in exempt_zones
    assert any("產線不得代為豁免" in n for n in rd.notes)


def test_善化案十三點連接部分寬度(shanhua_reading_offline):
    """本案於 137.2 公尺處分裂出 209.6 ㎡ 的分肢 → 連接部分寬度 137.2 公尺，
    遠超十三點的 30 公尺門檻（且超過善化地方指導原則的 100 公尺）。

    ★ 該分肢僅佔侵蝕後總面積 2.2%，可能是中軸分支的殘片而非實質分肢；本產線
      **取較嚴（較小）者並警示**，不自行選一個——過濾掉會往假性通過走，
      靜默採用又可能讓人去改一塊沒問題的基地。

    ★★ 本條同時是**侵蝕 `join_style` 的行為防線**（不是靠斷言常數等於字面量）：
       同一個基地在 `join_style=2`（mitre）下首次分裂於 **93.0 公尺**、
       round 下於 138.0 公尺，差 45 公尺。把 `_EROSION_JOIN_STYLE` 改成 2，本條會紅。
       形態學侵蝕（Minkowski erosion by a disk）本來就該用 round；明寫的理由是
       **沿用 shapely 預設值等於把法定量值交給第三方的預設**，改了不會有人知道。
    """
    rd = shanhua_reading_offline
    assert rd.connection_width_m == pytest.approx(137.2, abs=1.0)
    assert rd.connection_width_m > 30.0
    assert "分裂" in rd.connection_width_basis
    assert "請人工覆核" in rd.connection_width_basis


def test_善化案灌溉與排水渠道必須分開且名稱可識別(shanhua_reading_offline):
    """灌溉渠道**貼邊 0.0 公尺**（二十二點維持義務）、排水渠道東側 **24.6 公尺**起
    （跨越農地才到得了，涉搭排同意，非可行路徑）。兩者法規意義完全不同，
    不得併為「溝渠」。

    ★ 並斷言名稱不是「善化站」——初版 31 個錨點全叫那個工作站名。
    """
    rd = shanhua_reading_offline
    irrig = [c for c in rd.channels if c.kind == "灌溉渠道"]
    drain = [c for c in rd.channels if c.kind == "排水渠道"]
    assert irrig and drain, "兩類渠道都必須各自出現"
    assert min(c.distance_m for c in irrig) == pytest.approx(0.0, abs=0.1)
    assert min(c.distance_m for c in drain) == pytest.approx(24.6, abs=0.3)

    names = {c.name for c in rd.channels}
    assert "善化站" not in names, "渠道名稱不得取到 stn_cns（水利會工作站名）"
    assert any("支線" in n or "小給" in n or "小排" in n or "放水路" in n for n in names), (
        f"名稱應為渠道系統名（sys_cns），實得 {sorted(names)[:5]}"
    )
    assert all(c.channel_class for c in rd.channels), "渠道級別（幹線／支線／小排…）不得為空"


def test_善化案排水出口側為臨路側_不得依圖資改寫成鄰排水渠道側(shanhua_reading_offline):
    """★★ 本票最重要的一條規則測試。

    `基地判讀規則.yaml` 的 `drainage_outlet` 屬**使用者專業判斷**級：開發後排水
    不得排入農業灌溉渠道，須排往道路側溝，故滯洪與排水出口配於**臨計畫道路側**。

    圖資會指向相反方向——本案排水渠道在**東**側 24.6 公尺、灌溉渠道貼邊 0 公尺。
    純依圖資會推出「滯洪往東」，而正解是**西北**。初版生成器的規則
    「滯洪設施配鄰既有排水路側」即為此誤，已作廢。

    反轉：把排水出口側改成「最近排水渠道所在方位」，本測試會得到「東」而紅。
    """
    rd = shanhua_reading_offline
    nearest_drain = min(
        (c for c in rd.channels if c.kind == "排水渠道"), key=lambda c: c.distance_m
    )
    assert nearest_drain.compass == "東", "測試前提：圖資上最近的排水渠道在東側"

    assert rd.drainage_outlet_compass == "西北", (
        f"排水出口側必須是臨計畫道路側（西北），實得「{rd.drainage_outlet_compass}」"
        "——得到「東」代表規則被圖資推翻了"
    )
    assert "使用者專業判斷" in rd.drainage_outlet_basis
    assert "不得依圖資改寫" in rd.drainage_outlet_basis
    assert "與判讀結論方向不同" in rd.drainage_outlet_basis, "方向衝突必須在報告上說明"


def test_善化案西側既有街道端頭(shanhua_reading_offline):
    """西側 33.7 公尺外有計畫道路端頭（既有街道端頭）→ 道路系統延伸接入候選點
    （二十七點：道路系統應串聯既有社區）。
    """
    rd = shanhua_reading_offline
    assert rd.street_ends, "善化案西側 33.7 公尺應有計畫道路端頭"
    west = [e for e in rd.street_ends if e.compass == "西"]
    assert west, f"端頭方位應在西側，實得 {[(e.compass, e.distance_m) for e in rd.street_ends]}"
    assert min(e.distance_m for e in west) == pytest.approx(33.7, abs=0.3)


@pytest.mark.parametrize("_", [0])
def test_善化案OSM取得現況街道與山海圳綠道(real_paths, shanhua_site, _):
    """接入 OSM（使用者第一則需求即指定）。網路不可用時 skip，不當作測試失敗。

    善化案東北 **17.2 公尺**有山海圳綠道（`highway=cycleway`）——審議意見明列要
    串聯藍綠帶，初版產線完全不知其存在（只讀都市計畫分區與農水路圖層）。
    另應取得縱貫公路（primary, ref=1）、成功路（secondary, ref=178）、
    成功路3巷（tertiary, ref=南130）。
    """
    rd = read_surroundings(shanhua_site, real_paths, use_osm=True)
    if not rd.osm_ways:
        pytest.skip(f"Overpass 不可用（{rd.osm_status}），跳過線上判讀測試")

    green = [w for w in rd.greenways if w.name == "山海圳綠道"]
    assert green, f"應取得山海圳綠道，實得綠道 {[(w.name, w.distance_m) for w in rd.greenways]}"
    assert min(w.distance_m for w in green) == pytest.approx(17.2, abs=0.5)
    assert min(green, key=lambda w: w.distance_m).compass == "東北"

    by_name = {w.name: w for w in rd.osm_ways}
    assert by_name["縱貫公路"].highway == "primary"
    assert by_name["縱貫公路"].ref == "1"
    assert by_name["成功路"].highway == "secondary"
    assert by_name["成功路"].ref == "178"
    assert by_name["成功路3巷"].ref == "南130"
    assert all(w.name for w in rd.osm_ways), "無名稱者須標「無名」，不得留空字串"


def test_善化案計畫道路必須成為錨點(real_paths, shanhua_site):
    """★ 初版 31 個錨點裡**道路 0 個**：`_road_anchors` 只讀
    `2021 國道省道以外道路` 的市區道路子圖層，而該圖層在善化一帶為 **0 筆**
    ——基地明明臨台1線。計畫道路的來源是都市計畫分區的道路用地多邊形。

    反轉：移除 `_planned_road_anchors`，本測試會紅。
    """
    ctx = build_context(shanhua_site, real_paths, use_county_api=False)
    kinds = {a.kind for a in ctx.anchors}
    assert "計畫道路" in kinds, f"計畫道路必須成為錨點，實得 kinds={sorted(kinds)}"
    assert {"灌溉渠道", "排水渠道"} <= kinds, "灌溉與排水渠道必須各自成為錨點，不得併為「溝渠」"
    assert "溝渠" not in kinds, "「溝渠」是已作廢的混合類別"
    assert all(a.name != "善化站" for a in ctx.anchors), "錨點名稱不得取到工作站名"


# ==================================================================== 十一、判讀圖


def _synthetic_reading(site_geom) -> SiteReading:
    """含**超長**渠道與 OSM 路線的判讀——用來守「畫圖前必須裁到視窗」。"""
    long_channel = LineString([(-5000.0, 50.0), (6000.0, 50.0)])
    long_way = LineString([(-8000.0, 120.0), (9000.0, 120.0)])
    front = Frontage(
        kind="農業區", zone="農業區", length_m=100.0, perimeter_share=0.25,
        compass="北", bearing_deg=0.0, mid=(50.0, 100.0), segment_count=9,
    )
    return SiteReading(
        site_area_m2=site_geom.area,
        boundary_length_m=site_geom.exterior.length,
        frontages=(front,),
        greenbelt_frontages=(front,),
        greenbelt_length_m=100.0,
        greenbelt_area_m2=1000.0,
        greenbelt_share_of_site=0.1,
        street_ends=(StreetEnd(distance_m=20.0, bearing_deg=0.0, compass="北",
                               at=(50.0, 100.0), source="測試"),),
        channels=(Channel(kind="灌溉渠道", name="測試幹線", channel_class="幹線",
                          distance_m=50.0, bearing_deg=0.0, compass="北",
                          geom=long_channel),),
        osm_ways=(OsmWay(name="測試路", highway="primary", ref="1", distance_m=20.0,
                         bearing_deg=0.0, compass="北", geom=long_way),),
        greenways=(),
        osm_status="測試",
        drainage_outlet_compass="北",
        drainage_outlet_basis="測試",
        connection_width_m=100.0,
        connection_width_basis="測試",
        zone_polys=({"zone": "農業區", "geom": box(-400.0, 100.0, 500.0, 400.0)},),
    )


def test_判讀圖所有繪製座標必須落在畫布內(tmp_path):
    """反轉：拿掉 `write_reading_map` 的 `view_box` 裁切，本測試會紅。

    ★ 這不是美觀問題：渠道與 OSM way 的**幾何本身**可以很長（實測善化的南幹線
      灌溉渠道單條 10,911 公尺、Overpass 也會回整條 way）。不裁就會產出座標到
      −6,800 的點——SVG 照樣畫得出來、檔案照樣開得起來，只是大半內容落在畫布外，
      **而且看不出是被裁掉還是本來就沒有**。判讀圖的用途正是讓人核對判讀，
      一張少畫了東西卻不說的圖比沒有圖更糟。
    """
    site_geom = box(0.0, 0.0, 100.0, 100.0)
    out = write_reading_map(tmp_path / "map.svg", _synthetic_reading(site_geom), site_geom)
    svg = out.read_text(encoding="utf-8")

    pts: list[tuple[float, float]] = []
    for m in re.finditer(r'points="([^"]+)"', svg):
        for pair in m.group(1).split():
            x, y = pair.split(",")
            pts.append((float(x), float(y)))
    assert pts, "判讀圖必須畫出東西"
    assert all(-1.0 <= x <= MAP_W + 1.0 for x, _ in pts), (
        f"有座標落在畫布外：x 範圍 {min(p[0] for p in pts):.0f}~{max(p[0] for p in pts):.0f}"
        f"（畫布寬 {MAP_W}）"
    )
    assert all(-1.0 <= y <= MAP_H + 1.0 for _, y in pts), (
        f"有座標落在畫布外：y 範圍 {min(p[1] for p in pts):.0f}~{max(p[1] for p in pts):.0f}"
        f"（畫布高 {MAP_H}）"
    )


def test_判讀圖區分灌溉與排水且標出臨路段(tmp_path, real_paths, shanhua_reading_offline, shanhua_site):
    """判讀圖要能看出：基地界線、臨路段高亮、灌溉／排水**分色**、各邊界段介面標註。

    反轉：把灌溉與排水畫成同一色（初版的「溝渠」），第二段斷言會紅——那等於把
    「不得排入灌溉渠道」這個判讀結論從圖上抹掉。
    """
    from landuse_plan.readmap import CHANNEL_STYLE, _SITE_COLOR

    out = write_reading_map(
        tmp_path / "shanhua.svg", shanhua_reading_offline, shanhua_site.geom
    )
    svg = out.read_text(encoding="utf-8")

    assert f'stroke="{_SITE_COLOR}" stroke-width="3.2"' in svg, "基地界線"
    assert 'stroke-width="10"' in svg, "臨路段高亮（唯一可設主要出入口處）"

    irrig_col = CHANNEL_STYLE["灌溉渠道"][0]
    drain_col = CHANNEL_STYLE["排水渠道"][0]
    assert irrig_col != drain_col, "灌溉與排水必須不同色"
    assert f'stroke="{irrig_col}"' in svg and f'stroke="{drain_col}"' in svg

    for token in ("西北｜計畫道路", "東｜農業區", "路寬 40m", "既有街道端頭 33.7m"):
        assert token in svg, f"判讀圖缺少標註：{token}"
    assert "主要出入口面：西北側臨計畫道路 153.7 m" in svg


# ==================================================================== 十二、接線


def test_判讀進報告且未判讀與查無寫成不同的話(tmp_path, shanhua_reading_offline, shanhua_site):
    """反轉：把 `_write_reading_section` 的 `reading is None` 分支拿掉（或與
    「查無」共用同一句），第二段斷言會紅。
    """
    from docx import Document

    ctx_read = Context(reading=shanhua_reading_offline)
    out = write_site_analysis(tmp_path / "有判讀.docx", shanhua_site, ctx_read)
    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "基地周邊條件判讀（決定性事實）" in text
    assert "153.7 公尺" in text and "40.0 公尺" in text
    assert "137.2 公尺" in text
    assert "排水出口／滯洪設施應配置於**西北**側" in text
    assert "灌溉渠道" in text and "排水渠道" in text
    assert "9,048.0 ㎡" in text

    out2 = write_site_analysis(tmp_path / "未判讀.docx", shanhua_site, Context())
    text2 = "\n".join(p.text for p in Document(out2).paragraphs)
    assert "未進行" in text2
    assert "不代表" in text2, "未判讀不得寫成「查無」"
    assert "153.7" not in text2


def test_續跑不得遺失判讀(tmp_path):
    """`_save_context`／`_load_context` 的 round-trip。

    反轉：把 `_save_context` 裡的 `"reading"` 拿掉，本測試會紅——續跑時 06R 會
    拿著「周邊查無條件」的假結果跑下去，與 ticket 04 的
    `test_續跑不得遺失neighbor_zones與anchors` 是同一種靜默歸零。
    """
    from landuse_plan.pipeline import _load_context, _save_context

    site_geom = box(0.0, 0.0, 100.0, 100.0)
    rd = _synthetic_reading(site_geom)
    ctx = Context(plan_area="測試都市計畫", zone_source="本機shp(2019舊版、粗版)", reading=rd)
    _save_context(tmp_path, ctx)
    back = _load_context(tmp_path)

    assert back.reading is not None, "判讀在續跑後不得消失"
    r = back.reading
    assert r.connection_width_m == 100.0
    assert r.drainage_outlet_compass == "北"
    assert r.greenbelt_length_m == 100.0
    assert len(r.frontages) == 1 and r.frontages[0].kind == "農業區"
    assert len(r.street_ends) == 1 and r.street_ends[0].distance_m == 20.0
    assert len(r.channels) == 1 and r.channels[0].kind == "灌溉渠道"
    assert r.channels[0].geom is not None and not r.channels[0].geom.is_empty
    assert len(r.osm_ways) == 1 and r.osm_ways[0].ref == "1"
    assert r.zone_polys and r.zone_polys[0]["zone"] == "農業區"


def test_run_state用的判讀不塞幾何():
    """run_state 是稽核紀錄，要能被人讀。塞進整個計畫區的 WKT 會讓它從幾十 KB
    變成幾 MB 而沒人打得開；幾何另存 `artifacts/reading.json`。

    反轉：把 `reading_to_dict(..., with_geometry=False)` 改成預設帶幾何，本測試會紅。
    """
    rd = _synthetic_reading(box(0.0, 0.0, 100.0, 100.0))
    lean = reading_to_dict(rd, with_geometry=False)
    full = reading_to_dict(rd, with_geometry=True)

    assert "計畫道路_wkt" not in lean and "分區_wkt" not in lean
    assert "計畫道路_wkt" in full and "分區_wkt" in full
    # 決定性事實仍在
    assert lean["連接部分寬度_m"] == 100.0
    assert lean["排水出口側"] == "北"
    assert lean["隔離綠帶面積_m2"] == 1000.0
    assert len(json.dumps(lean, ensure_ascii=False)) < len(json.dumps(full, ensure_ascii=False))


def test_十三與十四由判讀接進metrics(shanhua_reading_offline):
    """PROJECT_STATUS 的拆票疏漏表把十三、十四列為「無人負責」。本票產出量值。

    這裡直接走 `metrics_from_layout` → `evaluate`，斷言兩條**由未完成判定變成通過**，
    且實際值就是判讀量到的 137.2／40.0。

    反轉：把 `pipeline` 傳給 `metrics_from_layout` 的
    `connection_width_m`／`access_road_width_m` 拿掉，最後兩段斷言會紅
    （這正是 ticket 06 合併時 `building_coverage_pct` 踩過的「入口開好但沒傳下去」）。
    """
    from landuse_plan.evaluate import evaluate
    from landuse_plan.metrics import metrics_from_layout
    from landuse_plan.rules import load_ruleset
    from landuse_plan.seams import Layout, Parcel

    rd = shanhua_reading_offline
    area = rd.site_area_m2
    layout = Layout(
        layout_id="T1",
        parcels=(
            Parcel(use="住宅區", geom=box(0, 0, 1, 1), area_m2=area * 0.6),
            Parcel(use="道路用地", geom=box(0, 0, 1, 1), area_m2=area * 0.2),
            Parcel(use="綠地", geom=box(0, 0, 1, 1), area_m2=area * 0.2),
        ),
    )
    ruleset = load_ruleset(plan_area=None)

    def gate_of(**kw):
        m = metrics_from_layout(layout, area, None, **kw)
        return {(i.條號, i.名稱): i for i in evaluate(m, ruleset).gate.items}

    without = gate_of()
    assert without[("十三", "形狀連接部分最小寬度")].passed is None, (
        "測試前提：不給量值時十三點必須是「未完成判定」"
    )
    assert without[("十四", "聯外道路寬度")].passed is None

    with_reading = gate_of(
        connection_width_m=rd.connection_width_m,
        access_road_width_m=rd.access_road_width_m,
    )
    thirteen = with_reading[("十三", "形狀連接部分最小寬度")]
    fourteen = with_reading[("十四", "聯外道路寬度")]
    assert thirteen.passed is True
    assert thirteen.actual == pytest.approx(137.2, abs=1.0)
    assert thirteen.threshold == 30.0
    assert fourteen.passed is True
    assert fourteen.actual == pytest.approx(40.0, abs=0.3)
    assert fourteen.threshold == 8.0


def test_pipeline端到端_判讀落進run_state與判讀圖(tmp_path, real_paths):
    """★ 這條守的是**接線**，不是量測。ticket 06 合併時實測過同型缺陷：
    `metrics_from_layout` 的入口早就開好、CLI 旗標也收得到值，但 pipeline 沒把它們
    傳下去——結果 `--building-coverage 50` 照樣讓三十九點回「未完成判定」。
    量測正確 ＋ 接線漏掉，症狀與「量不到」完全相同。

    反轉：把 `plan_case` 裡 `connection_width_m=` / `access_road_width_m=` 兩個
    參數拿掉，最後的 Gate 斷言會紅；把 `state.done("build_context", {... "判讀": ...})`
    的判讀拿掉，run_state 斷言會紅；不寫判讀圖，檔案斷言會紅。
    """
    from openpyxl import load_workbook

    from landuse_plan.pipeline import plan_case

    out_dir = tmp_path / "案"
    xlsx = plan_case(
        str(SHANHUA_SHP),
        "善化圳西段測試",
        out_dir,
        paths=real_paths,
        plan_category="鎮計畫",
        substitute_land_ratio=0.05,
        building_coverage_pct=50.0,
        floor_area_ratio_pct=200.0,
        use_osm=False,  # 端到端接線測試不依賴網路
        gen_params={"block_depths_m": [35.0], "strategy_ids": ["B_綠帶環繞"]},
    )
    assert xlsx.exists()

    # 判讀圖與判讀 json
    assert (out_dir / "基地周邊條件判讀.svg").exists(), "判讀圖必須產出"
    reading_json = json.loads(
        (out_dir / "artifacts" / "reading.json").read_text(encoding="utf-8")
    )
    assert reading_json["聯外道路寬度_m"] == pytest.approx(40.0, abs=0.3)

    # run_state：決定性事實
    state = json.loads((out_dir / "run_state.json").read_text(encoding="utf-8"))
    assert state["data"]["連接部分寬度_m"] == pytest.approx(137.2, abs=1.0)
    assert state["data"]["聯外道路寬度_m"] == pytest.approx(40.0, abs=0.3)
    facts = state["data"]["build_context"]["判讀"]
    assert facts["主要出入口面"]["方位"] == "西北"
    assert facts["排水出口側"] == "西北"
    assert facts["隔離綠帶面積_m2"] == pytest.approx(9_048.0, abs=5.0)
    assert "計畫道路_wkt" not in facts, "run_state 不塞幾何（幾何在 artifacts/reading.json）"

    # Gate：十三／十四由未完成判定變成通過，且實際值就是判讀量到的數
    wb = load_workbook(xlsx)
    detail = wb["Gate 逐項"]
    header = [c.value for c in detail[1]]
    idx = {h: i for i, h in enumerate(header)}
    seen = {}
    for row in detail.iter_rows(min_row=2, values_only=True):
        key = (row[idx["條號"]], row[idx["檢核項目"]])
        if key not in seen:
            seen[key] = (row[idx["實際值"]], row[idx["結果"]])
    assert seen[("十三", "形狀連接部分最小寬度")][1] == "通過"
    assert float(seen[("十三", "形狀連接部分最小寬度")][0]) == pytest.approx(137.2, abs=1.0)
    assert seen[("十四", "聯外道路寬度")][1] == "通過"
    assert float(seen[("十四", "聯外道路寬度")][0]) == pytest.approx(40.0, abs=0.3)


# ==================================================================== 十三、OSM 案件快取（可複現性）
#
# 為什麼補這一節：Overpass 是**不穩定的外部服務**（實測主端點 504、鏡像以 HTTP 200
# 回 0 筆）。沒有快取時，同一個案子重跑兩次可能一次有山海圳綠道、一次沒有——
# 而「沒有」是降級不是事實，於是產線的產出不可複現，答詢時無法回答「你這張判讀圖
# 是依據什麼畫的」。快取本身也會製造新的無聲錯誤（拿到別的基地的路網），
# 故 bbox 鍵那條測試是本節最重要的一條。

_CACHE_BBOX = (23.0, 120.0, 23.01, 120.01)
_CACHE_BBOX2 = (24.0, 121.0, 24.01, 121.01)


def _way(highway="cycleway", name="山海圳綠道"):
    return {"type": "way", "tags": {"highway": highway, "name": name},
            "geometry": [{"lat": 23.0, "lon": 120.0}, {"lat": 23.001, "lon": 120.001}]}


def _counting_fetcher(payload, calls):
    def _f(bbox):
        calls.append(bbox)
        return payload, [f"假端點：取得 {len(payload['elements'])} 條 highway"]
    return _f


def test_快取命中不再打網路且資料一致(tmp_path):
    """反轉：把 `cached_overpass` 的讀快取分支拿掉，`len(calls) == 1` 會紅（變 2）。"""
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    calls: list = []
    fetch = cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))

    p1, _ = fetch(_CACHE_BBOX)
    assert cache.exists(), "取得成功必須寫快取，否則下次重跑又要賭 Overpass"

    # 換一個全新的 fetcher 物件也要命中——快取在磁碟上，不在記憶體
    fetch2 = cached_overpass(cache, _counting_fetcher({"elements": []}, calls))
    p2, attempts = fetch2(_CACHE_BBOX)

    assert len(calls) == 1, "第二次必須走快取，不得再打 Overpass"
    assert p2 == p1
    assert p2["elements"][0]["tags"]["name"] == "山海圳綠道"


def test_不同基地不得共用快取(tmp_path):
    """★★ 本節最重要的一條：bbox 不同必須 cache miss。

    快取鍵若比送給 Overpass 的 query 粗（或根本不比對），B 案就會讀到 A 案的路網，
    而**判讀會照常產出、判讀圖照常畫、沒有任何錯誤訊息**——這正是本產線
    最怕的那種錯（見 CLAUDE.md 陷阱 5、6 的同類）。

    反轉：把 `_fetch` 裡 `cached.get("bbox_key") == key` 的比對改成無條件命中，
    本測試會紅（第二個基地會拿到第一個基地的綠道）。
    """
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    calls: list = []
    cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))(_CACHE_BBOX)

    payload_b = {"elements": [_way(highway="residential", name="乙案的路")]}
    p2, _ = cached_overpass(cache, _counting_fetcher(payload_b, calls))(_CACHE_BBOX2)

    assert len(calls) == 2, "換基地必須重新取得"
    assert p2["elements"][0]["tags"]["name"] == "乙案的路", "不得回傳另一個基地的路網"


def test_取得失敗不得寫快取(tmp_path):
    """反轉：把 `if payload is not None:` 的守衛拿掉，本測試會紅。

    一次網路不通就把「查無綠道」凍結成永久事實，比不快取更糟——後續每次重跑
    都會沿用那個空結果，而且看起來像成功。
    """
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    payload, attempts = cached_overpass(cache, lambda _b: (None, ["主端點：HTTP 504"]))(_CACHE_BBOX)

    assert payload is None
    assert not cache.exists(), "取得失敗不得寫快取"
    assert "504" in "；".join(attempts), "失敗原因仍須留痕"


def test_refresh取得失敗時回退用舊快取並留痕(tmp_path):
    """反轉：把 `_fetch` 末段的回退分支拿掉，第一段斷言會紅（會拿到 None）；
    把回退的 attempts 訊息拿掉，第三段會紅。

    這條守的情境是 `--osm-refresh` 撞上網路不通：**強制重取失敗不該把已經有的
    資料弄丟**。舊資料優於沒有資料，但看報告的人必須知道這是回退——OSM 是活的圖資。
    （不帶 refresh 時根本不會走到這裡：有快取就直接命中、不打網路。）
    """
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    calls: list = []
    cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))(_CACHE_BBOX)

    payload, attempts = cached_overpass(
        cache, lambda _b: (None, ["主端點：HTTP 504"]), refresh=True
    )(_CACHE_BBOX)
    assert payload is not None and len(payload["elements"]) == 1, "有同 bbox 舊快取時應回退使用"
    joined = "；".join(attempts)
    assert "504" in joined, "本次的失敗原因不得被回退吃掉"
    assert "回退" in joined, "回退必須留痕，不得看起來像成功取得"
    assert json.loads(cache.read_text(encoding="utf-8"))["payload"]["elements"], (
        "回退不得順手把快取清空——失敗的取得不寫快取"
    )


def test_快取命中須進osm_status讓報告看得到來源與時間(tmp_path):
    """反轉：把命中時 attempts 裡的「自快取」或取得時間拿掉，本測試會紅。

    `read_osm` 的 status 直接進報告與 run_state。快取可能過時，所以
    「這張判讀圖用的是哪一天取的 OSM」必須在報告上看得到，不能只在磁碟上。
    """
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    calls: list = []
    fetch = cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))

    # ★ 用 read_osm 自己算的 bbox 暖機（它由 site_geom 推，不是我們指定的）——
    #   跑兩次才是真實的「同案件重跑」情境。
    site = box(180000, 2558000, 180100, 2558100)
    _, _, status1 = read_osm(site, fetcher=fetch)
    ways, notes, status = read_osm(site, fetcher=fetch)

    assert len(calls) == 1, "同案件第二次重跑不得再打 Overpass"
    assert "自快取" not in status1, "第一次是真的取得，不得謊稱來自快取"
    assert "自快取" in status
    assert re.search(r"\d{4}-\d{2}-\d{2}", status), "須含原始取得時間（日期），快取可能過時"
    assert len(ways) == 1 and ways[0].name == "山海圳綠道", "重跑的判讀內容必須一致"


def test_osm_refresh強制重取並覆寫快取(tmp_path):
    """反轉：讓 `refresh` 參數不生效（永遠先讀快取），本測試會紅。"""
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    calls: list = []
    cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))(_CACHE_BBOX)

    new = {"elements": [_way(highway="cycleway", name="改名後的綠道")]}
    p, _ = cached_overpass(cache, _counting_fetcher(new, calls), refresh=True)(_CACHE_BBOX)
    assert len(calls) == 2, "--osm-refresh 必須真的重打 Overpass"
    assert p["elements"][0]["tags"]["name"] == "改名後的綠道"

    # 覆寫後，不帶 refresh 的下一次應命中新值
    p2, _ = cached_overpass(cache, _counting_fetcher({"elements": []}, calls))(_CACHE_BBOX)
    assert p2["elements"][0]["tags"]["name"] == "改名後的綠道"
    assert len(calls) == 2


def test_快取檔壞掉不得擋住判讀(tmp_path):
    """反轉：把 `_read_cache` 的 try/except 拿掉，本測試會紅（拋 JSONDecodeError）。

    快取是加速與可複現機制，不是資料來源。它壞掉的正確行為是當作沒有快取，
    而不是讓整個判讀失敗。
    """
    from landuse_plan.reading import cached_overpass

    cache = tmp_path / "osm_overpass.json"
    cache.write_text("{這不是 JSON", encoding="utf-8")
    calls: list = []
    p, _ = cached_overpass(cache, _counting_fetcher({"elements": [_way()]}, calls))(_CACHE_BBOX)
    assert p is not None and len(calls) == 1
    assert json.loads(cache.read_text(encoding="utf-8"))["bbox_key"], "壞快取應被有效內容取代"


def test_快取鍵與送出的query同格式(tmp_path, monkeypatch):
    """反轉：把 `_bbox_key` 的格式改粗（例如 `.2f`），本測試會紅。

    這條守的是「鍵不得比 query 粗」的**機制**而非某個字面值：兩個相距 0.5 公尺的
    基地（第 6 位小數之差）送出的是不同 query，就不該共用快取。
    """
    from landuse_plan.reading import _bbox_key

    a = (23.000001, 120.000001, 23.01, 120.01)
    b = (23.000002, 120.000001, 23.01, 120.01)
    assert _bbox_key(a) != _bbox_key(b), "鍵的精度不得低於送給 Overpass 的 query"
