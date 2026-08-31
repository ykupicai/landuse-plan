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

from .context import SLOPE_DEM_CAVEAT, SLOPE_METHOD_CAVEAT
from .seams import Context, Evaluation, Layout, ManualItem, Site

def _fmt_actual(actual: float | None, threshold: float | None) -> str:
    """把實際值格式化到「足以解釋判定結果」的精度。

    ★ 實測踩過的顯示缺陷：善化案代用地實際 0.049999982、門檻 0.05，判不通過是
      **正確的**（短少 0.0015 ㎡），但表上 `round(x, 6)` 把它印成 0.05，於是欄位
      讀起來是「實際 0.05、門檻 0.05、不通過」——任何人看到都會以為工具壞了，
      然後去查一個沒壞的東西。判定正確但無法解釋，實務上跟判錯一樣糟。

    做法：從 6 位開始加位數，直到印出來的值與門檻**看得出差別**（上限 15 位，
    浮點有效位數上限）。兩者真的相等時就停在 6 位。
    """
    if actual is None:
        return ""
    if threshold is None:
        return f"{round(actual, 6):g}"
    for digits in range(6, 16):
        a = f"{actual:.{digits}f}".rstrip("0").rstrip(".")
        t = f"{threshold:.{digits}f}".rstrip("0").rstrip(".")
        if a != t or actual == threshold:
            return a
    return f"{actual:.15f}"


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
    manual_items: tuple[ManualItem, ...] = (),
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
    # ★「條文備註」與「查證」兩欄是 code-review S-5 補的，不是裝飾。判準檔的備註裡
    #   裝的正是防誤讀警語——十四點「寬度過關不等於本點過關」、三十四點代用地 5%
    #   及於工業區屬逐字解讀、二十六點 setback_m 的取值語意。少了這兩欄，規劃人員
    #   在表上只看得到「三十四 代用地 0.04 ≥0.05 不通過」，看不出這是一個有爭議的
    #   解讀，答詢時也就提不出來。
    detail.append(
        [
            "方案",
            "條號",
            "檢核項目",
            "類型",
            "實際值",
            "門檻",
            "結果",
            "來源",
            "備註",
            "條文備註",
            "查證",
        ]
    )
    for c in detail[1]:
        c.font = Font(bold=True)
    for layout, ev in rows:
        for it in ev.gate.items:
            # ★「不適用」不可印成「無法判定」：前者是條文不規範此種案件（永遠不會有
            #   答案），後者是還沒量到（補上資料就會有答案）。印成同一個詞，使用者
            #   會去追一個不存在的缺口，或反過來把真正的缺口當成雜訊。
            result = (
                "不適用"
                if not it.適用
                else {True: "通過", False: "不通過", None: "無法判定"}[it.passed]
            )
            detail.append(
                [
                    layout.layout_id,
                    it.條號,
                    it.名稱,
                    it.類型,
                    _fmt_actual(it.actual, it.threshold),
                    it.threshold if it.threshold is not None else "",
                    result,
                    it.provenance,
                    it.note,
                    it.條文備註,
                    it.查證,
                ]
            )
            fill = None if not it.適用 else {False: _FAIL_FILL, None: _UNDET_FILL}.get(it.passed)
            if fill:
                detail.cell(row=detail.max_row, column=7).fill = fill

    # ── 待人工確認清單（不可計算條文）
    #
    # ★ 這張表存在的理由，就是讓這些條文**不被寫進 Gate 逐項表**。
    #   程序要件與論述要求沒有可比較的量值，塞進 Gate 只會永遠顯示「無法判定」；
    #   使用者很快會學會忽略那個顏色，真正未量測的可計算條文就跟著被忽略。
    todo = wb.create_sheet("待人工確認")
    todo.append(["條號", "項目", "級別", "為什麼不可計算／注意事項", "來源", "查證"])
    for c in todo[1]:
        c.font = Font(bold=True)
    todo.insert_rows(1)
    head = todo.cell(
        row=1,
        column=1,
        value=(
            "⚠ 下列條文**未經檢核**，產線無法計算，須由規劃人員逐項確認。"
            "它們不出現在「Gate 逐項」表，正是為了不讓人誤以為檢核過了。"
        ),
    )
    head.fill = _WARN_FILL
    head.font = Font(bold=True)
    todo.merge_cells(start_row=1, start_column=1, end_row=1, end_column=6)
    # ★ 與 layer2_missing 同理由（S-8）：清單由呼叫端直傳，**不從 rows 推導**。
    #   候選集為空時（ticket 06 之後 Gate 前置過濾會發生），待人工確認清單不得消失。
    for m in manual_items:
        todo.append([m.條號, m.名稱, m.級別, m.理由, m.provenance, m.查證])
    if not manual_items:
        todo.append(["", "（未載入待人工確認清單——請確認判準檔是否完整）", "", "", "", ""])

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
    meta.append(["待人工確認項數", len(manual_items)])
    for i, b in enumerate(banners, 1):
        meta.append([f"⚠ 警示 {i}", b])

    for sheet in (ws, detail, todo, meta):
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

    ★ 坡度段落**必須逐字**載明兩個口徑（`context.SLOPE_METHOD_CAVEAT` /
    `SLOPE_DEM_CAVEAT`，本函式直接 import 沿用，不得另外硬寫一份重複字串——
    兩份各自維護會在其中一邊修改時悄悄漂移而不自知，見 2026-08-31
    code-review S19）：條文用坵塊法、本產線是 DEM 網格坡度的替代算法，以及
    DEM 為 20 公尺網格且早於 2010——不論坡度是否量得到都要寫，量不到時改寫
    「需人工確認、預設走平地分支」，不得省略警語。

    ★ 每列分區組成／道路檢核都標示「資料來源」（2026-08-31 code-review 修正）：
    道路資料一律來自本機都市計畫分區 shp，不依賴縣市圖台——臺南／臺北等縣市
    圖台服務是逐宗地分區層，計畫道路不是宗地，對「道」類分區結構性零覆蓋；
    若不標明來源，讀者會誤以為道路檢核也採用了圖台的現行版精度。
    """
    doc = Document()
    doc.add_heading("基地分析報告", level=0)

    doc.add_heading("一、對位結果", level=1)
    p = doc.add_paragraph()
    p.add_run(f"基地來源：{site.source}\n")
    p.add_run(f"基地面積：{site.area_m2:,.2f} ㎡（座標系 {site.crs}）\n")
    p.add_run(f"都市計畫區：{context.plan_area or '未能判定，需人工確認'}\n")
    p.add_run("計畫案號：本產線不提供可靠來源，請人工查證（見六、待人工確認清單）\n")
    p.add_run(f"分區判讀資料來源：{context.zone_source}　（道路資料另見「三、聯外道路檢核」，一律不依賴縣市圖台）")
    if context.zone_source.startswith("本機shp"):
        r = p.add_run("　⚠ 分區組成本次採 2019 舊版、粗版本機圖資，精度不足，"
                       "涉及幾何門檻之判定請以縣市都發局正式圖資或實測覆核，不得逕行採信。")
        r.bold = True

    # 用「資料來源」欄位（"（道路，不依賴縣市圖台..." 是 `_LOCAL_ROAD_SOURCE` 的
    # 固定文字片段）分辨道路列，不用「有沒有寬度估計」——道路可能距基地較遠、
    # 未達緊鄰門檻而沒有寬度估計，但仍是道路列，不該被漏進一般分區組成表。
    def _is_road_row(z: dict) -> bool:
        return "道路" in str(z.get("資料來源", ""))

    doc.add_heading("二、周邊都市計畫分區組成與距離", level=1)
    general_rows = [z for z in context.neighbor_zones if not _is_road_row(z)]
    if general_rows:
        table = doc.add_table(rows=1, cols=5)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        for i, h in enumerate(["分區", "筆數", "總面積(㎡)", "最近距離(公尺)", "資料來源"]):
            hdr[i].text = h
        for z in general_rows:
            row = table.add_row().cells
            row[0].text = str(z.get("分區", ""))
            row[1].text = str(z.get("筆數", ""))
            row[2].text = f"{z.get('面積_m2', 0):,.1f}"
            row[3].text = f"{z.get('最近距離_m', 0):,.1f}"
            row[4].text = str(z.get("資料來源", ""))
    else:
        doc.add_paragraph("查無周邊都市計畫分區資料。")

    doc.add_heading("三、聯外道路檢核（含連接部分寬度）", level=1)
    road_rows = [z for z in context.neighbor_zones if _is_road_row(z)]
    road_source = road_rows[0].get("資料來源", "本機都市計畫分區shp") if road_rows else "本機都市計畫分區shp"
    p3 = doc.add_paragraph()
    r3 = p3.add_run(
        f"道路資料來源：{road_source}。"
        "（縣市圖台服務為逐宗地分區層，計畫道路不是宗地，實測對「道」類分區為零覆蓋，"
        "故道路資料一律不依賴縣市圖台）"
    )
    r3.italic = True
    if road_rows:
        for z in road_rows:
            if "臨接寬度概估_m" in z:
                doc.add_paragraph(
                    f"「{z['分區']}」與基地相鄰（距離 {z['最近距離_m']:.1f} 公尺），"
                    f"緊鄰段落寬度概估約 {z['臨接寬度概估_m']:.1f} 公尺。",
                    style="List Bullet",
                )
            elif "寬度需人工量測" in z:
                doc.add_paragraph(
                    f"「{z['分區']}」與基地相鄰（距離 {z['最近距離_m']:.1f} 公尺），"
                    "緊鄰段落幾何複雜（轉角／長寬比不足），寬度需人工量測，不提供估計數字。",
                    style="List Bullet",
                )
            else:
                doc.add_paragraph(
                    f"「{z['分區']}」距基地 {z['最近距離_m']:.1f} 公尺（未達緊鄰門檻，"
                    "不提供寬度估計）。",
                    style="List Bullet",
                )
        note = doc.add_paragraph()
        r = note.add_run(
            "⚠ 寬度為緊鄰段落的最小旋轉外接矩形短邊，僅在該段落近似單一凸矩形、"
            "長寬比夠大時才提供數字；轉角地形（L 形交岔口）或長寬比不足一律回報"
            "「需人工量測」而非給一個可能失真的數字（曾實測轉角地形用舊估計法高估"
            "達 13.5 倍）。僅供初步檢核，不得作為審議規範十三點「連接部分最小寬度」"
            "或個案加碼「連接計畫道路寬度」等法定門檻的精確依據；精確寬度須以圖台"
            "正式圖資或實測地形圖為準。"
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
    # ★ 直接沿用 context.py 的常數，不在這裡另寫一份重複字串（S19：兩份各自
    #   維護會在其中一邊修改時悄悄漂移，而測試若各自對兩份逐字斷言就測不出來）。
    caveat1 = doc.add_paragraph()
    caveat1.add_run(SLOPE_METHOD_CAVEAT + "。")
    caveat2 = doc.add_paragraph()
    caveat2.add_run(SLOPE_DEM_CAVEAT + "。")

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
