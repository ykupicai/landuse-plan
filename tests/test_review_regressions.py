# -*- coding: utf-8 -*-
"""ticket 01 code-review 發現的缺陷回歸測試。

沿用 `大量圖資轉換工具` 的既有做法：**把錯法寫成斷言**。每一條都對應一個
review 實測出來的失敗情境，改回舊行為就會變紅。
"""
from __future__ import annotations

import json

import pytest

from landuse_plan.evaluate import _REL_TOL, evaluate
from landuse_plan.metrics import AreaClosureError, metrics_from_layout
from landuse_plan.paths import DataPathError, load_data_paths
from landuse_plan.pipeline import plan_case
from landuse_plan.rules import Rule, RuleSet, load_ruleset
from landuse_plan.seams import (
    GateItem,
    GateResult,
    Layout,
    LayoutMetrics,
    Parcel,
    UnknownUseError,
)
from landuse_plan.site import synthetic_square
from shapely.geometry import box


def _ruleset():
    return load_ruleset()


def _item(ev, rule_id="public_facility_total_ratio"):
    return next(i for i in ev.gate.items if i.id == rule_id)


# ══════════════════════════════════════════ S-1 三態不得壓成二態


def _gate(*states: bool | None) -> GateResult:
    return GateResult(
        items=tuple(
            GateItem(f"r{i}", "項", "條", "ratio", "法條", s, None, None, "")
            for i, s in enumerate(states)
        )
    )


def test_全項無法判定不得判成通過():
    """初版 `passed` 用 all(is not False)，全 None 會回 True，比較表印「通過」。

    失敗情境：ticket 02 建檔完成但 width/geometry 類型未實作時，一個聯外道路
    只有 6 公尺的方案會拿到綠燈。
    """
    g = _gate(None, None)
    assert g.status == "未完成判定"
    assert g.status != "通過"


def test_有明確違規時為不通過():
    assert _gate(True, False, None).status == "不通過"


def test_全部通過才是通過():
    assert _gate(True, True).status == "通過"


def test_混合未判定不得算通過():
    assert _gate(True, None).status == "未完成判定"


# ══════════════════════════════════════════ S-2 正規化位數不得構成法定容差


def test_近門檻吸附不得構成法定容差():
    """本條在 ticket 02 被改寫過一次，理由記於此，以免下一位接手者誤以為有人來放水。

    初版斷言 `_COMPARE_NDIGITS >= 12`，守的是「絕對小數位數」機制。ticket 02 的
    code-review 證明**那個機制本身是錯的**：絕對位數在不同量級行為不同——對比例
    （0.4）夠嚴，對面積（30,000 ㎡）卻只剩 1e-12 絕對精度。實測一塊設計上正好
    3 公頃的基地掃 30 個旋轉角度，10 個被十二點假性擋掉。機制已換成相對容差。

    這是**斷言的對象被正當替換**，不是把礙事的測試改掉。判斷法：舊機制若還在，
    這條會不會失效？會——常數已無人使用，留著是空斷言，反而讓人以為有防線。
    """
    assert _REL_TOL <= 1e-9, "調鬆等於改變法定判定，須先確認是否違法"
    assert _REL_TOL >= 1e-12, "小於實測面積誤差量級（2.5e-12）會讓合規方案假性失敗"


def test_百公頃案短少零點四平方公尺必須不通過():
    """review 實測反例：ndigits=6 時此案被判通過。"""
    m = LayoutMetrics(
        total_area_m2=1_000_000.0,
        public_facility_area_m2=399_999.60,
    )
    ev = evaluate(m, _ruleset())
    assert _item(ev).passed is False, "39.9999600% 依三十四點不合規，不得放行"


def test_浮點誤差仍須被吸收():
    """收緊位數不得反過來讓合規方案假性失敗。"""
    m = LayoutMetrics(total_area_m2=1.0, public_facility_area_m2=0.4 - 1e-15)
    assert _item(evaluate(m, _ruleset())).passed is True


# ══════════════════════════════════════════ S-3 None 不得靜默當成 0


def test_分子欄位未量測時回無法判定而非通過():
    """`or 0.0` 會把「未量測」變成「面積為零」，分子少算一整項卻仍回 pass/fail。"""
    rs = _ruleset()
    r = rs.rules[0]
    custom = RuleSet(
        法源=rs.法源,
        法源版本=rs.法源版本,
        法源查核日期=rs.法源查核日期,
        rules=(
            Rule(
                id="tmp",
                名稱="含未量測欄位",
                條號="測",
                類型="ratio",
                級別="硬門檻",
                provenance="測試",
                spec={
                    "分子": ["public_facility_area_m2", "offset_public_land_m2"],
                    "分母": "total_area_m2",
                    "門檻": 0.40,
                    "比較": "gte",
                },
            ),
        ),
    )
    m = LayoutMetrics(
        total_area_m2=10_000.0,
        public_facility_area_m2=4_000.0,
        offset_public_land_m2=None,  # 未量測
    )
    item = _item(evaluate(m, custom), "tmp")
    assert item.passed is None
    assert "未量測" in item.note


# ══════════════════════════════════════════ S-4 公用設備用地是法定第三成分


def test_公用設備用地計入三十四點分子():
    """38% 公設 ＋ 3% 公用設備用地 ＝ 41%，合規。漏列會被算成 38% 假性不通過。"""
    m = LayoutMetrics(
        total_area_m2=10_000.0,
        public_facility_area_m2=3_800.0,
        utility_facility_area_m2=300.0,
    )
    assert _item(evaluate(m, _ruleset())).passed is True


