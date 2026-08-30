# -*- coding: utf-8 -*-
"""ticket 02 code-review 發現的缺陷回歸測試。

沿用既有做法：**把錯法寫成斷言**。每一條都對應一個 review 實測出來的失敗情境，
改回舊行為就會變紅。

★ 本檔與 `test_layer1_coverage.py` 的分工：那一檔測「條文編碼對不對」（門檻、
  分母、比較方向、分支）；這一檔測「機制有沒有洞」（空清單、量級失效、
  被誤判為不可計算、備註到不了輸出）。review 判 Request Changes 的五項全在這裡。
"""
from __future__ import annotations

import math

import pytest
from shapely import affinity
from shapely.geometry import box

from landuse_plan.evaluate import _REL_TOL, evaluate
from landuse_plan.metrics import (
    BUILDABLE_USES,
    PARK_GREEN_USES,
    PUBLIC_FACILITY_USES,
    metrics_from_layout,
)
from landuse_plan.rules import DEFAULT_RULES_DIR, Rule, RuleSet, load_ruleset
from landuse_plan.seams import GateResult, Layout, LayoutMetrics, Parcel

TOTAL = 100_000.0


@pytest.fixture(scope="module")
def rs():
    return load_ruleset()


def _m(**overrides) -> LayoutMetrics:
    """全條文皆合規的基準值（與 test_layer1_coverage 同一組），再推動被測項。"""
    base = dict(
        total_area_m2=TOTAL,
        plan_category="縣轄市計畫",
        public_facility_area_m2=TOTAL * 0.35,
        utility_facility_area_m2=0.0,
        substitute_land_area_m2=TOTAL * 0.05,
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


# ══════════════════════════════════ S-1 陡坡建築禁止不是「不可計算」


def test_陡坡上劃設住宅區必須不通過(rs):
    """★ review 實測的失敗情境，原封不動寫成斷言。

    初版把二十點推去「待人工確認」，理由是「本產線只有一個平均坡度純量」——
    但**條文的觸發條件就是那個純量**，而它早就在 metrics 裡（三十九點正在用它
    分支）。後果：平均坡度 35%、建蔽 40%、容積 100%、其餘達標的住宅區配置
    拿到 11 條全綠的「通過」，一塊依法不得建築的地拿到綠燈。
    """
    ev = evaluate(_m(slope_pct=35.0, building_coverage_pct=40.0, floor_area_ratio_pct=100.0), rs)
    assert _get(ev, "steep_slope_no_building").passed is False
    assert ev.gate.status == "不通過", "依法不得建築的地不得拿到綠燈"


def test_坡度三十趴為觸發邊界(rs):
    """條文是「30% 以上」：30.00% 觸發，29.99% 不觸發。"""
    assert _check(rs, "steep_slope_no_building", slope_pct=30.0).passed is False
    assert _check(rs, "steep_slope_no_building", slope_pct=29.99).passed is True


def test_陡坡但未劃可建築用地則通過(rs):
    """30%~40% 區間允許開放性公共設施；沒有可建築用地就沒有違反。"""
    assert (
        _check(rs, "steep_slope_no_building", slope_pct=35.0, buildable_area_m2=0.0).passed
        is True
    )


def test_四十趴以上另有原始地貌要求故不得逕判通過(rs):
    """≥40% 另要求 80% 面積維持原始地貌，本產線量不到保留面積。"""
    it = _check(rs, "steep_slope_no_building", slope_pct=40.0, buildable_area_m2=0.0)
    assert it.passed is None
    assert "原始地貌" in it.note


def test_坡度未取得時回無法判定(rs):
    it = _check(rs, "steep_slope_no_building", slope_pct=None)
    assert it.passed is None
    assert "不得預設為平地" in it.note


def test_可建築用地未量測時回無法判定(rs):
    it = _check(rs, "steep_slope_no_building", slope_pct=35.0, buildable_area_m2=None)
    assert it.passed is None
    assert "未量測" in it.note


def test_可建築用地涵蓋三種分區():
    assert BUILDABLE_USES == {"住宅區", "商業區", "工業區"}


# ══════════════════════════════════ S-2 空判準集不得判成通過


def test_空的gate清單不得判成通過():
    """ticket 01 review 的 S-1 換一個入口：any() 對空序列回 False，兩個都不成立
    就掉到 return 通過。"""
    空 = GateResult(items=())
    assert 空.status == "未完成判定", "一條都沒檢核，不叫通過"
    assert 空.passed is False, "all() 對空序列回 True，會讓空表混進下游快速過濾"


def test_判準檔頂層鍵打錯時硬錯(tmp_path):
    """可達路徑：`doc.get("檢核項目") or []` 對打錯的鍵不報錯，只回空清單。"""
    bad = tmp_path / "打錯鍵名.yaml"
    bad.write_text("法源: 測試\n檢核清單:\n  - id: x\n    類型: ratio\n", encoding="utf-8")
    with pytest.raises(ValueError, match="檢核項目"):
        load_ruleset(bad)


# ══════════════════════════════════ S-3 滯洪設施：地下計入、地面不計入


def test_地面式滯洪池不計入三十六點分子():
    """多目標使用辦法§3③ 的免附表限制只及於**地下**滯洪設施。"""
    assert "滯洪池" not in PARK_GREEN_USES, "地面式滯洪池不得計入三十六點分子"
    assert "滯洪池" in PUBLIC_FACILITY_USES, "但它仍是公共設施用地，計入三十四點"
    assert "公園兼滯洪池" in PARK_GREEN_USES, "公園兼作地下滯洪設施仍為公園用地"


def test_兩趴真公園加八趴滯洪水面必須不通過(rs):
    """★ review 指出的失敗情境：ticket 06/07 依規則產出的組成會直接踩到。

    走真的 Layout → metrics → evaluate，不是餵字面量。
    """
    layout = Layout(
        layout_id="陷阱",
        parcels=(
            Parcel(use="公園", geom=box(0, 0, 10, 20), area_m2=200.0),
            Parcel(use="滯洪池", geom=box(10, 0, 50, 20), area_m2=800.0),
            Parcel(use="住宅區", geom=box(50, 0, 500, 20), area_m2=9_000.0),
        ),
    )
    m = metrics_from_layout(layout, site_area_m2=10_000.0)
    assert m.park_green_plaza_playground_m2 == pytest.approx(200.0)
    assert _get(evaluate(m, rs), "park_green_ratio").passed is False, (
        "可供公眾使用的公園綠地只有 2%，不得算成 10%"
    )


def test_公園兼滯洪池單獨計數以供診斷():
    """單獨開欄是為了讓 note 印得出多目標使用辦法的附表條件。"""
    layout = Layout(
        layout_id="地下式",
        parcels=(
            Parcel(use="公園兼滯洪池", geom=box(0, 0, 50, 20), area_m2=1_000.0),
            Parcel(use="住宅區", geom=box(50, 0, 500, 20), area_m2=9_000.0),
        ),
    )
    m = metrics_from_layout(layout, site_area_m2=10_000.0)
    assert m.park_detention_area_m2 == pytest.approx(1_000.0)
    assert m.park_green_plaza_playground_m2 == pytest.approx(1_000.0)


def test_多目標使用附表條件列入待人工確認(rs):
    """開挖 ≤50%、覆土 ≥2m 本產線量不到，不得因全額計入而視為已檢核。"""
    item = rs.by_manual_id("park_multi_purpose_conditions")
    assert item is not None
    assert "50%" in item.理由 and "2 公尺" in item.理由


def test_三十六點的依據不得再引三十五點(rs):
    """三十五點只講「非營業性為限」與「計畫書敘明」，沒說用地類別不變。"""
    rule = rs.by_id("park_green_ratio")
    assert "多目標使用辦法" in rule.查證
    assert "§3③" in rule.備註 or "§3③" in rule.查證


# ══════════════════════════════════ S-4 近門檻吸附須為相對容差


def test_近門檻吸附不得構成法定容差():
    """取代 ticket 01 的 `_COMPARE_NDIGITS >= 12`（該機制已停用）。

    1e-9 在 30,000 ㎡ 上 ＝ 3e-5 ㎡（0.03 平方毫米）；在 0.40 比例上 ＝ 4e-10
    （4e-8 個百分點）。兩者都遠低於任何法律意義，但仍比實測的面積誤差量級
    （2.8e-12）寬約 350 倍。
    """
    assert _REL_TOL <= 1e-9, "調鬆等於改變法定判定，須先確認是否違法"
    assert _REL_TOL >= 1e-12, "小於實測面積誤差量級會讓合規方案假性失敗"


def _rotated_square_area(target_m2: float, deg: float) -> float:
    """在 TWD97 TM2 座標上放一塊「設計上正好 target_m2」的方形基地並旋轉。

    ★ 這是判準測試中唯一碰幾何的地方，而它正是 S-4 那個洞活下來的原因：
      在此之前所有邊界值測試都餵 Python 字面量，鞋帶公式在六位數座標上的
      累積誤差從來沒有進過測試。
    """
    side = math.sqrt(target_m2)
    x0, y0 = 168_000.0, 2_543_000.0  # 臺南一帶，六位數等級
    sq = box(x0, y0, x0 + side, y0 + side)
    return affinity.rotate(sq, deg, origin="centroid").area


def test_旋轉後的面積確實帶有浮點誤差():
    """前提檢查：若哪天 GEOS 變成精確運算，下面那批測試就失去意義。"""
    誤差 = [
        abs(_rotated_square_area(30_000.0, d) - 30_000.0) for d in (7, 13, 22.5, 45, 73)
    ]
    assert max(誤差) > 0, "旋轉後應有浮點誤差，否則本節測不到東西"


@pytest.mark.parametrize("deg", [0, 7, 13, 22.5, 30, 45, 60, 73, 88, 119, 150, 177])
def test_三公頃基地實際幾何面積不得假性擋掉(rs, deg):
    """★ S-4 回歸防線。

    設計上正好 3.0000 公頃的基地，置於 TWD97 座標並旋轉，shapely 算出的面積
    相對誤差可達 2.8e-12。舊機制（round 到小數 12 位）在 30,000 ㎡ 量級上等於
    只保留 1e-12 的**絕對**精度，30 個角度中有 9 個被十二點假性擋掉——過不過
    變成浮點運氣。相對容差與量級無關，全部角度都必須通過。
    """
    area = _rotated_square_area(30_000.0, deg)
    it = _check(rs, "minimum_site_area", plan_category="縣轄市計畫", total_area_m2=area)
    assert it.passed is True, f"旋轉 {deg}° 後面積 {area!r}，設計上正好 3 公頃，不得假性擋掉"


@pytest.mark.parametrize("deg", [0, 31, 67, 145])
def test_實際幾何下面積真的不足仍須擋下(rs, deg):
    """吸附不得變成放水：短少 1 ㎡（相對差 3.3e-5）必須擋下。"""
    area = _rotated_square_area(29_999.0, deg)
    it = _check(rs, "minimum_site_area", plan_category="縣轄市計畫", total_area_m2=area)
    assert it.passed is False


def test_同一個容差要同時服務面積與比例兩個量級(rs):
    """30,000 ㎡ 與 0.40 相差五個數量級——絕對小數位數做不到，相對容差可以。"""
    幾乎剛好 = _check(
        rs,
        "public_facility_total_ratio",
        public_facility_area_m2=TOTAL * 0.35 * (1 - 1e-13),
    )
    assert 幾乎剛好.passed is True
    實害 = evaluate(
        LayoutMetrics(total_area_m2=1_000_000.0, public_facility_area_m2=399_999.60), rs
    )
    assert _get(實害, "public_facility_total_ratio").passed is False, (
        "100 公頃案短少 0.4 ㎡ 的相對差是 1e-6，比容差大三個數量級，必須擋下"
    )


# ══════════════════════════════════ S-5 條文備註與查證要到得了輸出


def test_條文備註與查證帶到gate項目(rs):
    """判準檔的防誤讀警語留在 Rule 裡等於沒寫。"""
    ev = evaluate(_m(), rs)
    for i in ev.gate.items:
        assert i.查證, f"{i.條號} {i.名稱} 的查證沒帶出來"
        assert i.條文備註, f"{i.條號} {i.名稱} 的條文備註沒帶出來"


def test_聯外道路的防誤讀警語看得到(rs):
    """「寬度過關不等於本點過關」必須出現在使用者看得到的地方。"""
    it = _check(rs, "access_road_width", access_road_width_m=12.0)
    assert it.passed is True
    assert "容量" in it.條文備註


def test_代用地的逐字解讀標示得出來(rs):
    """規劃人員必須看得出這是有爭議的解讀，才提得出來。"""
    it = _check(rs, "substitute_land_ratio")
    assert "逐字解讀" in it.provenance, "標成純法條等於把我方解讀冒充成法規原文"
    assert "工業區" in it.條文備註


def test_比較表印得出條文備註與查證(tmp_path, rs):
    from openpyxl import load_workbook

    from landuse_plan.report import write_comparison

    ev = evaluate(_m(), rs)
    p = write_comparison(
        tmp_path / "比較.xlsx",
        [(Layout("L1", ()), ev)],
        site_area_m2=TOTAL,
        manual_items=rs.manual_items,
    )
    ws = load_workbook(p)["Gate 逐項"]
    header = [c.value for c in ws[1]]
    assert "條文備註" in header and "查證" in header
    text = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)
    assert "寬度過關不等於本點過關" in text or "容量" in text


