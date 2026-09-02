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
from .reading import OSM_CAVEAT, ROAD_WIDTH_CAVEAT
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
            "門檻來源",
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
                    # ★ 取嚴留痕：只印「15.0」而不說原本全國值是 8.0，
                    #   審查者無從判斷這個門檻是誰要求的、也無從察覺
                    #   Layer 2 有沒有真的生效。
                    it.門檻來源,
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
    # ── 配置量化（06R2 新增）
    #
    # ★ 使用者 2026-09-01 問「街廓平均深度是幾公尺」，而產線**量得出來但沒有回報**
    #   ——06R 把街廓從「目標深度」改成「目標面積」，深度因此變成沒人管的衍生量。
    #   他會問它，就表示它是判斷配置好壞的指標，那它就該在交付物上。
    # ★ 深度**兩種定義都印**，並在表頭指向 params 的量測定義欄：
    #   「外接矩形短邊」與「面積÷長邊」在非矩形街廓上差 10~15 公尺，
    #   沒寫定義的數字會被當成同一件事比較。
    quant = wb.create_sheet("配置量化")
    quant.append(
        [
            "方案", "掃描組合", "道路方位基準",
            "基準格網方位(度)",
            "主次要道路對位基準格網佔長度比", "主次要道路加權偏離基準格網(度)",
            "道路面邊界對位基準格網佔長度比", "道路面邊界加權偏離基準格網(度)",
            "主次要道路正向佔長度比", "道路面邊界正向佔長度比", "主軸偏離正向(度)",
            "道路面邊界加權偏離正向(度)",
            "道路率", "道路面積(㎡)",
            "街廓數", "街廓平均面積(㎡)", "街廓面積最小(㎡)", "街廓面積最大(㎡)",
            "街廓深度平均(m)", "街廓深度中位(m)", "街廓深度最小(m)", "街廓深度最大(m)",
            "街廓深寬比平均", "街廓深寬比最小", "街廓深寬比最大",
            "街廓等效均勻深度平均(m)",
            "綠帶收邊排深度(m)", "收邊排深度全距(m)", "收邊排佔基地",
            "隔離綠帶佔基地", "隔離綠地佔義務側", "隔離道路段數",
            "公園綠地比例", "三十六點有效門檻", "三十六點門檻來源",
            "範圍內公設比例",
            "滯洪型式", "滯洪最遠距臨路段(m)",
            "出入口處數", "出入口各處接觸長度(m)", "出入口合計接觸長度(m)",
            "路口截角處數", "路口截角面積(㎡)",
            "道路層級最大寬度(m)", "有20m以上級", "寬度10m以上佔道路面積比",
            "警示",
        ]
    )
    for c in quant[1]:
        c.font = Font(bold=True)

    def _g(d: dict | None, k: str):
        return None if not isinstance(d, dict) else d.get(k)

    for layout, _ev in rows:
        q = layout.params
        dep, ar, eq = q.get("街廓深度_m"), q.get("街廓深寬比"), q.get("街廓等效均勻深度_m")
        rng = q.get("街廓面積區間_m2") or [None, None]
        u = q.get("綠帶收邊排_深度均勻性")
        warn = "；".join(
            str(v) for k, v in q.items()
            if isinstance(k, str) and k.startswith("⚠")
        )
        quant.append(
            [
                layout.layout_id, q.get("掃描組合"), q.get("道路方位基準"),
                q.get("基準格網方位_度"),
                q.get("主次要道路_對位基準格網佔長度比"),
                q.get("主次要道路_加權偏離基準格網_度"),
                q.get("道路邊界_對位基準格網佔長度比"),
                q.get("道路邊界_加權偏離基準格網_度"),
                q.get("主次要道路_正向佔長度比"), q.get("道路邊界_正向佔長度比"),
                q.get("主軸偏離正向_度"),
                q.get("道路邊界_加權偏離正向_度"),
                q.get("道路率"), q.get("道路面積_m2"),
                q.get("街廓數"), q.get("街廓平均面積_m2"), rng[0], rng[1],
                _g(dep, "平均"), _g(dep, "中位"), _g(dep, "最小"), _g(dep, "最大"),
                _g(ar, "平均"), _g(ar, "最小"), _g(ar, "最大"),
                _g(eq, "平均"),
                q.get("綠帶收邊排_深度_m"), _g(u, "全距_m"), q.get("綠帶收邊排_佔基地"),
                q.get("隔離綠帶_佔基地"), q.get("隔離手段_綠地佔義務側"),
                q.get("隔離手段_道路段數"),
                q.get("公園綠地廣場兒童遊樂場比例"),
                q.get("三十六點有效門檻"), q.get("三十六點有效門檻來源"),
                q.get("公設實際比例_範圍內"),
                q.get("滯洪型式"), q.get("滯洪池_最遠距臨路段_m"),
                q.get("出入口_處數"),
                "＋".join(f"{x:g}" for x in (q.get("出入口_各處接觸長度_m") or [])),
                q.get("出入口_接觸臨路段長度_m"),
                q.get("路口截角_處數"), q.get("路口截角_面積_m2"),
                q.get("道路層級_最大寬度_m"), q.get("道路層級_有20m以上級"),
                q.get("道路層級_寬度10m以上佔道路面積比"),
                warn[:400],
            ]
        )
    if rows:
        # ★ 量測定義一律隨數字交付：本表有四組「同名但不同量法」的欄位
        #   （街廓深度兩種定義、方位對「基準格網」與對「正向」兩種基準、
        #   隔離手段的綠地／道路兩種、道路層級的面積比分母），
        #   沒寫定義的數字會被當成同一件事比較。
        for 欄, 鍵 in (
            ("街廓深度量測定義", "街廓深度量測定義"),
            ("道路方位基準依據", "道路方位基準_依據"),
            ("隔離手段依據", "隔離手段_依據"),
            ("道路層級量測定義", "道路層級_量測定義"),
            ("出入口處數 provenance", "出入口_處數provenance"),
            ("路口截角依據", "路口截角_依據"),
        ):
            定義 = rows[0][0].params.get(鍵)
            if 定義:
                quant.append([])
                quant.append([欄, str(定義)])
                quant.cell(row=quant.max_row, column=1).font = Font(bold=True)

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


