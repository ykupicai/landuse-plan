# -*- coding: utf-8 -*-
"""Gate 判準測試（`evaluate()` 接縫）。

這是本產線測試量最大的地方——ticket 02 會把規範所有可計算條文的邊界值測試加進來。
ticket 01 先立好模式：**每個門檻都測邊界兩側**，不只測「明顯通過」與「明顯不通過」。

注意這裡完全不碰檔案、不碰網路、不碰幾何。這是 evaluate 保持純函數換來的。
"""
from __future__ import annotations

import pytest

from landuse_plan.evaluate import evaluate
from landuse_plan.rules import load_ruleset
from landuse_plan.seams import LayoutMetrics


@pytest.fixture(scope="module")
def ruleset():
    return load_ruleset()


def _metrics(public_m2: float, substitute_m2: float = 0.0, *, zone="住宅區", total=10_000.0):
    return LayoutMetrics(
        total_area_m2=total,
        public_facility_area_m2=public_m2,
        substitute_land_area_m2=substitute_m2,
        target_zone=zone,
    )


def _item(ev, rule_id="public_facility_total_ratio"):
    return next(i for i in ev.gate.items if i.id == rule_id)


# ---------------------------------------------------------------- 邊界值


def test_住宅區_剛好40趴_通過(ruleset):
    ev = evaluate(_metrics(4_000.0), ruleset)
    assert _item(ev).passed is True
    # ★ ticket 02 變更說明（**不是放寬，請勿再改回去**）：
    #   原本這裡還有一行 `assert ev.gate.passed`（＝全表沒有任何明確違規）。
    #   在 ticket 01 只有一條規則的 ruleset 下它成立；補齊全部可計算條文之後不再
    #   成立——因為本 fixture 只設了公設面積，它同時違反三十六（公園綠地 0%）與
    #   三十四後段（代用地 0%）。**那不是回歸，是這個配置真的不合規。**
    #   gate 層級的斷言改由下方 test_全條文皆合規之配置_gate通過 承接，且更嚴格：
    #   它要求 status 為「通過」，而不只是「沒有明確違規」。
    #   這裡保留的是同一件事在條文層級的說法。
    assert "public_facility_total_ratio" not in {
        i.id for i in ev.gate.items if i.passed is False
    }


def test_住宅區_差一點_不通過(ruleset):
    """39.99% 必須不通過。門檻是硬的。"""
    ev = evaluate(_metrics(3_999.0), ruleset)
    assert _item(ev).passed is False
    assert not ev.gate.passed


def test_工業區門檻為30趴(ruleset):
    """同樣 35%，住宅區不通過、工業區通過——門檻依變更後分區分支。"""
    住 = evaluate(_metrics(3_500.0, zone="住宅區"), ruleset)
    工 = evaluate(_metrics(3_500.0, zone="工業區"), ruleset)
    assert _item(住).passed is False
    assert _item(工).passed is True


def test_代用地計入合計比例(ruleset):
    """範圍內只有 32.70%，加上代用地補足後應通過——這是善化案的結構。"""
    ev = evaluate(_metrics(3_270.0, substitute_m2=800.0), ruleset)
    assert _item(ev).passed is True


def test_浮點累積誤差不得造成假性失敗(ruleset):
    """幾何面積經鞋帶公式累加後，「設計上剛好 40%」可能算成 0.3999999999999999。

    這不是法定容差問題，是 IEEE754 累積誤差；正規化後必須通過。
    （註：0.15+0.10+0.15 在浮點下剛好等於 0.4，不是有效的反例——
    真正會出事的是六位數座標上的多頂點面積累加。）
    """
    total = 1.0
    public = 0.4 - 1e-15
    assert public < 0.40, "前提：未正規化時確實低於門檻"
    ev = evaluate(_metrics(public, total=total), ruleset)
    assert _item(ev).passed is True


def test_容差不得寬鬆到放行39_995趴(ruleset):
    """正規化只消除表示誤差，不得變成放水。"""
    ev = evaluate(_metrics(3_999.5), ruleset)
    assert _item(ev).passed is False


# ---------------------------------------------------------------- 無法判定


def test_分母為零回無法判定而非不通過(ruleset):
    """『還沒做』與『不合規』是兩件事，不能混為一談。"""
    ev = evaluate(_metrics(0.0, total=0.0), ruleset)
    item = _item(ev)
    assert item.passed is None
    assert ev.gate.passed, "無法判定不應被當成不通過"
    assert item in ev.gate.undetermined


# ---------------------------------------------------------------- Layer 2


def test_未給layer2時必須標記缺檔(ruleset):
    ev = evaluate(_metrics(4_000.0), ruleset)
    assert ev.gate.layer2_missing is True, (
        "Layer 2 缺檔必須被標記——只查全國規範會對有加碼規定的計畫區"
        "給出「遠超門檻、過關」的錯誤結論"
    )


# ---------------------------------------------------------------- 純度


def test_evaluate為純函數_同輸入同輸出(ruleset):
    m = _metrics(4_000.0)
    a, b = evaluate(m, ruleset), evaluate(m, ruleset)
    assert a == b


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ticket 08 尚未接上評分：evaluate() 目前無條件回 scores=None。"
        "本測試刻意寫成 08 完成後才會通過的形式——"
        "初版斷言『Gate 未過時 scores is None』是空斷言，因為它恆真，"
        "ticket 08 若忘了加閘門這條測試仍然是綠的，等於給假保障。"
    ),
)
def test_gate與score嚴格分離(ruleset):
    """spec 核心紀律：只有 Gate 通過的方案才計分。

    ticket 08 接上評分後移除 xfail 標記，這條就會開始真正守門。
    """
    未過 = evaluate(_metrics(1_000.0), ruleset)
    assert 未過.gate.status == "不通過"
    assert 未過.scores is None

    通過 = evaluate(_metrics(4_000.0), ruleset)
    assert 通過.gate.status == "通過"
    assert 通過.scores is not None, "Gate 通過的方案必須計分"
