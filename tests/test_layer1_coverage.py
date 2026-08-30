# -*- coding: utf-8 -*-
"""Layer 1 全覆蓋 — 規範逐點的**邊界值**測試（spec 驗收二）。

紀律（承 ticket 01）：
- 每一個門檻都測**邊界兩側**，不是只測「明顯通過」與「明顯不通過」。
  39.99% 必須 fail、40.00% 必須 pass；坡度 15.00% 與 14.99% 必須切到不同分支。
- 完全不碰檔案（判準 YAML 除外）、不碰網路、不碰 DEM、不碰幾何。
  這是 `evaluate()` 維持純函數換來的：這一整批測試跑在毫秒級。
- 未量測（None）一律回「無法判定」，**不得**回不通過。

★ 邊界的下一格用「門檻 ± 一個實務上有意義的量」，不是 ±1e-15。後者測的是浮點
  正規化（另有 test_review_regressions 守），這裡測的是法定門檻本身。
"""
from __future__ import annotations

import pytest

from landuse_plan.evaluate import evaluate
from landuse_plan.rules import load_ruleset
from landuse_plan.seams import LayoutMetrics

TOTAL = 100_000.0  # 10 公頃，超過十二點兩支門檻，讓其他條文的邊界不被面積門檻干擾


@pytest.fixture(scope="module")
def rs():
    return load_ruleset()


def _m(**overrides) -> LayoutMetrics:
    """一組**全條文皆合規**的基準值，再以 overrides 只推動被測的那一項。

    背景值一律離門檻夠遠，不會遮蔽被測條文的邊界行為。
    """
    base = dict(
        total_area_m2=TOTAL,
        plan_category="縣轄市計畫",  # 十二：3 公頃那一支
        public_facility_area_m2=TOTAL * 0.35,
        utility_facility_area_m2=0.0,
        substitute_land_area_m2=TOTAL * 0.05,  # 三十四後段剛好 5%
        park_green_plaza_playground_m2=TOTAL * 0.15,
        commercial_area_m2=0.0,
        connection_width_m=40.0,
        connection_severed_by_road=False,
        access_road_width_m=12.0,
        setback_m=15.0,
        setback_required_boundary_count=3,
        sidewalk_width_m=2.0,
        slope_pct=5.0,
        buildable_area_m2=TOTAL * 0.55,
        offset_public_land_m2=0.0,
        building_coverage_pct=45.0,
        floor_area_ratio_pct=180.0,
        target_zone="住宅區",
    )
    base.update(overrides)
    return LayoutMetrics(**base)


def _get(ev, rule_id):
    return next(i for i in ev.gate.items if i.id == rule_id)


def _check(rs, rule_id, **overrides):
    return _get(evaluate(_m(**overrides), rs), rule_id)


# ════════════════════════════════════════════ 基準：全條文合規


def test_全條文皆合規之配置_gate通過(rs):
    """gate 層級的正向斷言：所有可計算條文皆通過時，結論必須是「通過」。

    ★ 這條同時守著一件事：**沒有任何一條規則掉進「類型尚未實作」**。
      只要有一條沒有 handler，它會回 None，status 就變成「未完成判定」。
    """
    ev = evaluate(_m(), rs)
    未過 = [(i.條號, i.名稱, i.note) for i in ev.gate.items if i.passed is not True and i.適用]
    assert not 未過, f"基準 fixture 應全數通過，未過項目：{未過}"
    assert ev.gate.status == "通過"


def test_每條規則都有對應的評估器(rs):
    """類型打錯字（如 witdh）會靜默落到「尚未實作」並永遠回無法判定。"""
    ev = evaluate(_m(), rs)
    for i in ev.gate.items:
        assert "尚未實作" not in i.note, f"{i.條號} {i.名稱}：{i.note}"


def test_每條規則都標得出條號與provenance與查證(rs):
    """spec User Story 13／34：審議答詢時說得出依據，接手時分得出法條與反推。"""
    for r in rs.rules:
        assert r.條號, f"{r.id} 缺條號"
        assert r.provenance and r.provenance != "未標註", f"{r.id} 缺 provenance"
        assert r.查證, f"{r.id} 缺查證"
    for m in rs.manual_items:
        assert m.條號 and m.provenance and m.查證 and m.理由, f"{m.id} 欄位不全"