# ══════════════════════════════════ 減項（四十二之一的機制）


def _custom(spec) -> RuleSet:
    return RuleSet(
        法源="測",
        法源版本="測",
        法源查核日期="測",
        rules=(
            Rule(
                id="t",
                名稱="含減項",
                條號="測",
                類型="ratio",
                級別="硬門檻",
                provenance="測試",
                spec=spec,
            ),
        ),
    )


def test_減項會降低分子():
    """schema 原本只能加不能減，而四十二之一的抵充地是會翻轉判定方向的扣除。"""
    base = {"分子": ["public_facility_area_m2"], "分母": "total_area_m2", "門檻": 0.40}
    m = LayoutMetrics(
        total_area_m2=10_000.0,
        public_facility_area_m2=4_100.0,
        offset_public_land_m2=200.0,
    )
    assert _get(evaluate(m, _custom(dict(base))), "t").passed is True
    有減項 = _get(evaluate(m, _custom({**base, "減項": ["offset_public_land_m2"]})), "t")
    assert 有減項.passed is False, "扣掉 200 ㎡ 抵充地後只剩 39%"
    assert "已扣除減項" in 有減項.note


def test_減項未量測時回無法判定():
    """把未量測的抵充地當成 0，等於宣稱本案沒有抵充。"""
    m = LayoutMetrics(
        total_area_m2=10_000.0,
        public_facility_area_m2=4_100.0,
        offset_public_land_m2=None,
    )
    item = _get(
        evaluate(
            m,
            _custom(
                {
                    "分子": ["public_facility_area_m2"],
                    "減項": ["offset_public_land_m2"],
                    "分母": "total_area_m2",
                    "門檻": 0.40,
                }
            ),
        ),
        "t",
    )
    assert item.passed is None
    assert "減項欄位未量測" in item.note


