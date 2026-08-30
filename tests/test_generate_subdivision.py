# -*- coding: utf-8 -*-
"""ticket 06 生成器骨幹的驗收測試。

依 spec「什麼算好測試」：只測外部行為與**已知退化型態**，不斷言「配置應該長什麼樣」
——後者沒有唯一解，寫了就是把當下的實作凍成規格。

因此這裡斷言的是：
  - 確定性（同輸入同輸出，且跨行程、跨 hash seed）
  - 面積閉合（分區總和不變式）
  - 畸零地確實被處理，且**面積不被丟棄**
  - spec 驗收三列舉的退化型態不出現
  - 設計判斷（YAML）缺 provenance／用地不在白名單／比例和不為 1 一律硬錯
  - ticket 07 的錨點介面存在，且**不會被靜默忽略**
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from functools import lru_cache
from pathlib import Path

import pytest
from shapely import make_valid
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from landuse_plan.context import build_context
from landuse_plan.generate import (
    MIN_FRONTAGE_M,
    SWEEP_AXIS_NAMES,
    SWEEP_BLOCK_DEPTH_M,
    SWEEP_ROAD_TIERS,
    GenerationError,
    _placement_targets,
    cut_piece,
    generate,
    generate_with_report,
)
from landuse_plan.geom_hygiene import (
    clean_blocks,
    has_min_width,
    interior_angles,
    is_sliver,
    trim_spikes,
)
from landuse_plan.metrics import (
    PARK_GREEN_USES,
    PUBLIC_FACILITY_USES,
    AreaClosureError,
    metrics_from_layout,
)
from landuse_plan.seams import VALID_USES, Anchor, Context, Site, UnknownUseError
from landuse_plan.siting import StrategyError, load_siting_rules, resolve_direction
from landuse_plan.subdivide import axis_options, frontage_length, plan_cuts, road_probe

REPO_ROOT = Path(__file__).resolve().parents[1]


def mk(coords, name="測試基地") -> Site:
    g = Polygon(coords)
    return Site(geom=g, area_m2=g.area, source=name)


SQUARE = [(0, 0), (100, 0), (100, 100), (0, 100)]
RECT = [(0, 0), (300, 0), (300, 200), (0, 200)]
LSHAPE = [(0, 0), (300, 0), (300, 150), (150, 150), (150, 300), (0, 300)]
USHAPE = [(0, 0), (300, 0), (300, 250), (220, 250), (220, 90), (80, 90), (80, 250), (0, 250)]
PENTAGON = [(0, 0), (320, 20), (360, 220), (160, 300), (20, 180)]
SPIKY = [(0, 0), (400, 0), (400, 200), (200, 200), (0, 205), (-120, 201)]
NARROW = [(0, 0), (600, 0), (600, 60), (0, 60)]

SHAPES = {
    "方形": SQUARE,
    "矩形": RECT,
    "L形": LSHAPE,
    "U形凹多邊形": USHAPE,
    "五邊形": PENTAGON,
    "帶銳角尖端": SPIKY,
}


def _ctx(site: Site) -> Context:
    return build_context(site)


@lru_cache(maxsize=None)
def swept(name: str):
    """跑一次掃描並快取。

    generate() 是確定性的，快取不會遮蔽任何行為；確定性測試本身刻意**不**走快取，
    直接連呼叫兩次。這裡純粹是不想讓同一份掃描在 20 條測試裡各跑一遍
    （五邊形一次掃描 81 組要 7.6 秒）。
    """
    site = mk(SHAPES[name])
    return site, tuple(generate(site, _ctx(site)))


# ══════════════════════════════════════════════════ 確定性


def _signature(layouts) -> str:
    """完整簽章：id、params、每筆用地與其 WKT。比對用地順序也比對幾何。"""
    return json.dumps(
        [
            {
                "id": l.layout_id,
                "params": l.params,
                "parcels": [[p.use, p.geom.wkt] for p in l.parcels],
            }
            for l in layouts
        ],
        ensure_ascii=False,
        sort_keys=True,
    )


@pytest.mark.parametrize("name", list(SHAPES))
def test_同輸入同參數必得同輸出(name):
    """ticket 01 立下、ticket 06 繼承的紀律。連 WKT 都必須逐字相同。"""
    site = mk(SHAPES[name])
    ctx = _ctx(site)
    assert _signature(generate(site, ctx)) == _signature(generate(site, ctx))


def test_確定性跨行程且不受hash_seed影響():
    """set 迭代順序與 str hash 有關；同行程內比對抓不到這類錯。

    以兩個不同的 PYTHONHASHSEED 各跑一次獨立行程，斷言簽章一致。
    """
    code = textwrap.dedent(
        """
        import hashlib, json, sys
        sys.path.insert(0, r"{src}")
        from shapely.geometry import Polygon
        from landuse_plan.seams import Site
        from landuse_plan.context import build_context
        from landuse_plan.generate import generate
        g = Polygon({coords})
        s = Site(geom=g, area_m2=g.area, source="x")
        ls = generate(s, build_context(s))
        blob = json.dumps(
            [[l.layout_id, l.params, [[p.use, p.geom.wkt] for p in l.parcels]] for l in ls],
            ensure_ascii=False, sort_keys=True)
        print(hashlib.sha256(blob.encode("utf-8")).hexdigest())
        """
    ).format(src=str(REPO_ROOT / "src"), coords=PENTAGON)

    digests = []
    for seed in ("0", "1", "12345"):
        env = dict(os.environ, PYTHONHASHSEED=seed, PYTHONIOENCODING="utf-8")
        out = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=True,
        )
        digests.append(out.stdout.strip())
    assert len(set(digests)) == 1, f"不同 hash seed 產出不同結果：{digests}"


def test_沒有使用亂數或時間戳():
    """來源層級的防線：生成器相關模組不得 import random／time／datetime。"""
    for mod in ("generate.py", "subdivide.py", "siting.py", "geom_hygiene.py"):
        src = (REPO_ROOT / "src" / "landuse_plan" / mod).read_text(encoding="utf-8")
        for banned in ("import random", "import time", "import datetime", "uuid"):
            assert banned not in src, f"{mod} 出現 {banned}——確定性會失守"


# ══════════════════════════════════════════════════ 參數掃描


def test_參數掃描產生候選集():
    site = mk(RECT)
    layouts, rep = generate_with_report(site, _ctx(site))
    assert rep.combinations == len(SWEEP_AXIS_NAMES) * len(SWEEP_BLOCK_DEPTH_M) * len(
        SWEEP_ROAD_TIERS
    ) * 3, "四維笛卡兒積：3 方向 × 3 深度 × 3 路寬 × 3 策略"
    assert len(layouts) > 1, "參數掃描必須產出多個候選，否則沒有可挑的解空間"
    assert len({l.layout_id for l in layouts}) == len(layouts), "layout_id 不得重複"


def test_候選之間確實不同():
    """掃描維度若沒有真的生效，會產出一堆一模一樣的方案而看不出來。

    比對用**幾何**簽章，不是面積多重集。300×200 的對稱基地沿 0° 與沿 90° 切，
    面積多重集完全相同但街道走向差 90 度——那是兩個真的不一樣的方案，
    用面積比會誤判成重複。（候選集的「差異度」警示是 ticket 09 的職責，
    這裡只確認生成器沒有送出**完全一樣**的東西。）
    """
    _site, layouts = swept("矩形")
    sigs = {tuple(sorted((p.use, p.geom.wkt) for p in l.parcels)) for l in layouts}
    assert len(sigs) == len(layouts), (
        f"{len(layouts)} 個候選只有 {len(sigs)} 種幾何，有完全重複的方案被當成不同候選送出"
    )


def test_每個方案都記錄產生它的參數():
    _site, layouts = swept("矩形")
    for l in layouts:
        for k in ("切分方向", "街廓目標深度_m", "道路層級", "公設配置策略", "生成器版本"):
            assert k in l.params, f"params 缺 {k}，方案無法重現與追溯"


def test_軸向重複不得產出兩份相同候選():
    """正方形基地的「長軸」與「正南北」同為 0°。"""
    site = mk(SQUARE)
    _, rep = generate_with_report(site, _ctx(site))
    assert any("軸向重複" in k for k in rep.rejections), "重複軸向必須被去重並記入淘汰統計"


# ══════════════════════════════════════════════════ 面積閉合（ticket 01 的不變式）


@pytest.mark.parametrize("name", list(SHAPES))
def test_所有候選都通過分區面積總和不變式(name):
    """`metrics_from_layout` 的 AreaClosureError 是用來抓切分重疊／空隙的。

    它擋住生成器時代表切分有問題——**不是**放寬 AREA_CLOSURE_TOLERANCE 的理由。
    """
    site, layouts = swept(name)
    ctx = _ctx(site)
    for l in layouts:
        metrics_from_layout(l, site.area_m2, ctx)  # 有問題會 raise


def test_面積閉合誤差遠小於容差():
    site, layouts = swept("五邊形")
    for l in layouts:
        total = sum(p.area_m2 for p in l.parcels)
        assert abs(total - site.area_m2) / site.area_m2 < 1e-9, (
            "切分是交集／差集的互補，理論上應精確閉合；"
            "誤差接近容差代表有重疊或空隙"
        )


def test_用地類別全在白名單內():
    """`assert p.use` 是恆真的（`Parcel.__post_init__` 已把關，非白名單值根本
    建不出來），等於空斷言。改成實質比對白名單。"""
    _site, layouts = swept("矩形")
    for l in layouts:
        for p in l.parcels:
            assert p.use in VALID_USES, f"{p.use} 不在白名單"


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

    切掉它等於憑空沒收四分之一的土地。此時保留原狀並留下註記，
    讓使用者自己決定——不是靜靜地切掉，也不是靜靜地當作沒事。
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


def test_細條不得出現在最終配置():
    """所有輸出用地都必須有實體寬度——這是法律判定前的過濾。"""
    rules = load_siting_rules()
    w = rules.hygiene.最小街廓寬度_m
    for name in ("L形", "U形凹多邊形", "五邊形"):
        _site, layouts = swept(name)
        for l in layouts:
            for p in l.parcels:
                if p.use == "道路用地":
                    continue  # 道路本來就是帶狀，且碎片依規則併入道路
                assert has_min_width(p.geom, w), (
                    f"{name} 的 {l.layout_id} 出現寬度不足 {w} m 的 {p.use}"
                )


def test_畸零地量體被記錄供回查():
    _site, layouts = swept("U形凹多邊形")
    for l in layouts:
        assert "畸零地_面積_m2" in l.params
        assert "畸零地歸屬用地" in l.params
        assert l.params["畸零地門檻"]["provenance"], "門檻必須標 provenance（工程判斷非法定）"


# ══════════════════════════════════════════════════ 退化型態（spec 驗收三）


@pytest.mark.parametrize("name", list(SHAPES))
def test_不得出現未臨路街廓(name):
    _site, layouts = swept(name)
    for l in layouts:
        road = next(p.geom for p in l.parcels if p.use == "道路用地")
        for p in l.parcels:
            if p.use == "道路用地":
                continue
            assert frontage_length(p.geom, road) >= MIN_FRONTAGE_M - 1e-6, (
                f"{l.layout_id} 的 {p.use} 未臨路"
            )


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

    先前這條測試用手寫的自我接觸多邊形當測資，`make_valid` 後變成
    `GeometryCollection`，而 `road.buffer(-trace)` **不論 trace 多少（含 0）
    都會丟掉 1-D 零件**——真正殺死那條細絲的是 `buffer()` 的面化，不是侵蝕。
    也就是說當時那條測試根本沒有測到 `_TRACE_M`，它是死碼。
    改用**實體細條多邊形**才量得到侵蝕本身。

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

    這是「無聲錯誤」的教科書案例：臨路檢核會過，但那條路不存在——
    一塊離實體道路 30 公尺的地塊，靠一條 5 公分寬的帶子拿到 20 公尺臨路長度。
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


def test_探針可預先算好重複使用():
    """量很多塊街廓時 probe 只算一次；兩種呼叫法必須給相同答案。"""
    road = box(0, 0, 100, 10)
    blk = box(0, 10, 40, 40)
    assert frontage_length(blk, road) == pytest.approx(
        frontage_length(blk, probe=road_probe(road))
    )


def test_不得供應全部壓在法定下限的貧弱路網():
    """spec 驗收三列為退化型態。生成器不該主動提供這種檔位。"""
    for _name, widths in SWEEP_ROAD_TIERS:
        assert len(set(widths)) > 1, "所有層級同寬即為單一層級的貧弱路網"
        assert max(widths) > 8.0, "全部壓在 8 公尺法定下限"


def test_公設不得被切成細長條():
    """「把公設排成細長帶以拉高覆蓋分數」是 spec 明列要防的鑽漏洞方式。"""
    rules = load_siting_rules()
    w = rules.hygiene.最小街廓寬度_m
    _site, layouts = swept("矩形")
    for l in layouts:
        for p in l.parcels:
            if p.use in ("道路用地", "住宅區"):
                continue
            assert has_min_width(p.geom, w), f"{p.use} 被切成細長條"


def test_每個方案都有可建築用地():
    _site, layouts = swept("矩形")
    for l in layouts:
        assert any(p.use == "住宅區" for p in l.parcels), "公設吃掉全部街廓的方案不得產出"


def test_公設不得超出規劃比例(): 
    """★ 上界斷言。初版只斷言下界（`>= 目標 - 1e-6`），於是三個「無聲錯誤修法」
    被改回去時 104 條測試**全綠**：

    | 改回什麼 | 公設比例衝到 |
    |---|---|
    | 累計目標 → 各項獨立算 | **80.2%**（住宅區只剩 19.8%） |
    | 拿掉份額重分配 | **51.6%** |

    依 spec「公設面積超過法定下限不加分」，超額純粹白白吃掉可建築土地，
    卻能通過每一道 Gate、進入評分、排名可能還不差——**沒有上界就沒有防線**。

    門檻怎麼訂：對照的是**規劃**比例（本方案打算配多少），不是法定下限——
    三十六點吃緊時規劃量本來就會高於三十四點的缺口，拿法定下限當基準會誤判。
    實測 231 個候選跨 7 種基地，「實際 − 規劃」最大 +0.029（僅 L 形，
    來自整塊指派與碎片併入道路）。取 0.05 留約 1.7 倍餘裕，
    而上述兩個突變分別是 +43 與 +15 個百分點，遠在門檻之外。
    """
    for name in ("方形", "矩形", "L形", "U形凹多邊形", "五邊形"):
        _site, layouts = swept(name)
        for l in layouts:
            實際 = l.params["公設實際比例_範圍內"]
            規劃 = l.params["公設規劃比例"]
            assert 實際 <= 規劃 + 0.05, (
                f"{name}/{l.layout_id} 公設 {實際:.4f} 遠超規劃 {規劃:.4f}——"
                "累計目標或份額重分配被移除了"
            )


def test_公設不得低於範圍內目標():
    """下界仍要守：低於目標是三十四點不通過。"""
    for name in ("方形", "矩形", "五邊形"):
        _site, layouts = swept(name)
        for l in layouts:
            assert l.params["公設實際比例_範圍內"] >= l.params["公設目標比例_範圍內"] - 1e-6


def test_份額過小必須重分配而非硬配():
    """★ 釘住「份額重分配」這個修法本身，不透過端到端間接推論。

    1 公頃方形基地、策略 C 的兒童遊樂場份額只有 163.5 ㎡，而最小街廓面積是
    200 ㎡——硬配就是自己產出畸零地。
    """
    rules = load_siting_rules()
    st = rules.strategy("C_中央公園")
    need = 1090.0  # 實測 1 公頃方形基地的缺口量級
    targets = _placement_targets(st, need, 200.0)
    assert targets, "不得整批歸零"
    assert all(v >= 200.0 for v in targets.values()), (
        f"仍有低於最小街廓面積的份額：{sorted(targets.values())}——重分配被移除了"
    )
    assert sum(targets.values()) == pytest.approx(need, rel=1e-9), (
        "重分配不得改變總量，只能改變分配"
    )


def test_份額全部過小時併給比例最大者():
    """need 本身就很小：全部併給一項並提高到最小街廓面積，寧可超額也不短少
    （短少會直接害三十四點不通過）。"""
    rules = load_siting_rules()
    targets = _placement_targets(rules.strategy("A_公園鄰社區"), 50.0, 200.0)
    assert len(targets) == 1
    assert list(targets.values())[0] == pytest.approx(200.0)


def test_策略未配置項必須被記錄():
    """重分配會讓某些用地消失。使用者要看得到「你要的兒童遊樂場沒有配」。"""
    _site, layouts = swept("方形")
    有記錄 = [l for l in layouts if l.params.get("策略未配置項")]
    assert 有記錄, "1 公頃基地上策略 C 的兒童遊樂場必然被重分配掉，應留下記錄"


# ══════════════════════════════════════════════════ 不得靜默降級


def test_生不出候選時明確報錯並附淘汰統計():
    """狹長基地：短邊 < 2×最小街廓深度檔位＋最小路寬（＝68 m）時全數淘汰。"""
    site = mk(NARROW)
    with pytest.raises(GenerationError) as e:
        generate(site, _ctx(site))
    msg = str(e.value)
    assert "淘汰統計" in msg, "落空時必須指出是哪個條件擋掉的"
    assert "路網無交叉" in msg


def test_狹長基地的淘汰理由不得誤指為凹形():
    """診斷指錯方向跟沒有診斷一樣糟——使用者會去改基地界線而不是調深度檔位。

    ★ 初版是 try/except 沒有 else，狹長基地哪天生得出候選就會**零斷言通過**；
      而且對訊息做 `.replace("路網無交叉","")` 之後再搜尋「凹形」是無作用的裝飾
      （被拿掉的字串裡本來就沒有「凹形」）。這裡改成必然執行斷言。
    """
    site = mk(NARROW)
    with pytest.raises(GenerationError) as e:
        generate(site, _ctx(site))
    理由 = str(e.value).split("★ 全部候選被否決時")[0]
    assert "路網無交叉" in 理由
    assert "凹形" not in 理由, f"狹長基地不得被診斷為凹形：{理由}"


def test_淘汰統計會逐條計數():
    site = mk(SQUARE)
    _, rep = generate_with_report(site, _ctx(site))
    assert rep.rejections
    assert sum(rep.rejections.values()) + rep.emitted == rep.combinations, (
        "每個參數組合都必須有下落：不是產出就是被記名淘汰"
    )


# ══════════════════════════════════════════════════ 設計判斷 YAML


def test_策略檔載入且每條都標provenance():
    rules = load_siting_rules()
    assert rules.strategies
    for s in rules.strategies:
        assert s.provenance == "設計判斷", "公設配置是設計判斷，不得標成法條"
        assert s.依據, f"{s.id} 缺依據"
        for pl in s.placements:
            assert pl.依據, f"{s.id}/{pl.use} 缺依據"
    assert rules.hygiene.provenance
    assert rules.方位預設_provenance


def _write_strategy(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "策略.yaml"
    p.write_text(body, encoding="utf-8")
    return p


_HEAD = """\
版本: t
畸零地處理:
  最小街廓寬度_m: 12.0
  最小街廓面積_m2: 200.0
  銳角門檻_度: 45.0
  碎片歸屬用地: 道路用地
  provenance: 設計判斷