# ════════════════════════════════════════════ 十二：面積門檻與四款例外


@pytest.mark.parametrize(
    "種類, 門檻",
    [
        ("直轄市計畫", 30_000.0),
        ("省轄市計畫", 30_000.0),
        ("縣轄市計畫", 30_000.0),
        ("鄉街計畫", 50_000.0),
        ("鎮計畫", 50_000.0),
        ("特定區計畫", 50_000.0),
    ],
)
def test_十二_最小面積邊界(rs, 種類, 門檻):
    """3 公頃／5 公頃兩支，各測邊界兩側。差 0.01 ㎡ 也必須不通過。"""
    剛好 = _check(rs, "minimum_site_area", plan_category=種類, total_area_m2=門檻)
    差一點 = _check(rs, "minimum_site_area", plan_category=種類, total_area_m2=門檻 - 0.01)
    assert 剛好.passed is True
    assert 剛好.threshold == 門檻
    assert 差一點.passed is False


def test_十二_五公頃計畫在三到五公頃之間必須不通過(rs):
    """★ 最危險的誤判：預設走 3 公頃那支，會讓特定區計畫的 4 公頃案被判通過。"""
    assert _check(
        rs, "minimum_site_area", plan_category="特定區計畫", total_area_m2=40_000.0
    ).passed is False
    assert _check(
        rs, "minimum_site_area", plan_category="縣轄市計畫", total_area_m2=40_000.0
    ).passed is True


def test_十二_都市計畫種類未判定時回無法判定(rs):
    it = _check(rs, "minimum_site_area", plan_category=None, total_area_m2=10_000.0)
    assert it.passed is None, "不得預設走 3 公頃那支"
    assert "都市計畫種類未判定" in it.note


def test_十二_未登錄的都市計畫種類不得沿用其他門檻(rs):
    it = _check(rs, "minimum_site_area", plan_category="都會區域計畫", total_area_m2=10_000.0)
    assert it.passed is None
    assert "不在本條登錄" in it.note


def test_十二_主張例外時不得逕判不通過也不得逕判通過(rs):
    """例外之認定屬都委會裁量。產線只能說「無法判定」並載明主張。"""
    it = _check(
        rs,
        "minimum_site_area",
        total_area_m2=20_000.0,
        area_exemption="十二Ⅱ④ 四周為已發展地區所包圍",
    )
    assert it.passed is None
    assert "都委會裁量" in it.note and "十二Ⅱ④" in it.note


def test_十二_未主張例外時面積不足即不通過(rs):
    it = _check(rs, "minimum_site_area", total_area_m2=20_000.0, area_exemption=None)
    assert it.passed is False


# ════════════════════════════════════════════ 十三：連接部分最小寬度


def test_十三_連接寬度邊界(rs):
    assert _check(rs, "connection_width", connection_width_m=30.0).passed is True
    assert _check(rs, "connection_width", connection_width_m=29.99).passed is False


def test_十三_道路分隔視同完整連接(rs):
    """後段是法定擬制，不是裁量：確認屬該情形時，連接寬度 0 也通過。"""
    it = _check(rs, "connection_width", connection_width_m=0.0, connection_severed_by_road=True)
    assert it.passed is True
    assert "法定例外" in it.note


def test_十三_擬制尚未判定且寬度不足時回無法判定(rs):
    """被 12 公尺計畫道路切成兩塊的合法基地，量到的連接寬度就是 0。"""
    it = _check(rs, "connection_width", connection_width_m=0.0, connection_severed_by_road=None)
    assert it.passed is None
    assert "尚未判定" in it.note


def test_十三_擬制不成立且寬度不足即不通過(rs):
    assert (
        _check(rs, "connection_width", connection_width_m=20.0, connection_severed_by_road=False).passed
        is False
    )


def test_十三_未量測時回無法判定(rs):
    assert _check(rs, "connection_width", connection_width_m=None).passed is None


