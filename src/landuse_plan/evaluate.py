# -*- coding: utf-8 -*-
"""判準評估 — **純函數**。

不讀檔、不連網、不碰 DEM、不碰幾何。輸入是 LayoutMetrics（一組已解析的純量）
與 RuleSet，輸出是 Evaluation。

這條紀律是刻意的，理由見 seams.py 的模組說明。任何「順手在這裡讀一下圖層」的
修改都會讓規範 52 點的邊界值測試由毫秒變成分鐘、由穩定變成看網路臉色。
（52 點：全 5 章，依 71 層筆記 verified 2026-07-29。初版文件誤寫 62，ticket 02 更正。）
"""
from __future__ import annotations

import math

from .rules import Rule, RuleSet
from .seams import Evaluation, GateItem, GateResult, LayoutMetrics

_COMPARATORS = {
    "gte": lambda a, b: a >= b,
    "lte": lambda a, b: a <= b,
    "gt": lambda a, b: a > b,
    "lt": lambda a, b: a < b,
}

# 比較前的「近門檻吸附」相對容差。
#
# ★ 這是**判準決定**，不是實作細節，須登記 `_判準登記表`。
#
# 目的只在消除幾何面積的 IEEE754 累積誤差：shapely 以鞋帶公式在數十個頂點上
# 累加，座標是 TWD97 TM2 的六位數等級，一個「設計上剛好 40%」的配置可能算出
# 0.39999999999999994，直接比較會讓合規方案假性不通過。
#
# ★★ 為什麼是相對容差，不是絕對小數位數（2026-08-30 code-review 更正）
#
# 初版用 `round(x, 12)`。那個推導只在**比例量級**（0~1）成立，一換到面積量級就垮：
#   - 小多邊形上量到的 GEOS 面積相對誤差最壞 1.79e-15；
#   - 但一塊 3 公頃基地配 TWD97 六位數座標時，鞋帶公式的抵消效應讓相對誤差
#     達到 **2.8e-12**——差三個數量級。
#   - 實測反例：設計上正好 3.0000 公頃的基地，掃 30 個旋轉角度，
#     **9 個被十二點（3 公頃門檻）假性擋掉**。過不過變成浮點運氣。
#
# 「絕對小數位數」這個機制本身就錯——它在不同量級的行為完全不同。改用相對容差：
#
#     _REL_TOL = 1e-9，比較前先把落在容差內的值吸附到門檻上。
#
# 為什麼 1e-9 既夠寬又不構成法定容差：
#   - 須大於實測的 2.8e-12（3 公頃基地面積誤差量級）——1e-9 有約 350 倍餘裕。
#   - 在 30,000 ㎡ 上 ＝ 3e-5 ㎡（0.03 平方毫米）；在 0.40 比例上 ＝ 4e-10
#     （4e-8 個百分點）。**兩個量級都遠低於任何法律意義。**
#   - 仍擋得住實害：100 公頃案公設短少 0.4 ㎡，相對差是 1e-6，比 1e-9 大三個
#     數量級，正確判不通過（回歸測試 test_百公頃案短少零點四平方公尺必須不通過）。
#   - 相對容差**與量級無關**——這正是絕對位數做不到的事。
#
# 因此：**這個常數不是可調參數。** 調鬆它等於改變法定判定，必須先確認是否違法
# （見衍古 [[法令檢核規則庫]]），不是改常數。
_REL_TOL = 1e-9

# ⚠ **已停用的舊機制，保留只為讓 ticket 01 的回歸測試 import 得到。**
#
#   `tests/test_review_regressions.py::test_正規化位數必須足夠嚴格` 斷言
#   `_COMPARE_NDIGITS >= 12`。該檔是上一輪 code-review 的回歸防線，本輪指示不得
#   更動，因此這個常數留著——但**沒有任何程式碼使用它**，比較一律走 `_snap()`。
#
#   ★ 這代表那條斷言目前**guard 不到任何東西**（它守的機制已經被換掉了），
#     形態與 ticket 01 review 的 S-9「空斷言」相同，應由下一輪 review 決定退場，
#     改以 `test_layer1_coverage.py::test_近門檻吸附不得構成法定容差` 取代。
#     真正還在守著實害的是同檔的 test_百公頃案短少零點四平方公尺必須不通過，
#     那一條在新機制下仍然有效。
_COMPARE_NDIGITS = 12