方位預設:
  provenance: 設計判斷
  對應: {鄰既有社區側: 北, 鄰農業區側: 西, 鄰既有排水路側: 南, 鄰主要道路側: 東, 基地重心: 中}
配置策略:
"""


def test_策略缺provenance必須硬錯(tmp_path):
    p = _write_strategy(
        tmp_path,
        _HEAD
        + "  - id: X\n    公設目標比例: {住宅區: 0.4}\n"
        "    配置:\n      - {用地: 公園, 方位偏好: 基地重心, 補足比例: 1.0, 依據: x}\n",
    )
    with pytest.raises(StrategyError, match="provenance"):
        load_siting_rules(p)


def test_策略用地不在白名單必須硬錯(tmp_path):
    """打錯字會讓該用地從比例分子中靜默消失——ticket 01 立的柵欄。"""
    p = _write_strategy(
        tmp_path,
        _HEAD
        + "  - id: X\n    provenance: 設計判斷\n    公設目標比例: {住宅區: 0.4}\n"
        "    配置:\n      - {用地: 兒童遊樂場用地, 方位偏好: 基地重心, 補足比例: 1.0, 依據: x}\n",
    )
    with pytest.raises(UnknownUseError):
        load_siting_rules(p)


def test_補足比例總和不為一必須硬錯而非自動正規化(tmp_path):
    p = _write_strategy(
        tmp_path,
        _HEAD
        + "  - id: X\n    provenance: 設計判斷\n    公設目標比例: {住宅區: 0.4}\n"
        "    配置:\n"
        "      - {用地: 公園, 方位偏好: 基地重心, 補足比例: 0.5, 依據: x}\n"
        "      - {用地: 綠地, 方位偏好: 鄰農業區側, 補足比例: 0.2, 依據: x}\n",
    )
    with pytest.raises(StrategyError, match="1.0"):
        load_siting_rules(p)


def test_未定義目標分區的門檻必須硬錯():
    """三十四點門檻依分區而異，不得以其他分區的值代用。"""
    rules = load_siting_rules()
    with pytest.raises(StrategyError, match="公設目標比例"):
        rules.strategies[0].target_ratio("商業區")


def test_策略可被外部檔覆寫(tmp_path):
    """『必須可改』：規劃人員換一份 YAML 就能改變配置立場，不必動程式。"""
    p = _write_strategy(
        tmp_path,
        _HEAD
        + "  - id: 只配綠地\n    provenance: 設計判斷\n    公設目標比例: {住宅區: 0.4}\n"
        "    餘裕: 0.005\n"
        "    配置:\n      - {用地: 綠地, 方位偏好: 鄰農業區側, 補足比例: 1.0, 依據: x}\n",
    )
    site = mk(RECT)
    layouts = generate(site, _ctx(site), {"siting_rules_path": p})
    uses = {pp.use for l in layouts for pp in l.parcels}
    assert "綠地" in uses and "公園" not in uses


# ══════════════════════════════════════════════════ 規則非計算的誠實


def test_滯洪預設為地面式且不計入三十六點分子():
    """★ 地上／地下之分會直接翻轉三十六點的判定。

    依《都市計畫公共設施用地多目標使用辦法》§3③，只有**地下式**滯洪才讓公園
    全額計入三十六點分子。三個策略的 YAML 依據描述的都是「配於基地低點以利
    重力排放」「排水路多沿地形低處闢設」——那是**地面式**。
    無 DEM 時根本不知道是地上或地下，預設不計入是**假性不通過**方向、
    預設計入是**假性通過**方向，取保守側。
    """
    _site, layouts = swept("矩形")
    有滯洪 = [l for l in layouts if any(p.use == "滯洪池" for p in l.parcels)]
    assert 有滯洪, "預設策略應配置地面式「滯洪池」"
    assert not any(p.use == "公園兼滯洪池" for l in layouts for p in l.parcels), (
        "無 DEM 時不得預設為地下式——那會讓滯洪面積全額計入三十六點分子"
    )
    assert "滯洪池" not in PARK_GREEN_USES, "地面式滯洪池不得計入三十六點分子"
    assert "滯洪池" in PUBLIC_FACILITY_USES, "但它仍是三十四點的公共設施用地"


def test_滯洪聲明須同時涵蓋區位與面積():
    """★ 只聲明區位是不夠的。

    滯洪面積實際上是「公設目標減道路後的餘額」純殘差，與 100 年重現期逕流量
    毫無關係（實測某候選只有 254 ㎡＝基地的 0.3%）。聲明若只提區位，
    審查者會誤以為二十二之一已經檢核過。
    """
    _site, layouts = swept("矩形")
    有滯洪 = [l for l in layouts if any(p.use == "滯洪池" for p in l.parcels)]
    assert 有滯洪
    for l in 有滯洪:
        宣告 = l.params["滯洪區位聲明"]
        assert "規則" in 宣告 and "非高程" in 宣告, "區位須聲明為規則推定"
        assert "面積" in 宣告 and "殘額" in 宣告, "面積同樣不是計算結果，必須一併聲明"
        assert "二十二之一" in 宣告, "須點名尚未檢核的條次，否則會被誤認已檢核"


def test_無錨點時區位標記為規則推定():
    _site, layouts = swept("矩形")
    for l in layouts:
        assert l.params["區位含規則推定"] is True, (
            "ticket 04 之前錨點恆為空，區位必然是規則推定，不得標成計算結果"
        )
        assert any("規則推定" in s for s in l.params["公設區位依據"])


def test_有錨點時方向改為實算():
    """ticket 04 補上錨點後，同一份策略即自動改走實算，不需改程式。"""
    site = mk(RECT)
    rules = load_siting_rules()
    ctx = Context(anchors=(Anchor(kind="既有社區", geom=Polygon(box(-60, 80, -20, 120)), name="A"),))
    d = resolve_direction("鄰既有社區側", site.geom, ctx, rules)
    assert d.computed is True
    assert d.vector[0] < 0, "錨點在西側，方向應指向西"


# ══════════════════════════════════════════════════ ticket 07 介面


def test_錨點硬約束介面存在且不得被靜默忽略():
    """傳入 forced_axes 必須硬錯。靜默忽略硬約束不會有任何錯誤訊息，
    而審議明列須串聯既有社區與藍綠帶——那正是最高危害的錯誤型態。"""
    from shapely.geometry import LineString

    with pytest.raises(NotImplementedError, match="ticket 07"):
        plan_cuts(
            Polygon(RECT),
            axis_deg=0.0,
            block_depth_m=30.0,
            road_widths=(20.0, 12.0, 8.0),
            forced_axes=[LineString([(0, 100), (300, 100)])],
        )


def test_有錨點時方案明白標示未套用為硬約束():
    site = mk(RECT)
    ctx = Context(
        anchors=(Anchor(kind="既有計畫道路", geom=Polygon(box(-20, 90, 0, 110)), name="計畫道路"),),
        notes=("測試",),
    )
    layouts, rep = generate_with_report(site, ctx)
    assert any("ticket 07" in n for n in rep.notes)
    for l in layouts:
        assert "錨點狀態" in l.params
        assert "未" in l.params["錨點狀態"]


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


# ══════════════════════════════════════════════════ 切分骨架


def test_三個切分方向檔位():
    opts = axis_options(Polygon(RECT))
    assert set(opts) == set(SWEEP_AXIS_NAMES)
    assert abs(opts["長軸"] - opts["短軸"]) == pytest.approx(90.0)


def test_斜置基地的長軸被正確辨識():
    rotated = Polygon([(0, 0), (259.8, 150), (209.8, 236.6), (-50, 86.6)])
    assert axis_options(rotated)["長軸"] == pytest.approx(30.0, abs=0.5)


def test_道路網連通性被檢查():
    sk = plan_cuts(Polygon(RECT), axis_deg=0.0, block_depth_m=30.0, road_widths=(20.0, 12.0, 8.0))
    assert sk.road_network_parts == 1, "方整基地的路網應為單一連通塊"
    assert sk.orientations == 2, "方整基地應同時切出縱橫兩向道路"


def test_狹長基地的切分只有單一方向():
    sk = plan_cuts(Polygon(NARROW), axis_deg=0.0, block_depth_m=30.0, road_widths=(20.0, 12.0, 8.0))
    assert sk.orientations == 1
    assert sk.road_network_parts > 1, "平行道路互不相接"