# ════════════════════════════════════════════ 十四：聯外道路寬度


def test_十四_聯外道路寬度邊界(rs):
    assert _check(rs, "access_road_width", access_road_width_m=8.0).passed is True
    assert _check(rs, "access_road_width", access_road_width_m=7.99).passed is False


def test_十四_未量測時回無法判定而非不通過(rs):
    it = _check(rs, "access_road_width", access_road_width_m=None)
    assert it.passed is None
    assert "未量測" in it.note


# ════════════════════════════════════════════ 二十六：隔離綠地或退縮建築


def test_二十六_退縮距離邊界(rs):
    assert _check(rs, "buffer_setback_width", setback_m=10.0).passed is True
    assert _check(rs, "buffer_setback_width", setback_m=9.99).passed is False


def test_二十六_但書豁免成立時通過(rs):
    """毗鄰全為公共水域或永久性綠地空地者，得免設隔離綠地。"""
    it = _check(rs, "buffer_setback_width", setback_m=0.0, setback_required_boundary_count=0)
    assert it.passed is True


def test_二十六_豁免未判定且距離不足時回無法判定(rs):
    it = _check(rs, "buffer_setback_width", setback_m=0.0, setback_required_boundary_count=None)
    assert it.passed is None


# ════════════════════════════════════════════ 三十：社區性商業使用上限


def test_三十_商業使用上限邊界(rs):
    """★ 這是**上限**（lte），方向與三十四／三十六相反。"""
    assert _check(rs, "community_commercial_ratio", commercial_area_m2=TOTAL * 0.10).passed is True
    assert _check(rs, "community_commercial_ratio", commercial_area_m2=TOTAL * 0.10 + 1.0).passed is False


def test_三十_不適用於工業區(rs):
    """條文只規範「變更為住宅社區」。不適用 ≠ 無法判定。"""
    it = _check(rs, "community_commercial_ratio", target_zone="工業區")
    assert it.適用 is False
    assert "不適用" in it.note


def test_三十_不適用之條文不得讓工業區案永遠停在未完成判定(rs):
    ev = evaluate(
        _m(
            target_zone="工業區",
            public_facility_area_m2=TOTAL * 0.25,
            substitute_land_area_m2=TOTAL * 0.05,
        ),
        rs,
    )
    assert _get(ev, "community_commercial_ratio").適用 is False
    assert ev.gate.status == "通過", [
        (i.條號, i.名稱, i.note) for i in ev.gate.items if i.適用 and i.passed is not True
    ]


# ════════════════════════════════════════════ 三十四：公設合計與代用地


def test_三十四_合計比例邊界_住宅區(rs):
    """分子是公設＋公用設備用地＋代用地三項之和，邊界要對「和」測。"""
    assert _check(
        rs, "public_facility_total_ratio", public_facility_area_m2=TOTAL * 0.35
    ).passed is True  # 35% + 代用地 5% = 40%
    assert _check(
        rs, "public_facility_total_ratio", public_facility_area_m2=TOTAL * 0.35 - 1.0
    ).passed is False


def test_三十四_合計比例邊界_工業區(rs):
    assert _check(
        rs,
        "public_facility_total_ratio",
        target_zone="工業區",
        public_facility_area_m2=TOTAL * 0.25,
    ).passed is True  # 25% + 代用地 5% = 30%
    assert _check(
        rs,
        "public_facility_total_ratio",
        target_zone="工業區",
        public_facility_area_m2=TOTAL * 0.25 - 1.0,
    ).passed is False


def test_三十四_公用設備用地計入分子(rs):
    """法定第三成分。漏列會把 34%＋6% 的合規方案算成 34%。"""
    assert _check(
        rs,
        "public_facility_total_ratio",
        public_facility_area_m2=TOTAL * 0.30,
        utility_facility_area_m2=TOTAL * 0.05,
    ).passed is True


def test_三十四_代用地比例邊界(rs):
    assert _check(rs, "substitute_land_ratio", substitute_land_area_m2=TOTAL * 0.05).passed is True
    assert _check(
        rs, "substitute_land_ratio", substitute_land_area_m2=TOTAL * 0.05 - 1.0
    ).passed is False