def test_抵充地預設為未量測而非零():
    """0.0 的語意是「已量測，抵充為零」——在 ticket 07 之前沒有人量過。"""
    assert LayoutMetrics(total_area_m2=1.0).offset_public_land_m2 is None


# ══════════════════════════════════ 二十六：豁免改用邊界計數


def test_豁免由須設置邊界數導出而非bool(rs):
    """★ bool 版本的約定只寫在註解裡。ticket 04 若寫成「任一側臨河即 True」，
    三面臨農業區、完全沒有退縮的方案就會通過二十六點，且不會有任何徵兆。"""
    全豁免 = _check(rs, "buffer_setback_width", setback_m=0.0, setback_required_boundary_count=0)
    仍須設置 = _check(rs, "buffer_setback_width", setback_m=0.0, setback_required_boundary_count=3)
    assert 全豁免.passed is True
    assert 仍須設置.passed is False, "還有 3 段邊界須設置隔離綠地，退縮 0 公尺不得通過"


def test_邊界數未判定且退縮不足時回無法判定(rs):
    it = _check(rs, "buffer_setback_width", setback_m=0.0, setback_required_boundary_count=None)
    assert it.passed is None


# ══════════════════════════════════ 未涵蓋點次必須寫下來


def test_未涵蓋點次有明列():
    """票名叫「全覆蓋」，不寫下來下一個接手的人會以為 52 點都處理過了。"""
    import yaml

    doc = yaml.safe_load(
        (DEFAULT_RULES_DIR / "layer1_農業區變更審議規範.yaml").read_text(encoding="utf-8")
    )
    未涵蓋 = {str(x["點次"]) for x in doc["未涵蓋點次"]}
    assert {"一", "八", "九", "十一", "三十二", "四十九"} <= 未涵蓋
    # 筆記未收錄者須明白標示，不得寫成「已確認無實體義務」
    for x in doc["未涵蓋點次"]:
        if str(x["點次"]) in {"十一", "三十二", "四十九"}:
            assert "筆記未收錄" in x["來源"], f"{x['點次']} 須標明須回法規原文確認"
