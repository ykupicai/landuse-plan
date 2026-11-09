# -*- coding: utf-8 -*-
"""ticket 06R3 B 部：依通過審議之配置校準生成器。

## 本檔守的東西

| 節 | 機制 | 為什麼會無聲 |
|---|---|---|
| 一 | 主導邊界方向（滑動視窗、mod 90 圓平均） | 錯的主導方向照樣生得出配置；「對位率 100%」對錯的基準也是 100% |
| 二 | 隔離手段的綠地／道路比例**由有效門檻牽引** | 寫死比例的版本在善化案上給出**一樣**的答案 |
| 三 | 街廓放大 | 平均數會把大塊與殘格互相抵銷 |
| 四 | 路口 5 m 截角只在主／次要道路的路口 | 削整條沿街邊界也會「有截角」，且面積照樣閉合 |
| 五 | 出入口兩處 | 探針蹭出的 1~2 m 接觸會讓「兩處」永真 |
| 六 | 道路層級的分布 | 「有一條大路」不等於「層級形成」 |
| 七 | 「允許但要留痕」的比例／數量斷言 | `if 有留痕:` 為假時整批斷言被跳過 |

## 兩個刻意的紀律

★ **不拿善化實案當回測樣本**（使用者早已明確決定它不是回測樣本）。
  本檔的斷言全部落在**合成基地**上，且寫成區間；實案數值只作為區間的量級來源，
  出現在註解裡，不出現在 `assert` 的右手邊。

★ **零鑑別力的測資不算覆蓋**。主導邊界方向在**方整基地**上與正向同值，
  於是本檔的方位測試一律用**偏斜**基地，並先斷言「兩種基準確實給出不同的格網」
  再斷言產出——否則測試通過只代表兩條路徑碰巧同值。
"""

from __future__ import annotations

import math
from functools import lru_cache

import pytest
import yaml
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.ops import unary_union

from landuse_plan.generate import (
    MIN_ENTRANCE_M,
    chamfer_corners,
    generate,
    split_entrance_segments,
)
from landuse_plan.geom_hygiene import parts_of
from landuse_plan.metrics import PARK_GREEN_USES
from landuse_plan.siting import (
    DEFAULT_STRATEGY_FILE,
    ROAD_ORIENTATIONS,
    StrategyError,
    load_placement_rules,
)
from landuse_plan.subdivide import (
    _mod90_weighted_mean,
    bearings_of,
    deviation_from_cardinal,
    dominant_boundary_bearing,
    mod90_diff,
    weighted_grid_deviation,
)
from test_generate_06r import GEN_PARAMS, LARGE_AG, ctx_for, mk_site

# 實案（善化圳西段，通過審議之配置）的量級參考——**只作註解與區間來源**，
# 不作 assert 的右手邊。見 `docs/規劃原則/通過審議配置的規劃原則（善化圳西段）.md`。
實案量級 = {
    "街廓平均_ha": 0.881, "街廓深度_m": 89.9, "街廓深寬比": 0.81, "街廓數": 6,
    "道路面邊界對主導邊界_度": 4.61, "道路面邊界對正向_度": 8.30,
    "截角處數": 5, "截角長_m": 5.0, "出入口_m": (19.1, 24.4),
    "≥10m佔道路面積": 0.595, "≥20m佔道路面積": 0.0,
    "三十六點": 0.1778, "範圍內公設": 0.3750,
}

_TH = 0.15  # 測試用的三十六點有效門檻（＝善化 Layer 2 的值，作為「加碼後」的代表）


@lru_cache(maxsize=None)
def _swept(deg: float = 0.0, th: float = _TH):
    """合成基地（可偏斜）的一次完整掃描。

    ★ `deg == 0` 用**大農業介面**測資（農業介面佔周長 62%，比照善化的 63.2%）：
      隔離綠帶單獨就吃掉大部分三十六點的量，那是本票要校準的真實結構。
      偏斜（`deg != 0`）改用 06R 的預設測資——大農業介面的臨路段在旋轉後
      拉不出 60 m 的主軸（實測 48 組合全滅），那是**測資**的限制不是產線的；
      用會全滅的測資去驗方位等於沒驗。
    """
    if deg:
        site = mk_site(300.0, 260.0, rotate_deg=deg)
        ctx = ctx_for(site)
    else:
        site = mk_site(300.0, 300.0)
        ctx = ctx_for(site, **LARGE_AG)
    lays = generate(
        site, ctx, dict(GEN_PARAMS, effective_park_green_ratio=th)
    )
    return site, ctx, lays


# ══════════════════════════════════════════════ 一、主導邊界方向


