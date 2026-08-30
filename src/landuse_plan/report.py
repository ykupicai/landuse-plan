# -*- coding: utf-8 -*-
"""方案比較表輸出，以及（ticket 04）基地分析報告輸出。

ticket 01 只出 Gate 逐項結果與面積統計。三維度分數與排序由 **ticket 08** 補，
方案間差異度警報由 **ticket 09** 補。

★ Layer 2 缺檔警示必須出現在表上，不能只寫在 log——使用者看的是表，不是終端機。
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from docx import Document
from docx.shared import Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from .seams import Context, Evaluation, Layout, Site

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


# ==================================================================== ticket 04


def write_site_analysis(path: Path, site: Site, context: Context) -> Path:
    """基地分析報告.docx —— 對位結果、周邊分區組成、聯外道路檢核（含連接部分
    寬度）、既有紋理錨點、坡度與口徑聲明、待人工確認清單。

    ★ 坡度段落**必須逐字**載明兩個口徑（見 `context.SLOPE_METHOD_CAVEAT` /
    `SLOPE_DEM_CAVEAT`）：條文用坵塊法、本產線是 DEM 網格坡度的替代算法，
    以及 DEM 為 20 公尺網格且早於 2010——不論坡度是否量得到都要寫，量不到時
    改寫「需人工確認、預設走平地分支」，不得省略警語。
    """
    doc = Document()
    doc.add_heading("基地分析報告", level=0)

    doc.add_heading("一、對位結果", level=1)
    p = doc.add_paragraph()
    p.add_run(f"基地來源：{site.source}\n")
    p.add_run(f"基地面積：{site.area_m2:,.2f} ㎡（座標系 {site.crs}）\n")
    p.add_run(f"都市計畫區：{context.plan_area or '未能判定，需人工確認'}\n")
    p.add_run(f"計畫案號：{context.plan_no or '未能判定，需人工確認'}\n")
    p.add_run(f"周邊分區資料來源：{context.zone_source}")
    if context.zone_source.startswith("本機shp"):
        r = p.add_run("　⚠ 本次採 2019 舊版、粗版本機圖資，截角與細長道路精度不足，"
                       "涉及幾何門檻（如連接部分寬度≥30公尺）之判定請以縣市都發局正式圖資或"
                       "實測覆核，不得逕行採信。")
        r.bold = True

    doc.add_heading("二、周邊都市計畫分區組成與距離", level=1)
    if context.neighbor_zones:
        table = doc.add_table(rows=1, cols=4)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        for i, h in enumerate(["分區", "筆數", "總面積(㎡)", "最近距離(公尺)"]):
            hdr[i].text = h
        for z in context.neighbor_zones:
            row = table.add_row().cells
            row[0].text = str(z.get("分區", ""))
            row[1].text = str(z.get("筆數", ""))
            row[2].text = f"{z.get('面積_m2', 0):,.1f}"
            row[3].text = f"{z.get('最近距離_m', 0):,.1f}"
    else:
        doc.add_paragraph("查無周邊都市計畫分區資料。")

    doc.add_heading("三、聯外道路檢核（含連接部分寬度）", level=1)
    road_zones = [z for z in context.neighbor_zones if "臨接寬度概估_m" in z]
    if road_zones:
        for z in road_zones:
            doc.add_paragraph(
                f"「{z['分區']}」與基地相鄰（距離 {z['最近距離_m']:.1f} 公尺），"
                f"緊鄰段落寬度概估約 {z['臨接寬度概估_m']:.1f} 公尺。",
                style="List Bullet",
            )
        note = doc.add_paragraph()
        r = note.add_run(
            "⚠ 寬度為「2×局部面積/局部周長」粗估（對狹長矩形近似成立），僅供初步檢核，"
            "不得作為審議規範十三點「連接部分最小寬度」等法定門檻的精確依據；"
            "精確寬度須以圖台正式圖資或實測地形圖為準。"
        )
        note.italic = True
    else:
        doc.add_paragraph("基地邊界 2 公尺範圍內未偵測到直接相鄰的道路用地分區，需人工現場確認臨路情形。")

    doc.add_heading("四、既有紋理錨點", level=1)
    if context.anchors:
        counts = Counter(a.kind for a in context.anchors)
        for kind, n in counts.items():
            doc.add_paragraph(f"{kind}：{n} 處", style="List Bullet")
        doc.add_paragraph(
            "以上錨點供 ticket 07 生成器錨定道路骨架與配置策略之硬約束依據；"
            "既有社區為鄰近住宅區／商業區分區之代理指標，非人口普查資料。"
        )
    else:
        doc.add_paragraph("查無既有紋理錨點（既有計畫道路／溝渠／既有社區）。")

    doc.add_heading("五、坡度與口徑聲明", level=1)
    if context.slope_pct is not None:
        doc.add_paragraph(f"平均坡度：{context.slope_pct:.1f}%（來源：{context.slope_source}）")
    else:
        p2 = doc.add_paragraph()
        r2 = p2.add_run("平均坡度：需人工確認——本次執行預設走平地分支。")
        r2.bold = True
    caveat1 = doc.add_paragraph()
    caveat1.add_run(
        "條文判定單位為坵塊圖平均坡度（坵塊法）；本產線為 DEM 網格坡度（Horn 演算法），"
        "屬業界通用替代法，不等同坵塊法、不得取代實測地形測量。"
    )
    caveat2 = doc.add_paragraph()
    caveat2.add_run(
        "DEM 為 20 公尺網格且資料早於 2010，近年整地開挖不會反映，小尺度陡坡會被平滑掉。"
    )

    doc.add_heading("六、待人工確認清單", level=1)
    if context.notes:
        for n in context.notes:
            doc.add_paragraph(n, style="List Bullet")
    else:
        doc.add_paragraph("無。")

    for para in doc.paragraphs:
        for run in para.runs:
            run.font.size = run.font.size or Pt(11)

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path