# ==================================================================== ticket 04b


def _write_reading_section(doc, context: Context) -> None:
    """基地分析報告的「二、基地周邊條件判讀（決定性事實）」節。

    ★ 這一節不是把資料再列一遍，而是把**判讀結論**寫出來：出入口只能開在哪、
      各多寬、排水往哪、哪一側是義務側、既有街道從哪接進來、藍綠帶在哪。
      使用者對初版的判定是「你沒有先去理解周邊的環境及都市計畫」——報告要看得出
      產線的理解，才可能在動筆之前被糾正。

    ★ 未判讀（`reading is None`）與「判讀後查無」必須寫成不同的話。前者是本次
      少做了一件事，後者是事實。寫成同一句，讀者無從分辨。
    """
    doc.add_heading("二、基地周邊條件判讀（決定性事實）", level=1)
    reading = context.reading
    if reading is None:
        p = doc.add_paragraph()
        r = p.add_run(
            "⚠ 本次執行**未進行**周邊條件判讀（判讀需資料層圖資；"
            "`--skip-path-check` 或直接呼叫 build_context 時不執行）。"
            "本節空白**不代表**周邊查無計畫道路、渠道或綠道，"
            "且審議規範十三點（連接部分寬度）與十四點（聯外道路寬度）因此無量值。"
        )
        r.bold = True
        return

    # ── 出入口
    doc.add_heading("（一）主要出入口面與聯外道路（十四點）", level=2)
    if reading.primary_access is not None:
        pa = reading.primary_access
        p = doc.add_paragraph()
        p.add_run(
            f"主要出入口只能開設於**臨計畫道路**之邊界段：{pa.compass}側 "
            f"{pa.length_m:,.1f} 公尺（佔邊界周長 {pa.perimeter_share:.1%}）"
        ).bold = True
        if pa.road_width_m is not None:
            p.add_run(f"，該處計畫道路**劃設寬度** {pa.road_width_m:.1f} 公尺")
            if pa.road_width_min_m is not None:
                p.add_run(
                    f"（取樣 {pa.segment_count} 段，最小 {pa.road_width_min_m:.1f}／"
                    f"最大 {pa.road_width_max_m:.1f} 公尺）"
                )
        p.add_run("。")
        others = [f for f in reading.access_frontages if f is not reading.primary_access]
        if others:
            doc.add_paragraph(
                "其餘臨計畫道路段："
                + "、".join(
                    f"{f.compass}側 {f.length_m:,.1f} m"
                    + (f"（路寬 {f.road_width_m:.1f} m）" if f.road_width_m else "")
                    for f in others
                ),
                style="List Bullet",
            )
        note = doc.add_paragraph()
        note.add_run(ROAD_WIDTH_CAVEAT).italic = True
        doc.add_paragraph(
            "★ 本規範十四點只要求「臨接或設置 8 公尺以上聯外道路」且有足夠容量，"
            "**不要求二條獨立聯外道路**——「二條、其一 ≥8 公尺」是**非都市土地**"
            "開發審議作業規範總編第 26 點的要求，兩者不可互引。"
            "袋狀路網因此合法，但二十五點消防救災路線與袋狀端點迴車空間屬人工確認項。",
            style="List Bullet",
        )
    else:
        p = doc.add_paragraph()
        r = p.add_run(
            "⚠⚠ 基地**無**臨計畫道路之邊界段。依審議規範十四點，非計畫道路之邊界"
            "（農業區、既有社區內部、渠道）不得作為法定聯外依據，且不得以「現況有路可通」"
            "替代（現況農路或社區巷弄不是計畫道路）——本案型於此圖資下無法成立。"
            "本產線不在此硬錯（本機分區 shp 為 2019 粗版，細長道路會判錯，"
            "以圖資缺漏觸發硬錯屬假性硬錯），十四點回「未完成判定」。"
        )
        r.bold = True

    # ── 連接部分寬度
    doc.add_heading("（二）形狀連接部分最小寬度（十三點）", level=2)
    if reading.connection_width_m is not None:
        doc.add_paragraph(
            f"連接部分寬度：{reading.connection_width_m:,.1f} 公尺（全國門檻 ≥30 公尺）。"
        )
        cb = doc.add_paragraph()
        cb.add_run("量測依據：" + reading.connection_width_basis).italic = True
        doc.add_paragraph(
            "★ 地方指導原則可能遠嚴於全國門檻（例：善化都市計畫農業區變更指導原則"
            "為聯外道路 15 公尺、連接部分 100 公尺）。此類地方版門檻屬 Layer 2，"
            "查不到 pcode、不在全國法規資料庫，只能洽當地都發局或由使用者提供。",
            style="List Bullet",
        )
    else:
        doc.add_paragraph("連接部分寬度：量測失敗，須人工判讀。").bold = True

    # ── 排水
    doc.add_heading("（三）排水出口與滯洪設施配置側", level=2)
    if reading.drainage_outlet_compass:
        p = doc.add_paragraph()
        p.add_run(
            f"排水出口／滯洪設施應配置於**{reading.drainage_outlet_compass}**側。"
        ).bold = True
    ob = doc.add_paragraph()
    ob.add_run(reading.drainage_outlet_basis).italic = True

    irrig = [c for c in reading.channels if c.kind == "灌溉渠道"]
    drain = [c for c in reading.channels if c.kind == "排水渠道"]
    doc.add_paragraph(
        "★ **灌溉渠道與排水渠道分列**，兩者法規意義不同，不得併稱「溝渠」：",
        style="List Bullet",
    )
    if irrig:
        doc.add_paragraph(
            f"灌溉渠道 {len(irrig)} 條，最近者「{irrig[0].name}」"
            f"（{irrig[0].channel_class}）位於{irrig[0].compass}側 "
            f"{irrig[0].distance_m:.1f} 公尺。"
            "依判讀規則不得作為開發區排水之受納水體；二十二點另要求原有水路、農路功能"
            "應儘量維持，大會意見要求補充現況農水路走向及開發後影響與減緩措施。",
            style="List Bullet",
        )
    else:
        doc.add_paragraph("搜尋範圍內查無灌溉渠道。", style="List Bullet")
    if drain:
        doc.add_paragraph(
            f"排水渠道 {len(drain)} 條，最近者「{drain[0].name}」"
            f"（{drain[0].channel_class}）位於{drain[0].compass}側 "
            f"{drain[0].distance_m:.1f} 公尺。"
            "縱使鄰近，若須跨越農地到達，涉搭排同意與用地取得，非可行路徑——"
            "**不得**逕以「鄰既有排水路側」決定滯洪設施位置。",
            style="List Bullet",
        )
    else:
        doc.add_paragraph("搜尋範圍內查無排水渠道。", style="List Bullet")

    # ── 隔離綠帶
    doc.add_heading("（四）隔離綠帶義務側（二十六點）", level=2)
    if reading.greenbelt_frontages:
        share = (
            reading.greenbelt_length_m / reading.boundary_length_m
            if reading.boundary_length_m else 0.0
        )
        p = doc.add_paragraph()
        p.add_run(
            f"毗鄰農業區之邊界段共 {reading.greenbelt_length_m:,.1f} 公尺"
            f"（佔邊界周長 {share:.1%}）："
            + "、".join(
                f"{f.compass}側 {f.length_m:,.1f} m" for f in reading.greenbelt_frontages
            )
            + "。"
        ).bold = True
        doc.add_paragraph(
            f"以 10 公尺寬計，隔離綠帶面積 {reading.greenbelt_area_m2:,.1f} ㎡"
            + (
                f"＝基地 {reading.greenbelt_share_of_site:.2%}"
                if reading.greenbelt_share_of_site is not None else ""
            )
            + "。隔離綠帶編為「綠地」用地者計入三十六點（公園、綠地、廣場、兒童遊樂場 "
            "≥10%）之分子；未編定者僅為退縮空間，三十六點須另尋面積。",
            style="List Bullet",
        )
    else:
        doc.add_paragraph("基地無毗鄰農業區之邊界段，二十六點隔離綠帶義務側為 0。")
    if reading.greenbelt_exempt_frontages:
        doc.add_paragraph(
            "二十六點但書候選（面臨具隔離功能之公共水域或永久性公共綠地空地）："
            + "、".join(
                f"{f.compass}側{f.zone} {f.length_m:,.1f} m"
                for f in reading.greenbelt_exempt_frontages
            )
            + "。★ 但書之**認定**須人工確認該綠地／水域是否具隔離功能且為永久性，"
            "產線不得代為豁免。",
            style="List Bullet",
        )

    # ── 逐段介面
    doc.add_heading("（五）基地邊界逐段介面", level=2)
    if reading.frontages:
        table = doc.add_table(rows=1, cols=6)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        for i, h in enumerate(
            ["方位", "介面類別", "分區", "長度(公尺)", "佔周長", "該處路寬(公尺)"]
        ):
            hdr[i].text = h
        for f in sorted(reading.frontages, key=lambda x: -x.length_m):
            row = table.add_row().cells
            row[0].text = f.compass
            row[1].text = f.kind
            row[2].text = f.zone or "（未標註）"
            row[3].text = f"{f.length_m:,.1f}"
            row[4].text = f"{f.perimeter_share:.1%}"
            if f.road_width_m is None:
                row[5].text = "—"
            else:
                row[5].text = f"{f.road_width_m:.1f}" + (
                    "（⚠ 取樣離散，降為初判）" if f.road_width_dispersed else ""
                )
        cav = doc.add_paragraph()
        cav.add_run(
            "★ 方位由**幾何位置**判定（該段中點群重心相對基地重心的方位角），"
            "不是外法向的算術平均——後者在不規則邊界上會落在扇形外"
            "（實測踩過：西側的路段被算成「外法向 159°（南南東）」）。"
            "★ 長度為逐段弦長之和，合計會略小於真實周長（善化案為 98.1%）。"
        ).italic = True
    else:
        doc.add_paragraph("未取得邊界介面判讀（見本節末備註）。")

    # ── 既有街道端頭與藍綠帶
    doc.add_heading("（六）既有街道端頭與藍綠帶串聯對象（二十七點）", level=2)
    if reading.street_ends:
        for e in reading.street_ends:
            doc.add_paragraph(
                f"{e.compass}側 {e.distance_m:.1f} 公尺外有計畫道路端頭"
                f"（來源：{e.source}），為道路系統延伸接入之候選點。",
                style="List Bullet",
            )
    else:
        doc.add_paragraph("搜尋範圍內查無計畫道路端頭。", style="List Bullet")

    if reading.greenways:
        seen = set()
        for w in reading.greenways:
            if w.name in seen:
                continue
            seen.add(w.name)
            doc.add_paragraph(
                f"綠道／自行車道「{w.name}」位於{w.compass}側 {w.distance_m:.1f} 公尺"
                f"（OSM highway={w.highway}）——藍綠帶串聯對象。",
                style="List Bullet",
            )
    elif reading.osm_ways:
        doc.add_paragraph(
            "OSM 範圍內查無自行車道／綠道（highway=cycleway）。", style="List Bullet"
        )

    named = [w for w in reading.osm_ways if w.name != "無名"]
    if named:
        doc.add_paragraph(
            f"OSM 現況街道（{reading.osm_status}）：共 {len(reading.osm_ways)} 條 highway、"
            f"{len(named)} 條具名稱。最近者："
            + "、".join(
                f"{w.name}（{w.highway}"
                + (f"，ref={w.ref}" if w.ref else "")
                + f"，{w.compass}側 {w.distance_m:.1f} m）"
                for w in named[:6]
            )
            + "。",
            style="List Bullet",
        )
        oc = doc.add_paragraph()
        oc.add_run(
            OSM_CAVEAT
            + " 本機「市區道路（路街／巷弄）」圖層在部分地區為 0 筆"
            "（善化一帶實測即是），**不可**據以判定「無既有街道」——"
            "這是接 OSM 的直接理由。"
        ).italic = True

    # ── 判讀備註與降級
    doc.add_heading("（七）判讀備註與本次降級紀錄", level=2)
    if reading.degradations:
        p = doc.add_paragraph()
        p.add_run("⚠ 本次判讀降級（少做了下列項目，**不得**視為「周邊查無」）：").bold = True
        for dg in reading.degradations:
            doc.add_paragraph(dg, style="List Bullet")
    else:
        doc.add_paragraph("本次判讀無降級項目。")
    for n in reading.notes:
        doc.add_paragraph(n, style="List Bullet")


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

    _write_reading_section(doc, context)

    doc.add_heading("三、周邊都市計畫分區組成與距離", level=1)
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

    doc.add_heading("四、聯外道路檢核（粗篩；法定量值見「二、判讀」）", level=1)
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

    doc.add_heading("五、既有紋理錨點", level=1)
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

    doc.add_heading("六、坡度與口徑聲明", level=1)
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

    doc.add_heading("七、待人工確認清單", level=1)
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