def _edge(deg: float, L: float, x0: float = 0.0, y0: float = 0.0) -> LineString:
    """一條方位角為 `deg`、長 `L` 的邊。"""
    r = math.radians(90.0 - deg)
    return LineString([(x0, y0), (x0 + L * math.cos(r), y0 + L * math.sin(r))])


def _seg_poly(specs: list[tuple[float, float]]) -> Polygon:
    """依 `(方位角, 長度)` 序列走出一個多邊形。"""
    pts: list[tuple[float, float]] = [(0.0, 0.0)]
    for deg, L in specs:
        r = math.radians(90.0 - deg)  # 方位角 → 數學角
        x, y = pts[-1]
        pts.append((x + L * math.cos(r), y + L * math.sin(r)))
    return Polygon(pts).buffer(0)


def test_主導邊界方向在偏斜基地上與正向不同值_否則後續斷言零鑑別力():
    """★ 前提斷言：先證明這組測資分得出兩種基準，再談對位。

    方整（未旋轉）基地上主導邊界方向 ＝ 0° ＝ 正向，兩種基準**同值**，
    任何「對位率 100%」的斷言對兩種實作都會通過——票裡標的第二個地雷。
    """
    方整, _ = dominant_boundary_bearing(mk_site(300.0, 300.0).geom)
    assert mod90_diff(方整, 0.0) < 0.5, "方整基地的主導方向應該就是正向（前提）"

    for deg in (7.0, 19.0, 31.0):
        主, det = dominant_boundary_bearing(
            mk_site(300.0, 300.0, rotate_deg=deg).geom
        )
        assert mod90_diff(主, deg) < 0.5, (deg, 主)
        # ★ 這一行才是鑑別力：偏斜基地上兩種基準相距 `deg`。
        assert deviation_from_cardinal(主) > 5.0, (deg, 主, det)