def test_公用設備用地不得重複計入公共設施():
    """兩者在三十四點並列，若 metrics 分類重疊會灌水。"""
    from landuse_plan.metrics import PUBLIC_FACILITY_USES, UTILITY_FACILITY_USES

    assert not (PUBLIC_FACILITY_USES & UTILITY_FACILITY_USES)


# ══════════════════════════════════════════ S-6 用地類別白名單


@pytest.mark.parametrize("bad", ["兒童遊樂場用地", "綠地 ", "公共兒童遊樂場", "住宅"])
def test_未知用地類別必須硬錯(bad):
    """初版是自由字串，打錯字會讓該筆用地從所有分子中靜默消失。"""
    with pytest.raises(UnknownUseError):
        Parcel(use=bad, geom=box(0, 0, 1, 1), area_m2=1.0)


def test_合法用地類別可建立():
    assert Parcel(use="兒童遊樂場", geom=box(0, 0, 1, 1), area_m2=1.0).use == "兒童遊樂場"


def test_分區面積總和與基地不符必須硬錯():
    """切分重疊或有空隙時，比例照樣算得出來但會是錯的。"""
    layout = Layout(
        layout_id="X",
        parcels=(Parcel(use="住宅區", geom=box(0, 0, 50, 50), area_m2=2_500.0),),
    )
    with pytest.raises(AreaClosureError):
        metrics_from_layout(layout, site_area_m2=10_000.0)


# ══════════════════════════════════════════ S-7 無法判定的成因要分開報


def test_門檻未定義的診斷不得說成分母為零():
    m = LayoutMetrics(total_area_m2=10_000.0, public_facility_area_m2=4_000.0, target_zone="商業區")
    item = _item(evaluate(m, _ruleset()))
    assert item.passed is None
    assert "商業區" in item.note and "分母" not in item.note


# ══════════════════════════════════════════ S-8 Layer 2 警示不得綁在 rows[0]


def test_候選集為空時仍顯示Layer2警示(tmp_path):
    from landuse_plan.report import write_comparison
    from openpyxl import load_workbook

    p = write_comparison(
        tmp_path / "空.xlsx",
        [],
        site_area_m2=10_000.0,
        layer2_missing=True,
        layer2_plan_area="善化都市計畫",
    )
    text = "\n".join(
        str(c.value) for row in load_workbook(p)["方案比較"].iter_rows() for c in row if c.value
    )
    assert "Layer 2 未建檔" in text and "善化都市計畫" in text


# ══════════════════════════════════════════ 阻擋 1：續跑必須真的跳過階段


def test_續跑會跳過已完成階段(tmp_path):
    plan_case("synthetic:300", "案", tmp_path, check_paths=False,
              gen_params={"assumed_access": "北"})
    artifact = tmp_path / "artifacts" / "site.json"
    assert artifact.exists(), "中間產物必須落地，否則無法續跑"

    # 竄改中間產物；若第二次執行真的跳過 read_site，就會沿用被竄改的值
    d = json.loads(artifact.read_text(encoding="utf-8"))
    d["source"] = "續跑證明"
    artifact.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")

    plan_case("synthetic:300", "案", tmp_path, check_paths=False,
              gen_params={"assumed_access": "北"})
    assert json.loads(artifact.read_text(encoding="utf-8"))["source"] == "續跑證明", (
        "read_site 應被跳過，中間產物不應被覆寫（初版每次都從頭重跑，"
        "所謂 checkpoint 只是執行紀錄）"
    )


def test_輸入變更時捨棄舊checkpoint(tmp_path):
    plan_case("synthetic:300", "案", tmp_path, check_paths=False,
              gen_params={"assumed_access": "北"})
    plan_case("synthetic:320", "案", tmp_path, check_paths=False,  # 換基地
              gen_params={"assumed_access": "北"})
    state = json.loads((tmp_path / "run_state.json").read_text(encoding="utf-8"))
    assert state["data"]["read_site"]["area_m2"] == pytest.approx(102_400.0), (
        "換了輸入卻沿用舊 checkpoint 會拿舊結果配新標題"
    )


# ══════════════════════════════════════════ 阻擋 2 / S-3：路徑檢查涵蓋面


def test_圖資版本有被記錄():
    paths = load_data_paths()
    versions = paths.versions()
    assert versions, "至少都市計畫圖層應讀得到 .版本.txt"


def test_直譯器路徑失效必須硬停(tmp_path):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text(
        "sibling_repo: C:\\Users\\user\\Documents\\Claude\\Projects\\大量圖資轉換工具\n"
        "interpreters: {system: python, qgis: X:\\不存在\\python-qgis-ltr.bat}\n"
        "script_interpreter: {}\n"
        "layers: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(DataPathError, match="直譯器"):
        load_data_paths(cfg)


def test_未登錄的腳本不得靜默預設系統python():
    paths = load_data_paths()
    with pytest.raises(DataPathError, match="未登錄"):
        paths.interpreter_for("某支沒登錄的腳本.py")


# ══════════════════════════════════════════ 應修 4：逃生門必須留痕


def test_略過路徑檢查必須在狀態檔留痕(tmp_path):
    plan_case("synthetic:300", "案", tmp_path, check_paths=False,
              gen_params={"assumed_access": "北"})
    state = json.loads((tmp_path / "run_state.json").read_text(encoding="utf-8"))
    assert any("skip-path-check" in w for w in state["warnings"]), (
        "略過驗證卻照樣產出看似正常的報表，正是 spec 要防的靜默降級"
    )