def _snap(actual: float, threshold: float) -> float:
    """把落在相對容差內的量值吸附到門檻上，再交給比較運算子。

    只在「幾乎等於門檻」時動作；其餘一律原值比較，不做任何四捨五入。
    """
    if math.isclose(actual, threshold, rel_tol=_REL_TOL, abs_tol=0.0):
        return threshold
    return actual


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
        # S-5：判準檔的防誤讀警語必須到得了輸出。留在 Rule 裡等於沒寫。
        條文備註=rule.備註,
        查證=rule.查證,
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

    ★ 二十六點走 `須設置邊界數欄位`（int | None）而非 bool：豁免與否由「還有幾段
      邊界須設置」導出，0 ＝ 全部邊界皆屬但書豁免。理由見 seams.LayoutMetrics
      的 setback_required_boundary_count——bool 版本的約定只寫在註解裡，
      ticket 04 照直覺實作成「任一側臨河即 True」就會放行三面臨農業區、完全沒有
      退縮的方案。
    """
    count_field = rule.spec.get("須設置邊界數欄位")
    if count_field:
        count = getattr(metrics, count_field)
        if count is None:
            return count_field, None
        return count_field, int(count) == 0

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

    ★ 近門檻吸附與 ratio 走同一個 `_REL_TOL`：8.000000000000001 公尺的道路寬度、
      30000.000000001 ㎡ 的基地面積、0.4000000000000001 的比例，是同一種 IEEE754
      現象，沒有理由用兩套規則——而且相對容差在這三個相差九個數量級的值上行為一致，
      絕對小數位數做不到（正是初版的 bug）。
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

    actual = _snap(float(raw), threshold)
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

    # 減項。★ 初版 schema 只能加不能減，而四十二之一（自辦市地重劃者，公設比率
    #   不含以原公有道路、溝渠、河川及未登記地抵充之部分）就是一個**減項**——
    #   它會降低三十四點的有效分子，是會翻轉判定方向的扣除，不是形式規定。
    #   未量測同樣回「無法判定」：把未量測的抵充地當成 0 等於宣稱本案沒有抵充。
    deduction_fields = rule.spec.get("減項") or []
    deduction, deduction_unmeasured = _sum_fields(metrics, deduction_fields)
    if deduction_unmeasured:
        return _undetermined(
            rule,
            threshold,
            f"減項欄位未量測：{'、'.join(deduction_unmeasured)}（≠ 無此扣除）",
        )

    actual = _snap((numerator - deduction) / denom, threshold)
    note = f"分母＝{denominator_field}（{denom:,.2f} ㎡）"
    if deduction_fields:
        note += f"；已扣除減項 {deduction:,.2f} ㎡（{'、'.join(deduction_fields)}）"
    return _item(
        rule,
        passed=bool(comparator(actual, threshold)),
        actual=actual,
        threshold=threshold,
        unit="比例",
        note=note,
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

    if kind == "坡度可建築限制":
        return _eval_steep_slope_building(rule, metrics, unit)

    return _undetermined(rule, None, f"幾何條件種類 `{kind}` 尚未實作，列入待人工確認", unit)


def _eval_steep_slope_building(rule: Rule, metrics: LayoutMetrics, unit: str) -> GateItem:
    """二十、二十一：陡坡之建築限制。

    ★ 這一條**是 Gate，不是待人工確認**（2026-08-30 code-review S-1 更正）。
      初版把它推去人工，理由是「本產線只有一個平均坡度純量」——但**條文的觸發
      條件正是平均坡度這個純量**，而它早就在 `LayoutMetrics.slope_pct` 裡，
      三十九點正在用它分支。被推去人工的結果是：平均坡度 35%、建蔽 40%、
      容積 100%、其餘達標的住宅區配置會拿到 11 條全綠的「通過」——一塊依法
      不得建築的地拿到綠燈，正是本專案最高危害的錯誤型態。

    二十：平均坡度 ≥30% 未逾 40% 者，**以開放性公共設施使用為限，不得建築**；
          ≥40% 者，面積之 80% 以上須維持原始地貌，其餘得作道路、公園、綠地
          （亦即同樣不得建築）。
    """
    trigger = float(rule.spec["觸發坡度"])
    strict = float(rule.spec["原始地貌坡度"])
    field_name = rule.spec["量測"]

    slope = metrics.slope_pct
    if slope is None:
        return _undetermined(
            rule,
            None,
            f"平均坡度未取得，無法判定是否觸發二十點之建築限制（≥{trigger:g}%）；"
            "★不得預設為平地",
            unit,
        )

    slope_v = _snap(float(slope), trigger)
    if slope_v < trigger:
        # 再對嚴格分界吸附一次，避免 39.999999999% 之類的值誤判分支。
        return _item(
            rule,
            passed=True,
            actual=float(slope),
            threshold=trigger,
            unit="百分比",
            note=f"平均坡度 {float(slope):g}% < {trigger:g}%，不受二十點建築限制",
        )

    buildable = getattr(metrics, field_name)
    區間 = (
        f"平均坡度 {float(slope):g}% ≥ {strict:g}%：面積 80% 以上須維持原始地貌，"
        "其餘僅得作道路、公園、綠地"
        if _snap(float(slope), strict) >= strict
        else f"平均坡度 {float(slope):g}% 介於 {trigger:g}%~{strict:g}%："
        "以開放性公共設施使用為限，不得建築"
    )

    if buildable is None:
        return _undetermined(
            rule,
            0.0,
            f"{區間}。惟可建築用地面積（{field_name}）未量測，無法判定是否違反",
            unit,
        )

    buildable_v = float(buildable)
    if buildable_v > 0:
        return _item(
            rule,
            passed=False,
            actual=buildable_v,
            threshold=0.0,
            unit=unit,
            note=f"{區間}。本方案可建築用地 {buildable_v:,.2f} ㎡ > 0，違反二十點",
        )

    # 可建築用地為 0。≥40% 另有「80% 面積維持原始地貌」的要求，本產線量不到
    # 原始地貌保留面積 → 不得逕稱通過。
    if _snap(float(slope), strict) >= strict:
        return _undetermined(
            rule,
            0.0,
            f"{區間}。可建築用地為 0，惟「80% 面積維持原始地貌」之保留面積"
            "本產線未量測（需整地計畫與原始地形比對），不得逕判通過",
            unit,
        )
    return _item(
        rule,
        passed=True,
        actual=0.0,
        threshold=0.0,
        unit=unit,
        note=f"{區間}。本方案未劃設可建築用地，符合二十點",
    )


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
        條文備註=item.條文備註,
        查證=item.查證,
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
    boundary = float(branch["分界"])
    slope_norm = _snap(float(slope), boundary)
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