def test_主導方向須用滑動視窗_固定分箱會把主導群切在箱界上():
    """把主導群刻意擺在 2° 分箱的箱界上。

    構造：主導群三段共 300 m，方位 84／85／86（**跨 2° 箱界**）；
    次群兩段共 200 m，全部 69.0（落在單一 2° 箱內）。
    固定 2° 分箱時 69° 那個箱會贏，而真正的主導群被切成兩半各自輸掉——
    善化案的實際失效型態（2° 分箱取到 68~70°，對位後加權偏差 17.42°，
    比對正向的 13.48° 還差）。
    """
    # ★ 用 MultiLineString 而不是多邊形：多邊形會自動補一條閉合邊，
    #   而那條邊在本測資裡長 495 m、比任何一群都大，主宰了統計——
    #   「測資自己製造出的主導群」會讓兩種量法碰巧同值（實測 8.99° vs 11°），
    #   這條測試就退化成零鑑別力。判讀量的是邊界段的統計，餵線就夠。
    edges = MultiLineString(
        [_edge(84.0, 100.0), _edge(85.0, 100.0), _edge(86.0, 100.0),
         _edge(69.0, 130.0), _edge(69.0, 130.0)]
    )

    主, det = dominant_boundary_bearing(edges)

    # ── 固定 2° 分箱的**對照實作**（就是被否決的那一版）
    箱: dict[int, float] = {}
    for L, b in bearings_of(edges):
        if L < 5.0:
            continue
        k = int((b % 90.0) // 2.0)
        箱[k] = 箱.get(k, 0.0) + L
    箱主 = max(箱.items(), key=lambda kv: (round(kv[1], 6), -kv[0]))[0] * 2.0 + 1.0

    # 前提：分箱把主導群（300 m）切成三箱，每箱都輸給 69° 的單箱（260 m）
    assert max(箱.values()) < 300.0 - 1e-6, 箱

    # ★ 兩種量法在這筆資料上**給出不同答案**——這才叫有覆蓋。
    assert mod90_diff(箱主, 主) > 5.0, (箱主, 主, det, 箱)
    # ★ `bearings_of` 回的是**數學角**（自 x 軸逆時針），不是羅盤方位角：
    #   羅盤 85° 的邊，數學角是 5°。這裡比的是同一組邊的數學角。
    assert mod90_diff(主, 90.0 - 85.0) < 2.5, (主, det)
    assert mod90_diff(箱主, 90.0 - 69.0) < 2.5, (箱主, 箱)
    # 且滑動視窗的結果**確實比分箱的結果更貼邊界**（不是只是「不一樣」）。
    assert weighted_grid_deviation(edges, 主) < weighted_grid_deviation(
        edges, 箱主
    ), (主, 箱主)


def test_mod90圓平均不得用算術平均_跨0與90的群會落在最遠處():
    """89° 與 1° 在 mod 90 上只差 2°，算術平均卻是 45°（正好差最遠）。"""
    群 = [(100.0, 89.0), (100.0, 1.0)]
    圓 = _mod90_weighted_mean(群)
    算術 = sum(L * b for L, b in 群) / sum(L for L, _ in 群)
    assert abs(算術 - 45.0) < 1e-6, "前提：算術平均落在 45°"
    assert mod90_diff(圓, 0.0) < 1.0, (圓, 群)
    assert mod90_diff(圓, 算術) > 40.0, (圓, 算術)


def test_mod90距離視平行與垂直皆為對位():
    assert mod90_diff(0.0, 90.0) == pytest.approx(0.0)
    assert mod90_diff(88.0, 2.0) == pytest.approx(4.0)
    assert mod90_diff(0.0, 45.0) == pytest.approx(45.0)
    # 值域上限 45：不得回 46 以上（否則容差判定會失真）
    for a in range(0, 180, 7):
        assert 0.0 <= mod90_diff(float(a), 0.0) <= 45.0


def test_全部邊界都短於取樣門檻時退回正向並留痕_不得猜方向():
    tiny = Polygon([(0, 0), (3, 0), (3, 3), (0, 3)])
    主, det = dominant_boundary_bearing(tiny, min_edge_m=5.0)
    assert 主 == 0.0
    assert "★退回" in det and det["取樣邊數"] == 0


def test_偏斜基地的路網對位主導邊界_而不是正向():
    """對位率與加權偏差**兩個量都比**，且與正向基準對照。

    ★ 只斷言「對主導邊界的對位率高」是不夠的：正向實作在方整基地上同樣是 100%。
      這裡要求**同一批候選**對主導邊界明顯優於對正向。
    """
    for deg in (19.0, 31.0):
        _site, _ctx, lays = _swept(deg)
        assert lays, deg
        基準 = lays[0].params["基準格網方位_度"]
        assert mod90_diff(基準, deg) < 1.0, (deg, 基準)
        for lay in lays:
            p = lay.params
            assert p["道路方位基準"] == "主導邊界"
            assert p["主次要道路_對位基準格網佔長度比"] == pytest.approx(1.0, abs=1e-6)
            assert p["主次要道路_加權偏離基準格網_度"] < 0.5
            # ★ 對照：同一批軸線對正向的偏差應接近 deg（19°／31°）。
            #   若實作偷偷走回正向，這一行會紅。
            assert p["主軸偏離正向_度"] > 5.0, (deg, p["主軸偏離正向_度"])


# ══════════════════════════════════════════════ 二、隔離手段：綠地／道路由有效門檻牽引


def test_住宅區不得毗鄰農業介面_逐零件量_不是抽樣宣告():
    """原則檔②：實案農業介面內側為 綠地 57%／道路 26%／公園 15%／**住宅區 0%**。

    這是**不變式**（＝0），不是比例目標。逐一量每一塊住宅區與義務側邊界的距離。
    """
    for deg in (0.0, 19.0):
        _site, ctx, lays = _swept(deg)
        assert lays, deg
        義務側 = unary_union([f.boundary for f in ctx.reading.greenbelt_frontages])
        殼 = 義務側.buffer(0.05)
        for lay in lays:
            # ① 產線交付的量值本身
            assert lay.params["毗鄰農業介面_可建築分區長度_m"] == 0.0, (
                deg, lay.layout_id, lay.params["毗鄰農業介面_各用地長度_m"]
            )
            # ② 測試獨立再量一次，不靠產線自證
            #    ★ 量**長度**不是距離：綠帶的起訖點落在義務側端點上，
            #      隔壁那塊住宅區在**一個點**上碰到義務側，`distance` 是 0.0，
            #      而毗鄰長度是 0.10 m。條文管的是「介面」，介面是有長度的東西。
            for pc in lay.parcels:
                if pc.use != "住宅區":
                    continue
                # 逐零件：整體量值會把某一塊的毗鄰蓋掉
                for g in parts_of(pc.geom):
                    assert 殼.intersection(g.exterior).length < 1.0, (
                        deg, lay.layout_id, round(g.area),
                        殼.intersection(g.exterior).length,
                    )
            # ③ 反向：義務側內側**必須**有東西（綠地或道路），不是空的
            內側 = lay.params["毗鄰農業介面_各用地長度_m"]
            assert 內側, lay.layout_id
            assert set(內側) <= {"綠地", "道路用地", "公園", "公園兼滯洪池"}, 內側


def test_有效門檻愈高則綠地用得愈多_比例不得寫死():
    """★ 本票最容易做錯的地方：寫成固定比例，在善化案上會給出**一樣**的答案。

    同一基地、同一測資，只換有效門檻（0.05 → 0.20），斷言「綠地佔義務側」
    的比例單調不減、兩端不同值，且至少一個門檻走到「不必全用綠地」那條分支。
    """
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    佔比 = []
    for th in (0.05, 0.10, 0.15, 0.20):
        lays = generate(site, ctx, dict(GEN_PARAMS, effective_park_green_ratio=th))
        assert lays, th
        佔比.append((th, lays[0].params["隔離手段_綠地佔義務側"]))
    assert all(
        佔比[i][1] <= 佔比[i + 1][1] + 1e-9 for i in range(len(佔比) - 1)
    ), 佔比
    # ★ 鑑別力：兩端必須**不同值**，否則這條測試對「寫死比例」的實作也會通過。
    assert 佔比[-1][1] - 佔比[0][1] > 0.05, 佔比
    # ★ 至少一個門檻走到「綠地不必鋪滿義務側」那條分支
    assert any(f < 0.999 for _th, f in 佔比), 佔比


def test_門檻缺值時退回全國值並留痕_不得靜默沿用():
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    lays = generate(site, ctx, dict(GEN_PARAMS))  # 不餵 effective_*
    assert lays
    src = lays[0].params["三十六點有效門檻來源"]
    assert "未收到有效門檻" in src and "★" in src, src

    _s, _c, lays2 = _swept(0.0)
    assert "未收到有效門檻" not in lays2[0].params["三十六點有效門檻來源"]
    assert lays2[0].params["三十六點有效門檻"] == pytest.approx(_TH)


def test_三十六點在有效門檻拉高後仍須達標_這是本票的成敗判準():
    """06R2 在善化案為 12.93%，Layer 2 一接上就 0/12 通過。

    這裡在合成基地上要求：餵 0.15 的有效門檻時，**每一個**候選的三十六點
    ≥0.15，或該候選帶著短少留痕；且短少者不得超過一成。
    ★ 不是「至少一個達標」——那會讓爛候選躲在一個好候選後面。
    """
    _site, _ctx, lays = _swept(0.0)
    assert lays
    短少 = 0
    for lay in lays:
        r = lay.params["公園綠地廣場兒童遊樂場比例"]
        留痕 = "⚠公園綠地未達三十六點生成目標" in lay.params
        if r + 1e-9 < _TH:
            短少 += 1
            assert 留痕, (lay.layout_id, r)          # 短少 ⇒ 留痕
        else:
            assert not 留痕, (lay.layout_id, r)      # 留痕 ⇒ 短少（反向）
    # ★ 「允許但要留痕」必須另加比例斷言：整批退化不會被 ⇔ 不變式抓到
    assert 短少 / len(lays) <= 0.10, (短少, len(lays))


def test_公園綠地分子不含道路與滯洪池():
    """三十六點最容易抄錯的地方：把三十四點的分子拿來當三十六點的分子。"""
    site, _ctx, lays = _swept(0.0)
    assert "道路用地" not in PARK_GREEN_USES and "滯洪池" not in PARK_GREEN_USES
    for lay in lays:
        分子 = sum(pc.geom.area for pc in lay.parcels if pc.use in PARK_GREEN_USES)
        # params 的比例四捨五入到 6 位，故用**絕對**容差 1e-6；
        # 用 rel=1e-6 會因量級而失效（CLAUDE.md 陷阱 4 的同型錯誤）。
        assert lay.params["公園綠地廣場兒童遊樂場比例"] == pytest.approx(
            分子 / site.area_m2, abs=1e-6
        ), lay.layout_id


# ══════════════════════════════════════════════ 三、街廓放大


def test_街廓平均面積落在區間_不得斷言等於實案值():
    """★ 區間而非等值：實案 0.881 ha 是**量級參考**，不是要複製的答案。

    下界 **0.60** 是量出來的，不是挑一個好看的數：同一組合成基地上
    06R2 的檔位 [7000, 11000] 實得 **0.517~0.783** ha、06R3 的 [11000, 15000]
    實得 **0.695~1.220** ha——0.60 是唯一落在兩者之間的門檻。
    ★ 原本寫 0.40，突變檢查（把檔位退回 06R2）實測 **GREEN**：
      下界太鬆，這條斷言守不到「街廓有沒有真的放大」。
    """
    _site, _ctx, lays = _swept(0.0)
    assert lays
    for lay in lays:
        ha = lay.params["街廓平均面積_ha"]
        assert 0.60 <= ha <= 1.60, (lay.layout_id, ha)
        # ★ 平均會把大塊與殘格互相抵銷，故**最大塊**另設上限：
        #   一塊 4.6 公頃的「街廓」在 06R2 出現過，而平均值看起來還在區間裡。
        assert lay.params["街廓面積區間_m2"][1] <= 2.5e4, (
            lay.layout_id, lay.params["街廓面積區間_m2"]
        )


def test_街廓目標面積檔位真的會改變街廓數_否則該參數是裝飾():
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    n = {}
    for area in (4000.0, 15000.0):
        lays = generate(
            site, ctx,
            dict(GEN_PARAMS, effective_park_green_ratio=_TH,
                 block_areas_m2=[area], road_forms=["單一脊線"]),
        )
        assert lays, area
        n[area] = max(x.params["街廓數"] for x in lays)
    assert n[4000.0] > n[15000.0], n


def test_名目列深不得超過深度上限():
    """`街廓參考深度_m` 是機制的中間量——釘它，不是釘實得深度。

    ★ 實得深度約名目的 0.72~0.75 倍（街廓被公設取塊與不規則界線切過），
      兩者不可互換；斷言**實得**深度落在 [下限, 上限] 會是假前提。
    """
    P = load_placement_rules().params
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    lays = generate(
        site, ctx,
        dict(GEN_PARAMS, effective_park_green_ratio=_TH, road_forms=["單一脊線"]),
    )
    assert lays
    命中 = 0
    for lay in lays:
        d = lay.params["路網幾何細節"].get("街廓參考深度_m")
        if d is None:
            continue
        命中 += 1
        assert d <= P.街廓深度上限_m + 1e-6, (lay.layout_id, d, P.街廓深度上限_m)
    assert 命中 > 0, "沒有任何候選走到單一脊線的格網分支（前提不成立）"


def test_深度上下限的yaml值須涵蓋實案深度():
    """實案 6 塊、平均深 89.9 m、最深 116.2 m——深度上下限要容得下它。

    ★ **不比街廓目標面積**：`街廓目標面積_m2` 是格網的**名目**格面積，
      而實得街廓面積約名目的 0.6~0.75 倍（街廓被公設取塊與不規則界線切過）。
      拿名目值去比實案的**實得**平均（0.881 ha）是假前提——
      名目 11,000~15,000 ㎡ 對應實得約 0.68~0.95 ha，兩組數字不可互換。
      名目與實得分別由 `test_名目列深不得超過深度上限` 與
      `test_街廓平均面積落在區間_不得斷言等於實案值` 把關。
    """
    P = load_placement_rules().params
    assert P.街廓深度下限_m <= 實案量級["街廓深度_m"] <= P.街廓深度上限_m, (
        P.街廓深度下限_m, P.街廓深度上限_m
    )
    # 最深街廓 116.2 m 也要在上限內，否則實案本身會被自己的參數擋掉
    assert P.街廓深度上限_m >= 116.2, P.街廓深度上限_m


# ══════════════════════════════════════════════ 四、路口 5 公尺截角


def test_截角只切兩邊都貼道路的頂點_不得削整條沿街邊界():
    """一塊方形街廓，只有**南側**貼道路面。

    南側兩個頂點各只有一條相鄰邊貼道路 → **不是路口**，不得截角。
    若實作改成「頂點貼道路就切」，這塊街廓的南側兩角都會被削掉。
    """
    blk = box(0.0, 0.0, 100.0, 100.0)
    road_south = box(-50.0, -10.0, 150.0, 0.0)
    new, cuts = chamfer_corners(blk, road_south, 5.0)
    assert cuts == [], cuts
    assert new.area == pytest.approx(blk.area, rel=1e-12)

    # 西南角：南側與西側都貼道路 → 是路口，切一刀
    road_L = unary_union([road_south, box(-10.0, -10.0, 0.0, 150.0)])
    new2, cuts2 = chamfer_corners(blk, road_L, 5.0)
    assert len(cuts2) == 1, cuts2
    # 截下來的是等腰直角三角形，腰長 5 → 面積 12.5
    assert cuts2[0].area == pytest.approx(12.5, rel=1e-6)


def test_截角面積必須回傳_不得憑空消失():
    blk = box(0.0, 0.0, 100.0, 100.0)
    road = unary_union([
        box(-10.0, -10.0, 110.0, 0.0), box(-10.0, -10.0, 0.0, 110.0),
        box(-10.0, 100.0, 110.0, 110.0), box(100.0, -10.0, 110.0, 110.0),
    ])
    new, cuts = chamfer_corners(blk, road, 5.0)
    assert len(cuts) == 4, len(cuts)
    assert new.area + sum(c.area for c in cuts) == pytest.approx(
        blk.area, rel=1e-12
    )


def test_截角在配置中存在且面積閉合維持():
    site, _ctx, lays = _swept(0.0)
    assert lays
    有截角 = [x for x in lays if x.params["路口截角_處數"] > 0]
    assert 有截角, [x.params["路口截角_處數"] for x in lays]
    for lay in lays:
        # 面積閉合：生成器自己會拋 AreaClosureError，這裡獨立再量一次，不靠它自證
        assert sum(pc.geom.area for pc in lay.parcels) == pytest.approx(
            site.area_m2, rel=1e-9
        ), lay.layout_id
        n = lay.params["路口截角_處數"]
        a = lay.params["路口截角_面積_m2"]
        # 每處截角面積上限 ＝ 腰長²/2 ＝ 12.5（腰長 5 m）
        assert a <= n * 12.5 + 1e-6, (lay.layout_id, n, a)
        assert (n == 0) == (a == 0.0), (lay.layout_id, n, a)


def test_截角判定面只取主次要道路_不含服務道路():
    """釘機制而非門檻：判定面若換成「全部道路面」，處數會倍增。

    ★ 兩個實作之間沒有門檻空間時的處理方式（CLAUDE.md 五之一）：
      把判定面的**中間量**寫進 params 再斷言它，不去調處數門檻。
    """
    _site, _ctx, lays = _swept(0.0)
    assert lays
    for lay in lays:
        assert lay.params["路口截角_判定面取層級"] == ["主要道路", "次要道路"], (
            lay.layout_id, lay.params.get("路口截角_判定面取層級")
        )
        assert "主要／次要道路" in lay.params["路口截角_依據"], (
            lay.params["路口截角_依據"]
        )


def test_截角長度取自yaml而非寫死():
    P = load_placement_rules().params
    assert P.路口截角_m == pytest.approx(實案量級["截角長_m"], abs=0.5)
    _site, _ctx, lays = _swept(0.0)
    assert lays[0].params["路口截角_m"] == pytest.approx(P.路口截角_m)


# ══════════════════════════════════════════════ 五、出入口兩處


def test_出入口處數為兩處且各處都達最小長度():
    _site, _ctx, lays = _swept(0.0)
    assert lays
    for lay in lays:
        segs = lay.params["出入口_各處接觸長度_m"]
        assert lay.params["出入口_處數"] == len(segs)
        # ★ 這一行是修掉「永真驗收條件」的那條防線：
        #   探針外脹會蹭出 1~2 m 的接觸（實測 [1.4, 1.9, 16.1, 21.9]），
        #   把它們算成出入口，「兩處」就對任何實作都成立。
        assert all(s >= MIN_ENTRANCE_M - 1e-6 for s in segs), (lay.layout_id, segs)


def test_接觸段分類_零星段不得被算成一處出入口():
    """★ 直接單元測分類規則。

    整合測試上這件事**零鑑別力**：合成基地不一定生得出零星接觸段，
    於是「把零星段也算成出入口」這個突變實測 **GREEN**
    （＝「兩處」這個驗收條件對任何實作都成立）。
    實案（善化）量到的正是 [1.4, 1.9, 16.1, 21.9]——用它當輸入。
    """
    大, 小 = split_entrance_segments([1.4, 1.9, 16.1, 21.9])
    assert 大 == [16.1, 21.9], 大
    assert 小 == [1.4, 1.9], 小
    # 邊界值：正好等於門檻者算一處（`>=`，不是 `>`）
    大2, 小2 = split_entrance_segments([MIN_ENTRANCE_M, MIN_ENTRANCE_M - 0.01])
    assert 大2 == [round(MIN_ENTRANCE_M, 1)] and len(小2) == 1
    # 互斥 ＋ 聯集為全部（順序無關）
    src = [0.6, 1.4, 8.0, 12.3, 30.0]
    大3, 小3 = split_entrance_segments(src)
    assert sorted(大3 + 小3) == sorted(round(x, 1) for x in src)
    assert not (set(大3) & set(小3))


def test_零星接觸段與出入口互斥且聯集為全部接觸():
    """分類門檻就是 `MIN_ENTRANCE_M`；兩個清單互斥、合計等於總接觸長度。"""
    _site, _ctx, lays = _swept(0.0)
    assert lays
    for lay in lays:
        大 = lay.params["出入口_各處接觸長度_m"]
        小 = lay.params["出入口_零星接觸段_m"]
        assert lay.params["出入口_一處最小長度_m"] == MIN_ENTRANCE_M
        assert all(s < MIN_ENTRANCE_M for s in 小), (lay.layout_id, 小)
        assert all(s >= MIN_ENTRANCE_M - 1e-6 for s in 大), (lay.layout_id, 大)
        assert lay.params["出入口_接觸臨路段長度_m"] == pytest.approx(
            sum(大) + sum(小), abs=0.35
        ), (lay.layout_id, 大, 小)


def test_出入口兩處的provenance必須標明不是法條():
    """不得誤引：本規範**不要求**二條獨立聯外道路（那是非都市總編 §26），
    二十五點也沒有「兩處」這個數字。
    """
    _site, _ctx, lays = _swept(0.0)
    prov = lays[0].params["出入口_處數provenance"]
    assert "使用者專業判斷" in prov
    assert "不是法條" in prov, prov
    assert "二十五" in prov, prov          # 明講二十五點沒有這個數字
    assert "非都市" in prov, prov          # 明講 §26 是另一種案型
    P = load_placement_rules().params
    assert P.provenance["出入口處數"] == "使用者專業判斷", P.provenance["出入口處數"]


def test_兩處出入口的間距不得小於門檻():
    P = load_placement_rules().params
    _site, _ctx, lays = _swept(0.0)
    命中 = 0
    for lay in lays:
        二 = lay.params["路網幾何細節"].get("第二處出入口")
        if not 二:
            continue
        命中 += 1
        a = Point(*lay.params["出入口_座標"])
        b = Point(*二["座標"])
        assert a.distance(b) >= P.出入口最小間距_m - 1e-6, (
            lay.layout_id, a.distance(b), P.出入口最小間距_m
        )
    # ★ 「分支確實被走到」——否則上面那條斷言是零斷言（`if` 為假時什麼都沒斷）
    assert 命中 > 0, (命中, len(lays))
    # ★ 且不得整批退化：多數候選要開得出第二處
    assert 命中 / len(lays) >= 0.5, (命中, len(lays))
    # ★ 開不出來的必須**留痕**：「不成立」與「沒有嘗試」在報表上長得一樣
    for lay in lays:
        d = lay.params["路網幾何細節"]
        if d.get("第二處出入口"):
            assert d.get("第二處出入口_未成立原因") is None, lay.layout_id
        else:
            assert d.get("第二處出入口_未成立原因"), lay.layout_id


def test_臨路段短於最小間距時開不出第二處且必須留原因():
    """★ 補「開不出第二處」那條分支的覆蓋。

    突變檢查實測：把 `第二處出入口_未成立原因` 改成恆為 None 仍然 **GREEN**——
    合成基地上每個候選都開得出第二處，`else` 分支從未執行，那些斷言是**零斷言**。
    這裡用一段**短於最小間距**的臨路段強迫它走進去。
    """
    P = load_placement_rules().params
    site = mk_site(300.0, 300.0)
    # 臨路段長度 ≈ 周長 × 0.025 ＝ 30 m < 出入口最小間距 40 m
    ctx = ctx_for(site, access=(0.90, 0.925), agriculture=(0.10, 0.72),
                  community=(0.75, 0.88), access_compass="北",
                  ag_compass="南", comm_compass="東")
    臨路長 = ctx.reading.primary_access.length_m
    assert 臨路長 < P.出入口最小間距_m, (臨路長, P.出入口最小間距_m)
    lays = generate(site, ctx, dict(GEN_PARAMS, effective_park_green_ratio=_TH))
    assert lays, "短臨路段不得導致淘汰——開不出第二處只是少一處，不是無解"
    for lay in lays:
        d = lay.params["路網幾何細節"]
        assert d.get("第二處出入口") is None, lay.layout_id
        原因 = d.get("第二處出入口_未成立原因")
        assert 原因, f"{lay.layout_id} 開不出第二處卻沒留原因"
        assert any("最小間距" in x or "容不下" in x for x in 原因), 原因
        assert lay.params["出入口_處數"] == 1, lay.params["出入口_各處接觸長度_m"]


def test_出入口處數目標為yaml值且實得不得超過它():
    P = load_placement_rules().params
    _site, _ctx, lays = _swept(0.0)
    for lay in lays:
        assert lay.params["出入口_處數目標"] == P.出入口處數
        assert lay.params["出入口_處數"] <= P.出入口處數, (
            lay.layout_id, lay.params["出入口_處數"]
        )


# ══════════════════════════════════════════════ 六、道路層級的分布


def test_無二十公尺以上層級且十公尺以上者過半():
    """原則檔④：實案 8／10／16~19 三級，≥20 m 為 0.0%、≥10 m 佔 59.5%。

    06R 初版的 ≥20 m 佔 0.1%——「有一條大路」不等於「層級形成」。
    """
    _site, _ctx, lays = _swept(0.0)
    assert lays
    for lay in lays:
        p = lay.params
        assert p["道路層級_有20m以上級"] is False, p["道路層級寬度_m"]
        assert p["道路層級_最大寬度_m"] < 20.0
        assert p["道路層級_寬度10m以上佔道路面積比"] >= 0.50, (
            lay.layout_id, p["道路層級_寬度10m以上佔道路面積比"]
        )


def test_層級寬度達上限者必須硬錯(tmp_path):
    """載入器護欄：把某一層改成 20 m 就該硬錯，不得靜默接受。"""
    raw = yaml.safe_load(DEFAULT_STRATEGY_FILE.read_text(encoding="utf-8"))
    raw["配置參數"]["道路層級寬度_m"]["主要道路"] = 20.0
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(StrategyError) as e:
        load_placement_rules(p)
    assert "上限" in str(e.value) or "20" in str(e.value)


def test_十公尺以上佔比的分母是逐層扣除後的道路面積():
    """分母若改成各層 buffer 面積相加，交叉口會被重複計入而灌水。"""
    _site, _ctx, lays = _swept(0.0)
    for lay in lays:
        層 = lay.params["道路層級面積_m2"]
        s = sum(層.values())
        大 = sum(層[t] for t in 層 if lay.params["道路層級寬度_m"][t] >= 10.0)
        assert lay.params["道路層級_寬度10m以上佔道路面積比"] == pytest.approx(
            大 / s, rel=2e-3
        ), (lay.layout_id, 大, s)


# ══════════════════════════════════════════════ 七、留痕機制的比例／數量斷言


def test_滯洪與公園合併時必須列人工確認地下式_且比例可驗():
    """合併後編為「公園兼滯洪池」才全額計入三十六點，而該計入方式隱含
    「滯洪為地下式」的前提——本產線分辨不出地上／地下。

    ★ 「允許但要留痕」的雙保險：①合併 ⇔ 留痕（不變式）；
      ②合併候選佔全批的比例落在區間（整批都合併或都不合併都不對）。
    """
    _site, _ctx, lays = _swept(0.0)
    assert lays
    合併 = 0
    for lay in lays:
        m = lay.params["滯洪型式"] == "與公園合併"
        留痕 = "⚠公園兼滯洪池_須人工確認地下式" in lay.params
        assert m == 留痕, (lay.layout_id, lay.params["滯洪型式"], 留痕)
        if m:
            合併 += 1
            uses = {pc.use for pc in lay.parcels}
            assert "公園兼滯洪池" in uses, uses
            assert "公園兼滯洪池" in PARK_GREEN_USES
    # ★ 分支確實被走到，且不是整批
    assert 0.2 <= 合併 / len(lays) <= 0.8, (合併, len(lays))


def test_方位基準切回時才留痕_不得恆亮():
    """★ 這條守的是我自己在 06R2 寫出的**恆真警示**：
    `if road_orientation != "正向"` 把使用者當時的決定寫死成字面量，
    YAML 預設改為主導邊界後，該警示對每一個候選都成立（且內容過期）。
    """
    P = load_placement_rules().params
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    _s, _c, 預設 = _swept(0.0)
    assert 預設[0].params["道路方位基準"] == P.道路方位基準
    for lay in 預設:
        assert "⚠道路方位基準已切回" not in lay.params, lay.layout_id

    其他 = [o for o in ROAD_ORIENTATIONS if o != P.道路方位基準]
    assert 其他, ROAD_ORIENTATIONS
    切回 = generate(
        site, ctx,
        dict(GEN_PARAMS, effective_park_green_ratio=_TH, road_orientation=其他[0]),
    )
    assert 切回
    for lay in 切回:
        w = lay.params.get("⚠道路方位基準已切回")
        assert w, lay.layout_id
        assert P.道路方位基準 in w, w


def test_次級格網未實作時必須留痕_不得只是不做():
    """實案確有一組次級格網（394 m）。本產線全區單一主導方向，**未實作**——
    這件事要在明細裡看得到，不是安靜地不做。
    """
    poly = _seg_poly([(85.0, 200.0), (85.0, 100.0), (40.0, 150.0), (40.0, 120.0)])
    assert not poly.is_empty
    _主, det = dominant_boundary_bearing(poly)
    assert "★次級格網" in det, det
    assert "尚未實作" in det["★次級格網"]


# ══════════════════════════════════════════════ 八、確定性


def test_兩次生成完全相同_含新增的截角與第二出入口():
    site = mk_site(300.0, 300.0)
    ctx = ctx_for(site, **LARGE_AG)
    kw = dict(GEN_PARAMS, effective_park_green_ratio=_TH)
    a = generate(site, ctx, kw)
    b = generate(site, ctx, kw)
    assert [x.layout_id for x in a] == [x.layout_id for x in b]
    for x, y in zip(a, b):
        assert x.params["路口截角_處數"] == y.params["路口截角_處數"]
        assert x.params["路口截角_面積_m2"] == y.params["路口截角_面積_m2"]
        assert x.params["出入口_各處接觸長度_m"] == y.params["出入口_各處接觸長度_m"]
        assert x.params["基準格網方位_度"] == y.params["基準格網方位_度"]
        assert [round(p.geom.area, 6) for p in x.parcels] == [
            round(p.geom.area, 6) for p in y.parcels
        ]
