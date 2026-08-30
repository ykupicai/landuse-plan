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
# 目的只在消除幾何面積的 IEEE754 累積誤差：shapely 以鞋帶公式在數十個頂點上
# 累加，座標是 TWD97 TM2 的六位數等級，一個「設計上剛好 40%」的配置可能算出
# 0.39999999999999994，直接比較會讓合規方案假性不通過。
#
# ★★ 位數怎麼定的（2026-08-30 實測，勿憑感覺調整）
#
# 以 Fraction 精確有理數對 300 個不規則多邊形（50~400 頂點、TWD97 TM2 座標、
# 面積 0.1~50 m）算 ground truth，與 GEOS 面積比對：
#     最壞相對誤差 = 1.79e-15
# 而四捨五入到小數 N 位，在 0.40 門檻上放行的相對鬆度為 5×10^-(N+1) / 0.4：
#     N=6  → 1.25e-6   （比實測誤差寬約 7 億倍——這是**實質法定容差**，不可接受）
#     N=12 → 1.25e-12  （比實測誤差寬約 700 倍，足以吸收誤差且不構成容差）
#
# N=6 的實際反例（初版曾放行）：100 公頃案，公設＋代用地 399,999.60 ㎡，
# 真實比例 39.9999600%，依三十四點「不得少於 40%」為不合規，卻被判通過——
# 短少 0.4 ㎡ 的實質土地，且判定方向錯誤。同樣的鬆度對 `lte` 型條文
# （三十點 商業使用 ≤10%）會反向放行超標方案。
#
# 因此：**這個常數不是可調參數。** 要調鬆它等於改變法定判定，必須先確認
# 是否違法（見衍古 [[法令檢核規則庫]]），不是改常數。
_COMPARE_NDIGITS = 12


def _sum_fields(metrics: LayoutMetrics, names: list[str]) -> tuple[float, list[str]]:
    """加總分子欄位。回傳 (總和, 未量測欄位清單)。

    ★ 絕不把 None 當成 0。`None` 的語意是「未量測／需人工確認」，`0.0` 的語意是
    「量測結果為零」。混為一談會讓分子少算一整項，而結果仍回報 pass/fail——
    典型的無聲錯誤。任一欄位為 None 時，呼叫端必須回 passed=None。
    """
    total = 0.0
    unmeasured: list[str] = []
    for n in names:
        v = getattr(metrics, n)
        if v is None:
            unmeasured.append(n)
        else:
            total += float(v)
    return total, unmeasured


def _undetermined(rule: Rule, threshold: float | None, note: str) -> GateItem:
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
        note=note,
    )


def _eval_ratio(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    numerator_fields = rule.spec.get("分子") or []
    denominator_field = rule.spec.get("分母")
    threshold = rule.threshold_for(metrics.target_zone)
    comparator = _COMPARATORS[rule.spec.get("比較", "gte")]

    # 三個「無法判定」的成因分開報，不可混為同一句話——診斷訊息誤導會讓使用者
    # 去查錯的東西。
    if threshold is None:
        return _undetermined(
            rule,
            None,
            f"變更目標分區「{metrics.target_zone}」無對應門檻"
            f"（本條僅訂 {list((rule.spec.get('門檻') or {}).keys())}）",
        )

    denom_raw = getattr(metrics, denominator_field)
    if denom_raw is None:
        return _undetermined(rule, threshold, f"分母 {denominator_field} 未量測")
    denom = float(denom_raw)
    if denom <= 0:
        return _undetermined(rule, threshold, f"分母 {denominator_field} 為零，無法計算比例")

    numerator, unmeasured = _sum_fields(metrics, numerator_fields)
    if unmeasured:
        return _undetermined(
            rule, threshold, f"分子欄位未量測：{'、'.join(unmeasured)}（≠ 該項面積為零）"
        )

    actual = round(numerator / denom, _COMPARE_NDIGITS)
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
