# -*- coding: utf-8 -*-
"""生成器的**幾何工具層**測試：畸零地處理、臨路探針、軸線→路網、取塊。

判讀驅動的七步作業順序與其退化型態在 `test_generate_06r.py`。

## ★ 2026-09-01（ticket 06R）：以「遞迴切分」為對象的測試已退場

CLAUDE.md 五之一節的硬規則 2：**斷言的對象被正當汰換時，該斷言要跟著退場**，
不是留著當裝飾。判別法：**舊機制若還在，這條斷言會不會失效？**
會 ＝ 對象已替換（該退場）；不會 ＝ 有人在放水（不准動）。

下表逐條記錄退場的斷言、它的對象、以及概念上的接手者。沒有任何一條是
「為了讓測試變綠」而刪的——每一條的對象都已從產線移除（留著會 ImportError），
或者在新機制下恆綠而讓人誤以為有防線。

| 退場的測試 | 對象（已從產線移除） | 概念接手者 |
|---|---|---|
| `test_參數掃描產生候選集` 的組合數斷言 | `SWEEP_AXIS_NAMES × SWEEP_BLOCK_DEPTH_M × SWEEP_ROAD_TIERS × 3 策略` | `test_generate_06r.py::test_四個掃描維度的笛卡兒積` |
| `test_軸向重複不得產出兩份相同候選` | 「切分方向」掃描維度（矩形基地上還會塌縮成一種：`vertical = w >= h` 恆切長邊） | `test_候選之間確實不同`（幾何簽章去重仍在） |
| `test_三個切分方向檔位`／`test_斜置基地的長軸被正確辨識` | `subdivide.axis_options`／`mrr_long_axis_deg` | 方向改由出入口的內向法向決定 → 本檔 `test_內向法向以是否落在基地內判定` |
| `test_道路網連通性被檢查`／`test_狹長基地的切分只有單一方向` | `subdivide.plan_cuts`／`Skeleton` | 本檔「軸線 → 路網」節四條 |
| `test_錨點硬約束介面存在且不得被靜默忽略` | `plan_cuts(forced_axes=)` 的 `NotImplementedError` | `test_既有街道端頭未作為硬約束必須明講`（改為**留痕**而非拒絕：06R 的軸線本來就由判讀導出，07 只是再加軸線，不再需要一個拒絕用的參數） |
| `test_份額過小必須重分配而非硬配`／`test_份額全部過小時併給比例最大者`／`test_策略未配置項必須被記錄`／`test_補足比例總和不為一必須硬錯` | `siting._placement_targets` 與「補足比例」策略模型（隔離綠帶量化後前提不成立，見 `公設配置策略.yaml` 的 `已作廢` 節） | 無——該機制解決的問題（比例份額小於最小街廓面積）只在比例模型下存在 |
| `test_公設不得超出規劃比例` | `params["公設規劃比例"]`（比例模型的產物） | `test_公設比例不得低於範圍內目標亦不得大幅超額`（上下界都守，改對照範圍內目標） |
| `test_不得供應全部壓在法定下限的貧弱路網` | `SWEEP_ROAD_TIERS` 檔位清單 | `test_道路層級真的形成且寬度分布可驗證`（改對照 YAML 的單一組層級寬度，且斷言 `max > 8.0`） |
| `test_策略檔載入且每條都標provenance` 等四條 YAML 硬錯測試 | `load_siting_rules` 與 `配置策略` 節 | `test_配置規則載入且每項都標provenance` 等七條（新增「層級寬度不遞減硬錯」「作業順序排錯硬錯」「隔離綠帶寬度低於法定下限硬錯」三道原本沒有的防線） |
| `test_無錨點時區位標記為規則推定` | 「錨點恆為空 → 區位必為規則推定」這個前提（06R 的區位由**判讀**決定，`computed=True`） | `test_判讀有社區介面時區位是實算而非規則推定` ＋ `test_鄰既有社區側無社區介面時退回街道端頭再退回方位預設` |
| `test_生不出候選時明確報錯並附淘汰統計`／`test_狹長基地的淘汰理由不得誤指為凹形` | 68 公尺斷崖（＝2×街廓目標深度＋路寬；深度檔位已退場） | `test_剪枝後只剩主軸必須淘汰_一條路不是路網`（同樣要求訊息含「路網無交叉」且不得誤指凹形） |

本檔留下的都是**機制未變**的測試，加上取代 `plan_cuts` 的 `build_road_network`
新測試。
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from landuse_plan.generate import MIN_FRONTAGE_M, cut_piece
from landuse_plan.geom_hygiene import (
    clean_blocks,
    has_min_width,
    interior_angles,
    is_sliver,
    parts_of,
    trim_spikes,
)
from landuse_plan.subdivide import (
    TIER_ORDER,
    Axis,
    build_road_network,
    clip_line_component,
    frontage_length,
    inward_normal_math_deg,
    road_probe,
    work_frame,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


# ══════════════════════════════════════════════════ 畸零地處理


def test_銳角針尖被弦切除():
    """布袋306 型的針尖：60 ㎡、1.9 度，附在 60,000 ㎡ 的基地角上。

    面積趨近零、肉眼看不見，但距離測試照樣命中——正是要剔除的東西。
    """
    spike = Polygon([(0, 0), (300, 0), (300, 200), (0, 200), (-60, 199), (0, 198)])
    angs = interior_angles(spike)
    assert min(angs) < 45.0, "測資本身必須含銳角，否則這條測試沒測到東西"
    trimmed, cuts, _ = trim_spikes(spike, min_angle_deg=45.0)
    assert cuts, "應切下碎片"
    assert trimmed.area < spike.area
    assert abs((trimmed.area + sum(c.area for c in cuts)) - spike.area) < 1e-6, (
        "切下的面積必須回傳，不得丟棄——丟棄會讓分區面積總和短少"
    )


def test_大面積銳角不得被切除():
    """`max_cut_frac` 護欄：尖端佔全區 28.6% 時不是畸零地，是基地的一部分。

    切掉它等於憑空沒收四分之一的土地。此時保留原狀並留下註記。
    """
    big = Polygon([(0, 0), (100, 0), (100, 50), (0, 50), (-80, 26)])
    assert min(interior_angles(big)) < 45.0
    trimmed, cuts, notes = trim_spikes(big, min_angle_deg=45.0)
    assert not cuts and trimmed.area == pytest.approx(big.area)
    assert any("找不到可切之弦" in n for n in notes), "拒絕切除必須留下痕跡"


def test_凹頂點不得被誤判為銳角尖端():
    """split_road 原版以 acos 取夾角，300° 的凹角會被算成 60°。

    本模組改取真內角。這條測試把該差異釘住：凹角回傳 > 180°。
    """
    concave = Polygon([(0, 0), (100, 0), (100, 100), (50, 40), (0, 100)])
    assert max(interior_angles(concave)) > 180.0
    _, cuts, _ = trim_spikes(concave, min_angle_deg=45.0)
    assert not cuts, "凹頂點不是尖端，不得被切除"


def test_布袋306型細縫必須被判為細條():
    """實際踩過的反例：0.49 ㎡／44 公尺、寬約 1 公分的數值細縫。

    它讓整條界線的留設義務判定翻轉，而程式全程沒有任何錯誤訊息
    （衍古〈幾何差集的隱形產物會翻轉法律判定〉）。
    """
    sliver = box(0, 0, 44.0, 0.011)
    assert is_sliver(sliver, min_width_m=1.5, min_area_m2=200.0)
    assert not has_min_width(sliver, 1.5)


def test_正常街廓不得被誤判為細條():
    assert not is_sliver(box(0, 0, 40, 44), min_width_m=12.0, min_area_m2=200.0)


def test_畸零地處理不丟棄面積():
    blocks = [
        Polygon([(0, 0), (100, 0), (100, 50), (0, 50), (-80, 26)]),  # 帶尖端
        box(200, 0, 244, 0.5),  # 細條
        box(300, 0, 340, 44),  # 正常
    ]
    res = clean_blocks(blocks, min_width_m=12.0, min_area_m2=200.0, min_angle_deg=45.0)
    before = sum(b.area for b in blocks)
    after = sum(p.area for p in res.kept) + res.offcut_area_m2
    assert abs(before - after) < 1e-6, "kept ＋ offcuts 必須守恆"
    assert res.offcuts, "細條與尖端碎片應進 offcuts"


# ══════════════════════════════════════════════════ 臨路探針（幻影臨路防線）
#
# 道路實體部分：x >= 50。細帶沿 y=50 由 x=0 接到 x=50，寬度 w。


def _road_with_band(w: float):
    return unary_union([box(50, 0, 100, 100), box(0, 50 - w / 2, 50, 50 + w / 2)])


def _parcel_on_band(w: float):
    """坐落在細帶上緣、離實體道路 30 公尺的地塊。"""
    return box(0, 50 + w / 2, 20, 70)


@pytest.mark.parametrize(
    "w, 應視為臨路",
    [
        (0.05, False),  # 遠窄於 2×_TRACE_M，必被侵蝕掉
        (0.19, False),  # 剛好在作用域內（斷點實測：0.19 擋、0.21 不擋）
        (0.21, True),   # 已超過作用域——**幾何上真實存在的窄帶擋不住**
    ],
)
def test_細帶臨路依寬度決定是否被侵蝕(w, 應視為臨路):
    """★ 釘住 `_TRACE_M` 的**實際作用域**，包含它擋不住的那一側。

    作用域：寬度 < 2×`_TRACE_M` ＝ 0.2 公尺。對 1e-13 級的差集殘渣有約 12 個
    數量級的餘裕；但**幾何上真實存在的窄帶（≥0.2 m）擋不住**，
    那種情形要靠上游的畸零地處理與逐零件檢查。
    """
    road = _road_with_band(w)
    parcel = _parcel_on_band(w)
    assert parcel.distance(box(50, 0, 100, 100)) == pytest.approx(30.0), "測資：離實體道路 30 m"

    f = frontage_length(parcel, road)
    if 應視為臨路:
        assert f > MIN_FRONTAGE_M, f"寬 {w} m 的細帶是真實幾何，不該被侵蝕掉（實測 {f:.2f}）"
    else:
        assert f == pytest.approx(0.0), f"寬 {w} m 的細帶必須被侵蝕掉（實測 {f:.2f}）"


def test_關掉侵蝕就會量出幻影臨路():
    """★ 注入 `trace_m=0`，證明修法一旦被移除立刻出現幻影臨路。

    一塊離實體道路 30 公尺的地塊，靠一條 5 公分寬的帶子拿到 20 公尺臨路長度
    ——臨路檢核會過，但那條路不存在。
    """
    road = _road_with_band(0.05)
    parcel = _parcel_on_band(0.05)

    幻影 = frontage_length(parcel, probe=road_probe(road, trace_m=0.0))
    assert 幻影 > MIN_FRONTAGE_M, (
        "關掉侵蝕後必須量出幻影臨路，否則這條測試沒有在測 _TRACE_M"
    )
    assert frontage_length(parcel, road) == pytest.approx(0.0), "開著侵蝕就不該有幻影"


def test_侵蝕不得誤殺真正臨路的街廓():
    """偽陰性方向：法定下限 8 公尺的道路，10 公分侵蝕不得動到它。"""
    road = box(0, 0, 100, 8.0)
    blk = box(10, 8.0, 50, 40)
    assert frontage_length(blk, road) > MIN_FRONTAGE_M


def test_探針必須外脹出探測距離():
    """★ 偽陰性方向的防線：街廓與道路是互補的差集產物，理論上共用邊座標完全相同，
    但道路面在配置前後是兩次獨立的 difference，共用邊差到 1e-13，
    「線落在多邊形邊界上」的交集就回傳空集——實測：一塊公園配置時通過臨路檢查，
    輸出後量到 0.00 公尺。

    這條斷言探針的**契約**：它必須嚴格包住道路並向外脹出探測距離。
    只斷言「某個街廓量得到臨路」是不夠的——共用邊恰好精確時那條也會綠。
    """
    road = box(0, 0, 100, 8.0)
    probe = road_probe(road)
    assert probe.contains(road), "探針必須包住整條道路"
    外側 = Point(50, 8.0 + 0.02)  # 在道路外 2 公分（小於 _FRONTAGE_PROBE_M）
    assert not road.contains(外側)
    assert probe.contains(外側), (
        "探針沒有向外脹出探測距離：共用邊差 1e-13 時就會量到 0.00 公尺（偽陰性）"
    )


def test_探針可預先算好重複使用():
    """量很多塊街廓時 probe 只算一次；兩種呼叫法必須給相同答案。"""
    road = box(0, 0, 100, 10)
    blk = box(0, 10, 40, 40)
    assert frontage_length(blk, road) == pytest.approx(
        frontage_length(blk, probe=road_probe(road))
    )


def test_臨路長度逐零件加總():
    """取塊後的用地可能是 MultiPolygon（凹形街廓被矩形切成兩塊），沒有 `.exterior`。"""
    road = box(0, 0, 200, 10)
    two = unary_union([box(10, 10, 40, 40), box(100, 10, 130, 40)])
    assert two.geom_type == "MultiPolygon"
    assert frontage_length(two, road) == pytest.approx(60.0, abs=0.5)


# ══════════════════════════════════════════════════ 軸線 → 路網
#
# 取代已退場的 `plan_cuts`／`Skeleton` 測試。連通性以**幾何零件數**判定，
# 不用 epsilon buffer：〈幾何差集的隱形產物會翻轉法律判定〉的教訓是拿趨近零的量
# 做判定會出事。


def test_軸線路網的連通性以零件數判定():
    core = box(0, 0, 300, 300)
    交叉 = build_road_network(
        core,
        (
            Axis(line=LineString([(0, 150), (300, 150)]), width_m=15.0, tier="主要道路", role="主"),
            Axis(line=LineString([(150, 0), (150, 300)]), width_m=10.0, tier="次要道路", role="次"),
        ),
    )
    assert 交叉.parts == 1 and 交叉.primary_parts == 1
    assert len(交叉.blocks) == 4, "十字路網應切出四塊街廓"

    平行 = build_road_network(
        core,
        (
            Axis(line=LineString([(0, 100), (300, 100)]), width_m=15.0, tier="主要道路", role="主"),
            Axis(line=LineString([(0, 200), (300, 200)]), width_m=10.0, tier="次要道路", role="次"),
        ),
    )
    assert 平行.parts == 2, "兩條平行道路互不相接，路網不連通"
    assert len(平行.blocks) == 3


def test_主要道路自身不連續會被回報():
    """主軸被可配置範圍切斷時，`primary_parts > 1`——不得靜默當成一條路。"""
    core = unary_union([box(0, 0, 100, 100), box(200, 0, 300, 100)])
    net = build_road_network(
        core,
        (Axis(line=LineString([(0, 50), (300, 50)]), width_m=15.0, tier="主要道路", role="主"),),
    )
    assert net.primary_parts == 2


def test_層級面積之和恆等於道路面積():
    """★ 各層 buffer 面積**相加**會把交叉口重複計入，於是「寬 ≥15 m 者佔道路面積
    X%」這個要用來驗證層級的數字會被灌水。逐層扣除之後三層之和恆等於道路面積。"""
    core = box(0, 0, 300, 300)
    net = build_road_network(
        core,
        (
            Axis(line=LineString([(0, 150), (300, 150)]), width_m=15.0, tier="主要道路", role="主"),
            Axis(line=LineString([(150, 0), (150, 300)]), width_m=10.0, tier="次要道路", role="次"),
            Axis(line=LineString([(75, 0), (75, 300)]), width_m=8.0, tier="服務道路", role="服"),
        ),
    )
    assert sum(net.tier_area_m2.values()) == pytest.approx(net.road_area_m2, rel=1e-9)
    assert set(net.tier_area_m2) == set(TIER_ORDER)
    naive = 300 * 15.0 + 300 * 10.0 + 300 * 8.0
    assert net.road_area_m2 < naive - 100.0, "測資必須真的有重疊，否則本條無鑑別力"
    assert net.tier_area_m2["主要道路"] == pytest.approx(300 * 15.0, rel=1e-9), (
        "最高層級不被扣減，其面積即為完整的帶面積"
    )


def test_未知層級必須硬錯():
    with pytest.raises(ValueError, match="道路層級"):
        Axis(line=LineString([(0, 0), (1, 1)]), width_m=8.0, tier="巷道", role="x")


def test_無軸線時回空路網而非爆炸():
    net = build_road_network(box(0, 0, 100, 100), ())
    assert net.parts == 0 and net.road.is_empty
    assert set(net.tier_area_m2) == set(TIER_ORDER)


def test_軸線裁切只取含起點的那一段連續截線():
    """★ 直接用 `line.intersection(poly)` 會回 MultiLineString：整條拿去 buffer 會
    產出互不相接的平行路段，而**長度會是各段之和**——「主軸在基地內長 200 公尺」
    這種數字就會憑空多出基地外那幾段。

    同型錯誤在 `reading._local_road_width` 已踩過一次（射線穿過兩條路，
    `intersection.length` 把兩條相加，10 m 路量成 30 m）。
    """
    poly = unary_union([box(0, 0, 100, 100), box(200, 0, 300, 100)])
    line = LineString([(-10, 50), (310, 50)])
    naive = line.intersection(poly)
    assert naive.geom_type == "MultiLineString" and naive.length == pytest.approx(200.0)
    seg = clip_line_component(line, poly, Point(0, 50))
    assert seg.length == pytest.approx(100.0), "只能取含起點的那一段"
    遠端 = clip_line_component(line, poly, Point(300, 50))
    assert 遠端.bounds[0] >= 199.0, "起點在遠端時要取遠端那一段"
    assert clip_line_component(LineString([(0, 500), (300, 500)]), poly, Point(0, 500)) is None


def test_內向法向以是否落在基地內判定():
    """★ 不用頂點順序（環的方向會因資料源而異：`box()` 是逆時針、部分 shp 順時針），
    也不用 `acos` 夾角（凹頂點會回 360° 減內角）。"""
    poly = box(0, 0, 100, 100)
    ang = inward_normal_math_deg(poly, Point(50, 0))  # 南邊界 → 內向 +Y
    assert ang is not None
    assert math.cos(math.radians(ang)) == pytest.approx(0.0, abs=1e-6)
    assert math.sin(math.radians(ang)) == pytest.approx(1.0, abs=1e-6)
    ang = inward_normal_math_deg(poly, Point(100, 50))  # 東邊界 → 內向 −X
    assert math.cos(math.radians(ang)) == pytest.approx(-1.0, abs=1e-6)
    assert inward_normal_math_deg(poly, Point(50, 50)) is None, "不在外環上的點不猜方向"


def test_凹邊界的內向法向仍指向基地內():
    """L 形基地的凹邊界：頂點順序法會給錯，落點測試不會。"""
    g = Polygon([(0, 0), (200, 0), (200, 80), (80, 80), (80, 200), (0, 200)])
    ang = inward_normal_math_deg(g, Point(140, 80))  # 凹角所在的水平邊
    assert ang is not None
    r = math.radians(ang)
    probe = Point(140 + math.cos(r) * 0.5, 80 + math.sin(r) * 0.5)
    assert g.contains(probe), "內向法向必須指向基地內"
    assert math.sin(r) < 0, "該邊的基地在南側，內向應為 −Y"


def test_工作座標系往返不失真():
    """出入口的內向法向就是本產線的自然座標軸；往返必須是恆等變換。"""
    g = Polygon([(190_000, 2_540_000), (190_300, 2_540_020), (190_280, 2_540_260)])
    to_work, to_world = work_frame(Point(190_000, 2_540_000), 37.0)
    work = to_work(g)
    assert abs(work.bounds[0]) < 400 and abs(work.bounds[1]) < 400, (
        "工作座標系必須把幾何搬到原點附近（六位數座標下的浮點行為才不會混進來）"
    )
    back = to_world(work)
    assert back.symmetric_difference(g).area < 1e-6


# ══════════════════════════════════════════════════ 取塊工具


# cut_piece 實際會回傳的取法名稱。★ 初版寫成 ("條帶", "角隅")，而「角隅」
# 這個值**根本不存在**（實際是 角隅+／角隅-）；當時綠燈純粹因為測資恰好走條帶。
CUT_MODES = ("條帶", "角隅+", "角隅-")


def test_取塊不損失面積():
    blk = box(0, 0, 60, 60)
    piece, rest, mode = cut_piece(blk, (0.0, 1.0), 1200.0, min_width_m=12.0)
    assert abs((piece.area + rest.area) - blk.area) < 1e-6
    assert abs(piece.area - 1200.0) < 1.0
    assert mode in CUT_MODES


def test_條帶不合格時改走角隅取法():
    """★ 讓測資真的走到角隅分支，否則「角隅」那兩個回傳值從未被任何測試碰過。

    60×60 的街廓要取 300 ㎡：整寬條帶只有 5 公尺寬（< 12 m 最小寬度），
    必須改用角隅矩形（約 17.3×17.3）。
    """
    blk = box(0, 0, 60, 60)
    out = cut_piece(blk, (0.0, 1.0), 300.0, min_width_m=12.0, min_area_m2=200.0)
    assert out is not None, "角隅取法應能取出合格的 300 ㎡ 塊"
    piece, rest, mode = out
    assert mode.startswith("角隅"), f"預期走角隅分支，實際 {mode}"
    assert mode in CUT_MODES
    assert piece.area == pytest.approx(300.0, abs=1.0)
    assert abs((piece.area + rest.area) - blk.area) < 1e-6


def test_取塊寧可回None也不產生細長塊():
    blk = box(0, 0, 60, 60)
    assert cut_piece(blk, (0.0, 1.0), 60.0, min_width_m=12.0) is None, (
        "60 ㎡ 的條帶只有 1 公尺寬，必須拒絕而非產出細長公設"
    )


def test_取塊在偏好側():
    blk = box(0, 0, 60, 60)
    piece, _rest, _m = cut_piece(blk, (0.0, 1.0), 1200.0, min_width_m=12.0)
    assert piece.centroid.y > blk.centroid.y, "偏好方向為北，取出塊應在北側"


def test_取塊逐零件判定_剩餘塊的每個零件都要合格():
    """★ 初版對整個剩餘幾何呼叫 `has_min_width`，多零件時只要其中一個夠寬就過。

    U 形街廓取走中央條帶後剩下兩塊，其中一塊寬度不足——必須整個取法作廢。
    """
    blk = Polygon([(0, 0), (60, 0), (60, 60), (48, 60), (48, 20), (12, 20), (12, 60), (0, 60)])
    out = cut_piece(blk, (0.0, 1.0), 300.0, min_width_m=14.0, min_area_m2=200.0)
    if out is not None:
        _piece, rest, _m = out
        for part in parts_of(rest):
            assert has_min_width(part, 14.0), "剩餘塊的每個零件都要有實體寬度"
            assert part.area >= 200.0


def test_取塊必須是單一多邊形():
    """一宗用地被切成互不相連的兩塊，其中一塊往往就是不臨路的畸零地。"""
    blk = Polygon([(0, 0), (60, 0), (60, 60), (48, 60), (48, 20), (12, 20), (12, 60), (0, 60)])
    out = cut_piece(blk, (0.0, 1.0), 900.0, min_width_m=10.0, min_area_m2=100.0)
    if out is not None:
        piece, _rest, _m = out
        assert piece.geom_type == "Polygon" and len(parts_of(piece)) == 1
