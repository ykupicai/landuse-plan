# -*- coding: utf-8 -*-
"""方案比較表輸出。

ticket 01 只出 Gate 逐項結果與面積統計。三維度分數與排序由 **ticket 08** 補，
方案間差異度警報由 **ticket 09** 補。

★ Layer 2 缺檔警示必須出現在表上，不能只寫在 log——使用者看的是表，不是終端機。
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .seams import Evaluation, Layout

_WARN_FILL = PatternFill("solid", fgColor="FFF3CD")
_FAIL_FILL = PatternFill("solid", fgColor="F8D7DA")
_UNDET_FILL = PatternFill("solid", fgColor="E2E3E5")


def write_comparison(
    path: Path,
    rows: list[tuple[Layout, Evaluation]],
    *,
    site_area_m2: float,
    ruleset_desc: str = "",
    ruleset_sources: tuple[str, ...] = (),
    法源查核日期: str = "",
    layer2_missing: bool = False,
    layer2_plan_area: str | None = None,
    banners: tuple[str, ...] = (),
) -> Path:
    """寫方案比較表。

    ★ `layer2_missing` 由呼叫端直接傳入，**不從 rows 推導**。初版綁在 `rows[0]`，
      當 Gate 前置過濾讓候選集為空時（ticket 06 之後會發生），警示會整個消失，
      而 CLAUDE.md 與 ticket 03 都寫「強制顯示」。
    """
    wb = Workbook()

    ws = wb.active
    ws.title = "方案比較"
    ws.append(["方案", "Gate 結論", "不通過項數", "未判定項數", "備註"])
    for c in ws[1]:
        c.font = Font(bold=True)

    for layout, ev in rows:
        status = ev.gate.status  # ★ 用三態結論，不用 passed
        undet = len(ev.gate.undetermined)
        failed = sum(1 for i in ev.gate.items if i.passed is False)
        ws.append(
            [
                layout.layout_id,
                status,
                failed,
                undet,
                "評分待 ticket 08" if ev.scores is None else "",
            ]
        )
        fill = {"不通過": _FAIL_FILL, "未完成判定": _UNDET_FILL}.get(status)
        if fill:
            ws.cell(row=ws.max_row, column=2).fill = fill

    # 警示置頂——spec 明列的強制顯示項，與 rows 是否為空脫鉤
    notices: list[str] = list(banners)
    if layer2_missing:
        plan = layer2_plan_area or "（計畫區未判定）"
        notices.insert(0, f"⚠ Layer 2 未建檔（{plan}）：Gate 結果僅供參考")
    if not rows:
        notices.append("⚠ 本次執行沒有任何候選方案")
    # 反序插入，讓最後的視覺順序與 notices 一致
    for text in reversed(notices):
        ws.insert_rows(1)
        cell = ws.cell(row=1, column=1, value=text)
        cell.fill = _WARN_FILL
        cell.font = Font(bold=True)
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=5)

    detail = wb.create_sheet("Gate 逐項")
    detail.append(
        ["方案", "條號", "檢核項目", "類型", "實際值", "門檻", "結果", "來源", "備註"]
    )
    for c in detail[1]:
        c.font = Font(bold=True)
    for layout, ev in rows:
        for it in ev.gate.items:
            result = {True: "通過", False: "不通過", None: "無法判定"}[it.passed]
            detail.append(
                [
                    layout.layout_id,
                    it.條號,
                    it.名稱,
                    it.類型,
                    round(it.actual, 6) if it.actual is not None else "",
                    it.threshold if it.threshold is not None else "",
                    result,
                    it.provenance,
                    it.note,
                ]
            )
            fill = {False: _FAIL_FILL, None: _UNDET_FILL}.get(it.passed)
            if fill:
                detail.cell(row=detail.max_row, column=7).fill = fill

    meta = wb.create_sheet("執行資訊")
    meta.append(["項目", "值"])
    meta["A1"].font = Font(bold=True)
    meta["B1"].font = Font(bold=True)
    meta.append(["申請變更總面積(㎡)", round(site_area_m2, 2)])
    meta.append(["判準來源", ruleset_desc])
    meta.append(["法源查核日期", 法源查核日期])
    meta.append(["方案數", len(rows)])
    # 可追溯性：spec User Story 13 要求每條判準標得出來源條號與查證日期。
    # 只寫法源名稱不夠——要寫得出「這個數字是用哪一個檔案、哪一版算的」。
    for i, src in enumerate(ruleset_sources, 1):
        meta.append([f"判準檔 {i}", src])
    if layer2_missing:
        meta.append(["⚠ Layer 2", f"未建檔（{layer2_plan_area or '計畫區未判定'}）"])
    for i, b in enumerate(banners, 1):
        meta.append([f"⚠ 警示 {i}", b])

    for sheet in (ws, detail, meta):
        for col in sheet.columns:
            letter = None
            width = 10
            for cell in col:
                if letter is None and hasattr(cell, "column_letter"):
                    letter = cell.column_letter
                if cell.value is not None:
                    width = max(width, min(60, len(str(cell.value)) + 2))
            if letter:
                sheet.column_dimensions[letter].width = width
                sheet.column_dimensions[letter].alignment = Alignment(vertical="top")

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
