# -*- coding: utf-8 -*-
"""判準評估 — **純函數**。

不讀檔、不連網、不碰 DEM、不碰幾何。輸入是 LayoutMetrics（一組已解析的純量）
與 RuleSet，輸出是 Evaluation。

這條紀律是刻意的，理由見 seams.py 的模組說明。任何「順手在這裡讀一下圖層」的
修改都會讓規範 62 點的邊界值測試由毫秒變成分鐘、由穩定變成看網路臉色。
"""
from __future__ import annotations

from .rules import Rule, RuleSet
from .seams import Evaluation, GateItem, GateResult, LayoutMetrics

_COMPARATORS = {
    "gte": lambda a, b: a >= b,
    "lte": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "lt": lambda a, b: a < b,
}

# 比較前的正規化位數。
#
# ★ 這是**判準決定**，不是實作細節，須登記 `_判準登記表`。
#
# 目的**只有**消除 IEEE754 累積誤差。
#
# 這裡的誤差來源不是「幾個好看的小數相加」——實測 0.15+0.10+0.15 在浮點下剛好
# 等於 0.4，不會出事。真正的來源是**幾何面積**：shapely 以鞋帶公式在數十個
# 頂點上累加，座標又是 TWD97 TM2 的六位數等級，一個「設計上剛好 40%」的配置
# 很可能算出 0.39999999999999994。那時直接比較會讓合規方案假性不通過。
# 四捨五入到小數 6 位（＝百分比小數第 4 位）可吸收這個量級的累積誤差。
#
# 它**不是**法定門檻的容差：39.995%（0.39995）在 6 位下仍是 0.39995，不會被
# 放行。若日後有人想調鬆這個值以「讓差一點的案子過」，那是改變法定判定，
# 必須先確認是否違法（見衍古 [[法令檢核規則庫]]），不是改常數。
_COMPARE_NDIGITS = 6


def _sum_fields(metrics: LayoutMetrics, names: list[str]) -> float:
    return sum(float(getattr(metrics, n) or 0.0) for n in names)


def _eval_ratio(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    numerator_fields = rule.spec.get("分子") or []
    denominator_field = rule.spec.get("分母")
    threshold = rule.threshold_for(metrics.target_zone)
    comparator = _COMPARATORS[rule.spec.get("比較", "gte")]

    denom = float(getattr(metrics, denominator_field) or 0.0)
    if denom <= 0 or threshold is None:
        return GateItem(
            id=rule.id,
            名稱=rule.名稱,
            條號=rule.條號,
            類型=rule.類型,
            provenance=rule.provenance,
            passed=None,
            actual=None,
            threshold=threshold,
            unit="比例",
            note="分母為零或門檻未定義，無法判定（≠ 不通過）",
        )

    actual = round(_sum_fields(metrics, numerator_fields) / denom, _COMPARE_NDIGITS)
    return GateItem(
        id=rule.id,
        名稱=rule.名稱,
        條號=rule.條號,
        類型=rule.類型,
        provenance=rule.provenance,
        passed=bool(comparator(actual, threshold)),
        actual=actual,
        threshold=threshold,
        unit="比例",
        note=f"分母＝{denominator_field}（{denom:,.2f} ㎡）",
    )


_DISPATCH = {
    "ratio": _eval_ratio,
    # ticket 02 補：width / geometry / intensity
}


def evaluate(metrics: LayoutMetrics, ruleset: RuleSet) -> Evaluation:
    """對一組已量測的配置數值執行判準檢核。

    未實作的類型會回 passed=None（無法判定）而**不是** passed=False。
    把「還沒做」說成「不合規」會讓使用者以為方案有問題，那是另一種無聲錯誤。
    """
    items: list[GateItem] = []
    for rule in ruleset.rules:
        handler = _DISPATCH.get(rule.類型)
        if handler is None:
            items.append(
                GateItem(
                    id=rule.id,
                    名稱=rule.名稱,
                    條號=rule.條號,
                    類型=rule.類型,
                    provenance=rule.provenance,
                    passed=None,
                    actual=None,
                    threshold=None,
                    unit="",
                    note=f"類型 `{rule.類型}` 尚未實作，列入待人工確認",
                )
            )
            continue
        items.append(handler(rule, metrics))

    gate = GateResult(
        items=tuple(items),
        layer2_missing=ruleset.layer2_missing,
        layer2_plan_area=ruleset.layer2_plan_area,
    )
    # 評分由 ticket 08 接上；Gate 未過者一律不計分。
    return Evaluation(gate=gate, scores=None)
