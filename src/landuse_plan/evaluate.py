# -*- coding: utf-8 -*-
"""判準評估 — **純函數**。

不讀檔、不連網、不碰 DEM、不碰幾何。輸入是 LayoutMetrics（一組已解析的純量）
與 RuleSet，輸出是 Evaluation。

這條紀律是刻意的，理由見 seams.py 的模組說明。任何「順手在這裡讀一下圖層」的
修改都會讓規範 52 點的邊界值測試由毫秒變成分鐘、由穩定變成看網路臉色。
（52 點：全 5 章，依 71 層筆記 verified 2026-07-29。初版文件誤寫 62，ticket 02 更正。）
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


def _item(
    rule: Rule,
    *,
    passed: bool | None,
    actual: float | None,
    threshold: float | None,
    unit: str,
    note: str = "",
    適用: bool = True,
) -> GateItem:
    return GateItem(
        id=rule.id,
        名稱=rule.名稱,
        條號=rule.條號,
        類型=rule.類型,
        provenance=rule.provenance,
        passed=passed,
        actual=actual,
        threshold=threshold,
        unit=unit,
        note=note,
        適用=適用,
    )


def _undetermined(
    rule: Rule, threshold: float | None, note: str, unit: str = "比例"
) -> GateItem:
    return _item(rule, passed=None, actual=None, threshold=threshold, unit=unit, note=note)


def _not_applicable(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    """條文本身不規範此種案件。★不是「無法判定」——它永遠不會有答案。"""
    return _item(
        rule,
        passed=None,
        actual=None,
        threshold=None,
        unit="",
        適用=False,
        note=(
            f"本條不適用於變更為「{metrics.target_zone}」之案件"
            f"（條文適用範圍：{'、'.join(rule.spec.get('適用分區') or [])}）"
        ),
    )


def _exemption_state(rule: Rule, metrics: LayoutMetrics) -> tuple[str | None, bool | None]:
    """讀取條文的法定例外／擬制旗標。回傳 (欄位名, 值)；無此設計時回 (None, None)。

    ★ 這裡處理的只有**事實認定型**的例外（`例外欄位`，bool | None）：
      十三後段「為既成道路或都市計畫道路分隔者視同完整連接」、
      二十六但書「面臨公共水域或永久性綠地空地」。
      它們的 None 代表「還沒判定這件事實」，因此量值不足時不得逕判不通過。

    ★ **主張型**的例外（`主張例外欄位`，str | None）不走這裡：十二Ⅱ 的四款例外是
      申請人主張＋都委會裁量，None 代表「沒有主張」，面積不足就是不通過。
      兩者若混用，一個沒主張任何例外的 2 公頃基地會被判成「無法判定」而逃過門檻——
      本專案最忌的無聲錯誤（且方向是放行）。
    """
    field_name = rule.spec.get("例外欄位")
    if not field_name:
        return None, None
    return field_name, getattr(metrics, field_name)


def _compare_scalar(
    rule: Rule,
    metrics: LayoutMetrics,
    *,
    field_name: str,
    threshold: float,
    unit: str,
) -> GateItem:
    """量值型（width / geometry / intensity）的共用比較，含法定例外處理。

    ★ 正規化與 ratio 走同一個 `_COMPARE_NDIGITS`：8.000000000000001 公尺的道路寬度
      與 0.4000000000000001 的比例是同一種 IEEE754 現象，沒有理由用兩套規則。
    """
    comparator = _COMPARATORS[rule.spec.get("比較", "gte")]
    exempt_field, exempt = _exemption_state(rule, metrics)

    # 法定例外／擬制成立 → 直接通過，不必量值（例：十三後段道路分隔視同完整連接）。
    if exempt is True:
        return _item(
            rule,
            passed=True,
            actual=None,
            threshold=threshold,
            unit=unit,
            note=f"依法定例外通過：{rule.spec.get('例外說明', exempt_field)}",
        )

    raw = getattr(metrics, field_name)
    if raw is None:
        return _undetermined(rule, threshold, f"{field_name} 未量測（≠ 該值為零）", unit)

    actual = round(float(raw), _COMPARE_NDIGITS)
    ok = bool(comparator(actual, threshold))

    # 量值不足，但法定例外尚未判定 → 不得逕判不通過。
    # 一個被 12 公尺計畫道路分隔的合法基地，連接寬度量到的就是 0。
    if not ok and exempt_field is not None and exempt is None:
        return _undetermined(
            rule,
            threshold,
            f"量值 {actual:g} 未達門檻，但法定例外「{rule.spec.get('例外說明', exempt_field)}」"
            f"尚未判定（{exempt_field} 為 None）；判定後才能定案",
            unit,
        )

    note = ""
    if exempt is False and rule.spec.get("例外說明"):
        note = f"已確認不適用法定例外（{rule.spec['例外說明']}）"
    return _item(
        rule, passed=ok, actual=actual, threshold=threshold, unit=unit, note=note
    )


def _eval_ratio(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    if not rule.applies_to(metrics.target_zone):
        return _not_applicable(rule, metrics)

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
    return _item(
        rule,
        passed=bool(comparator(actual, threshold)),
        actual=actual,
        threshold=threshold,
        unit="比例",
        note=f"分母＝{denominator_field}（{denom:,.2f} ㎡）",
    )


def _eval_width(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    """寬度門檻：十四 聯外道路 ≥8m、二十六 隔離綠地／退縮 ≥10m、三十七 步道 ≥1.5m。"""
    if not rule.applies_to(metrics.target_zone):
        return _not_applicable(rule, metrics)

    unit = rule.spec.get("單位", "公尺")
    threshold = rule.threshold_for(metrics.target_zone)
    if threshold is None:
        return _undetermined(
            rule,
            None,
            f"變更目標分區「{metrics.target_zone}」無對應門檻"
            f"（本條僅訂 {list((rule.spec.get('門檻') or {}).keys())}）",
            unit,
        )
    return _compare_scalar(
        rule, metrics, field_name=rule.spec["量測"], threshold=threshold, unit=unit
    )


def _eval_geometry(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    """幾何條件：十二 最小面積（依都市計畫種類分支）、十三 連接部分最小寬度。"""
    if not rule.applies_to(metrics.target_zone):
        return _not_applicable(rule, metrics)

    kind = rule.spec.get("幾何")
    unit = rule.spec.get("單位", "公尺")

    if kind == "最小面積":
        table = rule.spec.get("門檻依都市計畫種類") or {}
        category = metrics.plan_category
        if category is None:
            return _undetermined(
                rule,
                None,
                "都市計畫種類未判定，無法決定 3 公頃或 5 公頃門檻"
                "（十二Ⅰ依直轄市／省轄市／縣轄市計畫 3 公頃、鄉街／鎮／特定區計畫 5 公頃分支）；"
                "★不得預設走 3 公頃那支",
                unit,
            )
        if category not in table:
            return _undetermined(
                rule,
                None,
                f"都市計畫種類「{category}」不在本條登錄的種類內"
                f"（{list(table.keys())}）——請確認判定結果或補登錄，不得沿用其他種類的門檻",
                unit,
            )
        threshold = float(table[category])
        item = _compare_scalar(
            rule, metrics, field_name=rule.spec["量測"], threshold=threshold, unit=unit
        )
        note_prefix = f"都市計畫種類＝{category}"

        # 十二Ⅱ 四款例外（及二之一排除條款）：申請人主張時，面積未達門檻**不得**逕判
        # 不通過，也**不得**逕判通過——例外之認定屬都委會裁量。
        # 未主張（None）時不觸發，面積不足即為不通過。
        claim_field = rule.spec.get("主張例外欄位")
        claim = getattr(metrics, claim_field) if claim_field else None
        if item.passed is False and claim:
            return _undetermined(
                rule,
                threshold,
                f"{note_prefix}；面積 {metrics.total_area_m2:,.2f} ㎡ 未達門檻 "
                f"{threshold:,.0f} ㎡，惟主張例外：{claim}。"
                "例外之認定屬都委會裁量事項，產線不代為判定——列入待人工確認",
                unit,
            )
        if item.passed is False:
            return _undetermined_free(
                item,
                f"{note_prefix}；未達門檻。可考量十二Ⅱ 四款例外或二之一排除條款，"
                "惟須經都委會審決（本次未主張，故按未達門檻計）",
            )
        return _undetermined_free(item, note_prefix)

    if kind == "連接寬度":
        threshold = rule.threshold_for(metrics.target_zone)
        if threshold is None:
            return _undetermined(rule, None, "本條門檻未登錄", unit)
        return _compare_scalar(
            rule, metrics, field_name=rule.spec["量測"], threshold=threshold, unit=unit
        )

    return _undetermined(rule, None, f"幾何條件種類 `{kind}` 尚未實作，列入待人工確認", unit)


def _undetermined_free(item: GateItem, note: str) -> GateItem:
    """只換備註，不動判定。用於在已定案的 GateItem 上補脈絡說明。"""
    joined = f"{note}；{item.note}" if item.note else note
    return GateItem(
        id=item.id,
        名稱=item.名稱,
        條號=item.條號,
        類型=item.類型,
        provenance=item.provenance,
        passed=item.passed,
        actual=item.actual,
        threshold=item.threshold,
        unit=item.unit,
        note=joined,
        適用=item.適用,
    )


def _eval_intensity(rule: Rule, metrics: LayoutMetrics) -> GateItem:
    """開發強度：三十九 建蔽率／平均容積率，依原始地形平均坡度 15% 分支。"""
    if not rule.applies_to(metrics.target_zone):
        return _not_applicable(rule, metrics)

    unit = rule.spec.get("單位", "百分比")
    branch = rule.spec.get("坡度分支")

    if branch is None:
        threshold = rule.threshold_for(metrics.target_zone)
        if threshold is None:
            return _undetermined(rule, None, "本條門檻未登錄", unit)
        return _compare_scalar(
            rule, metrics, field_name=rule.spec["量測"], threshold=threshold, unit=unit
        )

    slope = getattr(metrics, branch.get("量測", "slope_pct"))
    if slope is None:
        return _undetermined(
            rule,
            None,
            "平均坡度未取得，無法決定三十九點的坡度分支"
            f"（{branch['分界']}% 以上：{branch['分界以上']}；其餘：{branch['分界以下']}）；"
            "★不得預設走平地分支——那會讓陡坡基地拿到寬鬆的上限",
            unit,
        )

    # 分界值屬「以上」那一支：條文寫「平均坡度百分之十五以上者」。
    slope_norm = round(float(slope), _COMPARE_NDIGITS)
    boundary = float(branch["分界"])
    steep = slope_norm >= boundary
    threshold = float(branch["分界以上"] if steep else branch["分界以下"])

    item = _compare_scalar(
        rule, metrics, field_name=rule.spec["量測"], threshold=threshold, unit=unit
    )
    return _undetermined_free(
        item,
        f"平均坡度 {slope_norm:g}%（{'≥' if steep else '<'} {boundary:g}%）"
        f"→ 適用上限 {threshold:g}",
    )


_DISPATCH = {
    "ratio": _eval_ratio,
    "width": _eval_width,
    "geometry": _eval_geometry,
    "intensity": _eval_intensity,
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
        # 不可計算條文原樣帶下去，讓輸出端印得出「待人工確認清單」。
        # 它們**不在** items 內——進了 items 就會被讀成檢核過了。
        manual_items=ruleset.manual_items,
    )
    # 評分由 ticket 08 接上；Gate 未過者一律不計分。
    return Evaluation(gate=gate, scores=None)