def test_三十四_代用地五趴對工業區同樣適用(rs):
    """「變更為工業區者三十」只修正合計比例，未修正代用地之 5%。"""
    it = _check(
        rs,
        "substitute_land_ratio",
        target_zone="工業區",
        substitute_land_area_m2=TOTAL * 0.04,
    )
    assert it.適用 is True
    assert it.passed is False


def test_三十四_合計達標但代用地不足仍不通過(rs):
    """★ 這是兩條規則存在的理由：合計 40% 可以全靠範圍內公設湊滿。"""
    ev = evaluate(
        _m(public_facility_area_m2=TOTAL * 0.40, substitute_land_area_m2=0.0),
        rs,
    )
    assert _get(ev, "public_facility_total_ratio").passed is True
    assert _get(ev, "substitute_land_ratio").passed is False
    assert ev.gate.status == "不通過"


# ════════════════════════════════════════════ 三十六：公園綠地廣場兒童遊樂場


def test_三十六_比例邊界(rs):
    assert _check(rs, "park_green_ratio", park_green_plaza_playground_m2=TOTAL * 0.10).passed is True
    assert _check(
        rs, "park_green_ratio", park_green_plaza_playground_m2=TOTAL * 0.10 - 1.0
    ).passed is False


def test_三十六_分子不得與三十四混用(rs):
    """★ 把 40% 的分子拿來當 10% 的分子，三十六點就永遠通過。

    這裡直接驗兩條規則的分子欄位不同——它是本條最容易抄錯的地方。
    """
    合計 = rs.by_id("public_facility_total_ratio").spec["分子"]
    綠地 = rs.by_id("park_green_ratio").spec["分子"]
    assert set(綠地).isdisjoint(set(合計))
    assert "park_green_plaza_playground_m2" in 綠地


def test_三十六_道路用地不得計入(rs):
    """公設 39%（含大量道路）但公園綠地只有 9%：三十四過、三十六不過。"""
    ev = evaluate(
        _m(public_facility_area_m2=TOTAL * 0.35, park_green_plaza_playground_m2=TOTAL * 0.09),
        rs,
    )
    assert _get(ev, "public_facility_total_ratio").passed is True
    assert _get(ev, "park_green_ratio").passed is False


# ════════════════════════════════════════════ 三十七：人行步道


def test_三十七_步道寬度邊界(rs):
    assert _check(rs, "sidewalk_width", sidewalk_width_m=1.5).passed is True
    assert _check(rs, "sidewalk_width", sidewalk_width_m=1.49).passed is False


def test_三十七_主要道路漏設步道即為零而不通過(rs):
    """量值語意是「所有主要道路的最小值」，漏設一條即 0.0。"""
    assert _check(rs, "sidewalk_width", sidewalk_width_m=0.0).passed is False


def test_三十七_未量測時回無法判定(rs):
    assert _check(rs, "sidewalk_width", sidewalk_width_m=None).passed is None


# ════════════════════════════════════════════ 三十九：建蔽率／平均容積率（坡度分支）


def test_三十九_坡度十五趴為分界_切到嚴格分支(rs):
    """★ 條文是「平均坡度百分之十五**以上**」——15.00% 屬嚴格那一支。"""
    陡 = _check(rs, "building_coverage", slope_pct=15.0, building_coverage_pct=40.0)
    緩 = _check(rs, "building_coverage", slope_pct=14.99, building_coverage_pct=40.0)
    assert 陡.threshold == 40.0
    assert 緩.threshold == 50.0


def test_三十九_建蔽率邊界_陡坡分支(rs):
    assert _check(rs, "building_coverage", slope_pct=15.0, building_coverage_pct=40.0).passed is True
    assert _check(rs, "building_coverage", slope_pct=15.0, building_coverage_pct=40.01).passed is False


def test_三十九_建蔽率邊界_平地分支(rs):
    assert _check(rs, "building_coverage", slope_pct=14.99, building_coverage_pct=50.0).passed is True
    assert _check(rs, "building_coverage", slope_pct=14.99, building_coverage_pct=50.01).passed is False


def test_三十九_容積率邊界_陡坡分支(rs):
    assert _check(rs, "floor_area_ratio", slope_pct=15.0, floor_area_ratio_pct=100.0).passed is True
    assert _check(rs, "floor_area_ratio", slope_pct=15.0, floor_area_ratio_pct=100.01).passed is False


def test_三十九_容積率邊界_平地分支(rs):
    assert _check(rs, "floor_area_ratio", slope_pct=14.99, floor_area_ratio_pct=200.0).passed is True
    assert _check(rs, "floor_area_ratio", slope_pct=14.99, floor_area_ratio_pct=200.01).passed is False


def test_三十九_坡度分支切換會翻轉判定(rs):
    """建蔽 45%／容積 180%：平地合規，坡度 15% 以上即不合規。同一個配置，兩種結論。"""
    平 = evaluate(_m(slope_pct=14.99), rs)
    陡 = evaluate(_m(slope_pct=15.0), rs)
    assert _get(平, "building_coverage").passed is True
    assert _get(平, "floor_area_ratio").passed is True
    assert _get(陡, "building_coverage").passed is False
    assert _get(陡, "floor_area_ratio").passed is False


@pytest.mark.parametrize("rule_id", ["building_coverage", "floor_area_ratio"])
def test_三十九_坡度未取得時回無法判定(rs, rule_id):
    """★ CLAUDE.md 陷阱 6：不得預設走平地分支。"""
    it = _check(rs, rule_id, slope_pct=None)
    assert it.passed is None
    assert "不得預設走平地分支" in it.note


@pytest.mark.parametrize("rule_id", ["building_coverage", "floor_area_ratio"])
def test_三十九_強度未量測時回無法判定(rs, rule_id):
    assert _check(rs, rule_id, building_coverage_pct=None, floor_area_ratio_pct=None).passed is None


# ════════════════════════════════════════════ 待人工確認清單


def test_不可計算條文不得出現在gate逐項(rs):
    """★ 進了 items 就會被讀成「檢核過了」。"""
    ev = evaluate(_m(), rs)
    gate_ids = {i.id for i in ev.gate.items}
    manual_ids = {m.id for m in ev.gate.manual_items}
    assert manual_ids, "待人工確認清單不得為空"
    assert gate_ids.isdisjoint(manual_ids)


@pytest.mark.parametrize(
    "manual_id",
    [
        "access_road_capacity",      # 十四後段：足夠容量
        "parking_provision",         # 三十八：停車位
        "runoff_and_detention",      # 二十二之一：逕流量與滯洪
        "slope_grading_conditions",  # 二十一整地條件＋二十之原始地貌殘餘（禁建已改列 Gate）
        "park_multi_purpose_conditions",  # 多目標使用辦法附表條件（開挖/覆土）
        "far_bonus_opportunity",     # 三十九但書：容積提高機會點
        "self_organized_rezoning_offset",  # 四十二之一：抵充地扣除
        "urban_design",              # 二十七：都市設計
        "development_sequence",      # 七：開發時序
        "moa_consent",               # 農變要點：農業主管機關同意
        "runoff_control_02ha",       # 出流管制 0.2 公頃門檻
        "eia_screening",             # 環評特定區位無面積下限
    ],
)
def test_關鍵待人工確認項目未被遺漏(rs, manual_id):
    """這些是最容易被誤以為「產線已經檢核過」的項目，逐一釘住。"""
    assert rs.by_manual_id(manual_id) is not None, f"待人工確認清單缺 {manual_id}"


def test_聯外道路容量與寬度分列(rs):
    """★ 十四點寬度過關**不等於**十四點過關；容量另計，且不得標為已檢核。"""
    assert rs.by_id("access_road_width") is not None
    assert rs.by_manual_id("access_road_capacity") is not None


# ════════════════════════════════════════════ 純度


def test_純函數_同輸入同輸出且不改動輸入(rs):
    m = _m()
    a = evaluate(m, rs)
    b = evaluate(m, rs)
    assert a == b
    assert m == _m()
