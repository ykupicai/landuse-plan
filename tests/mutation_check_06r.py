# -*- coding: utf-8 -*-
"""ticket 06R 的**反轉測試（mutation）檢查器**——把機制改壞，確認測試會紅。

CLAUDE.md 五之一節的追加規則 3：「反轉檢查要用程式跑，不是用腦補。」這支腳本就是
那條規則的執行體。ticket 04b 用它抓到 **7 條**自己寫的守不到東西的斷言——而那 7 條
在寫的當下作者都「想過反轉會紅」。腦補的命中率不夠。

本票的動機更直接：初版 06 的三個自陳修好的無聲錯誤（累計目標、份額重分配、
細絲侵蝕），突變測試證明**全部改回去 104 條測試依然全綠**。
「我補了護欄」若沒有能紅的測試，等於沒補。

用法（worktree 根目錄）：

    python -X utf8 tests/mutation_check_06r.py            # 全部
    python -X utf8 tests/mutation_check_06r.py 12 13 14   # 只跑指定編號

每個 case ＝（說明、檔案、要被替換的原字串、替換成什麼、該測試）。腳本會逐個
套用突變 → 只跑那一條測試 → **在 finally 裡還原原檔**。全部突變都必須讓對應測試
變紅（RED）；出現 GREEN 就是那條測試守不到它宣稱要守的東西。

⚠ 本腳本**會暫時改寫 `src/landuse_plan/` 與 `config/rules/` 下的檔案**。
  還原寫在 `finally` 裡，正常中斷（Ctrl-C）也會還原；但若程序被強殺，
  請先 `git status` 確認沒有殘留。
⚠ 定位字串命中次數不是 1 時會印 SKIP 並計為失敗——那代表原始碼已改動，
  該 case 的定位需要跟著更新（不是可以忽略的雜訊）。

★ 本檔刻意**不叫** `test_*.py`：它不是測試，pytest 不會收集它。
"""
from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "landuse_plan"
RULES = ROOT / "config" / "rules" / "公設配置策略.yaml"
RULES_IND = ROOT / "config" / "rules" / "臺南規劃參數_歸納.yaml"
T = "tests/test_generate_06r.py::"
G = "tests/test_generate_subdivision.py::"
L2 = "tests/test_layer2_06r3.py::"
T3 = "tests/test_generate_06r3.py::"

CASES = [

    # ── ① 無有效臨路段必須硬錯（與判讀層刻意不同的那一道門檻）
    ("生成器不硬錯，改成靜默略過出入口", SRC / "generate.py",
     "    raise AccessRequiredError(\n        \"生成器硬錯：無有效臨路段，無從配置路網。\\n\"",
     "    raise GenerationError(\n        \"生成器硬錯：無有效臨路段，無從配置路網。\\n\"",
     T + "test_未判讀即生成必須硬錯"),
    ("硬錯訊息不指出法源與規則檔", SRC / "generate.py",
     "        \"  依據：`config/rules/基地判讀規則.yaml`「出入口」（法條級，審議規範十四點）\"",
     "        \"  依據：（略）\"",
     T + "test_未判讀即生成必須硬錯"),
    ("判讀已執行與未判讀的原因不分開", SRC / "generate.py",
     '        why = "判讀已執行，但**查無臨計畫道路之邊界段**"',
     '        why = "本次未進行基地周邊條件判讀"',
     T + "test_判讀已執行但查無臨路段仍須硬錯"),
    ("臨路段過短也接受", SRC / "generate.py",
     "        if line is not None and line.length >= MIN_ENTRANCE_M:\n            note = \"\"",
     "        if line is not None:\n            note = \"\"",
     T + "test_臨路段過短視為無有效臨路段"),
    ("宣告假設出入口不留痕（params 不標記）", SRC / "generate.py",
     '        "出入口_為宣告假設": access.assumed,',
     '        "出入口_為宣告假設": False,',
     T + "test_宣告假設出入口必須全程留痕且標明不得送審"),
    ("宣告假設出入口不警示輸出不得送審", SRC / "generate.py",
     '            "★★ 本次以**宣告的假設出入口**生成（非判讀量得）：輸出不得用於送審。"',
     '            "本次以宣告的出入口生成。"',
     T + "test_宣告假設出入口必須全程留痕且標明不得送審"),

    # ── ② 隔離綠帶（法條級，二十六點）
    ("綠帶義務側擴大到既有社區（義務算大）", SRC / "generate.py",
     "    for f in reading.greenbelt_frontages:\n        if f.boundary is None:",
     "    for f in list(reading.greenbelt_frontages) + [\n"
     "        x for x in reading.frontages if x.kind == '既有社區'\n"
     "    ]:\n        if f.boundary is None:",
     T + "test_隔離綠帶只在毗鄰農業區之邊界_不是全周界"),
    ("綠帶寬度改成 5 公尺（法定下限的一半）", RULES,
     "  隔離綠帶寬度_m: 10.0", "  隔離綠帶寬度_m: 5.0",
     T + "test_隔離綠帶沿農業區介面且逐段內向寬度不小於十公尺"),
    ("拿掉綠帶寬度的法定下限檢查", SRC / "siting.py",
     "    if gb_w < LEGAL_GREENBELT_MIN_WIDTH_M:", "    if False:",
     T + "test_隔離綠帶寬度低於法定下限必須硬錯"),
    ("綠帶不逐段量內向寬度（只回 None）", SRC / "generate.py",
     "        min_inward_width_m=round(min(widths), 2) if widths else None,",
     "        min_inward_width_m=None,",
     T + "test_隔離綠帶沿農業區介面且逐段內向寬度不小於十公尺"),
    ("綠帶未覆蓋的抽樣點不計數", SRC / "generate.py",
     "            if seg is None or seg.length < 1e-6:\n                uncovered += 1",
     "            if seg is None or seg.length < 1e-6:\n                pass",
     T + "test_綠帶未覆蓋的義務側段落必須計數並留痕"),
    ("綠帶套用最小街廓寬度（法定義務被工程門檻吃掉）", SRC / "generate.py",
     "        (keep if p.area >= min_area else dropped).append(p)",
     "        (keep if p.area >= min_area and has_min_width(p, 12.0) else dropped).append(p)",
     T + "test_隔離綠帶不得套用最小街廓寬度而被剔除"),
    ("綠帶不編為綠地，改編為道路", SRC / "generate.py",
     '        parcels.append(Parcel(use="綠地", geom=g, area_m2=g.area))',
     '        parcels.append(Parcel(use="道路用地", geom=g, area_m2=g.area))',
     T + "test_隔離綠帶編為綠地並計入三十六點分子"),
    ("判讀缺邊界線幾何時靜默不留痕", SRC / "generate.py",
     '            notes=("⚠ 隔離綠帶義務側缺邊界線幾何，未劃設。請重跑判讀（勿沿用舊 checkpoint）。",),',
     "            notes=(),",
     T + "test_判讀缺邊界線幾何時不得靜默不劃綠帶"),

    # ── 弦 → 弧（本票踩過的第一個量法錯誤）
    ("出入口沿用判讀的弦線，不換成真實弧線", SRC / "generate.py",
     "        arc = ring_arc_of(site.geom, f.boundary)\n"
     "        line = _longest_line(arc if arc is not None else f.boundary)",
     "        arc = None\n        line = _longest_line(f.boundary)",
     T + "test_以弦線量出入口會低估至法定下限以下"),
    ("弧線重建把 substring 換成弦（等於不重建）", SRC / "generate.py",
     "                if b >= a:\n                    seg = substring(ring, a, b)",
     "                if b >= a:\n                    seg = LineString([ring.interpolate(a), ring.interpolate(b)])",
     T + "test_判讀的弦線必須換成基地邊界的真實弧線"),
    ("綠帶沿用弦線劃帶（法定面積系統性少算）", SRC / "generate.py",
     "        arc = ring_arc_of(site_geom, f.boundary)\n        src = arc if arc is not None else f.boundary",
     "        src = f.boundary",
     T + "test_隔離綠帶沿弧線劃設_用弦線會少算法定面積"),

    # ── 探針（本票踩過的第二個量法錯誤：幻影臨路）
    ('交付的出入口接觸長度直接取交集（把公分級細絲算成接觸）', SRC / "generate.py",
     '    _ent = access.line.intersection(road_probe(road_final))',
     '    _ent = access.line.intersection(road_final)',
     T + "test_出入口與主要道路連通至臨路段"),
    ("臨路探針關掉侵蝕（幻影臨路）", SRC / "subdivide.py",
     "    cleaned = road.buffer(-trace_m)", "    cleaned = road.buffer(-0.0)",
     G + "test_關掉侵蝕就會量出幻影臨路"),
    ("臨路探針關掉外脹（偽陰性）", SRC / "subdivide.py",
     "    return cleaned.buffer(trace_m + probe_m)", "    return cleaned.buffer(trace_m)",
     G + "test_探針必須外脹出探測距離"),

    # ── ③ 路網：層級、連通性、剪枝後只剩主軸
    ('剪枝後只剩主軸也放行（★ 本票實測抓到的無聲退化）', SRC / "generate.py",
     '    if not _has_rib(axes):',
     '    if False:',
     T + "test_剪枝後只剩主軸必須淘汰_一條路不是路網"),
    ("路網無交叉的診斷誤指為凹形", SRC / "generate.py",
     '            "路網無交叉（剪枝後只剩主軸，沒有任何次要道路分支）："',
     '            "道路網不連通（凹形基地使部分軸線落空）："',
     T + "test_剪枝後只剩主軸必須淘汰_一條路不是路網"),
    ("層級面積改成各層 buffer 面積相加（交叉口重複計入）", SRC / "subdivide.py",
     "            if claimed is not None and not claimed.is_empty:\n                g = g.difference(claimed)",
     "            if False:\n                g = g.difference(claimed)",
     G + "test_層級面積之和恆等於道路面積"),
    ("主要道路自身連通性不檢查", SRC / "subdivide.py",
     "    p_parts = [p for p in parts_of(primary_geom) if p.area > min_part_area_m2]",
     "    p_parts = [primary_geom]",
     G + "test_主要道路自身不連續會被回報"),
    ('道路層級寬度全部壓在法定下限 8 公尺', RULES_IND,
     '    基地內部層級: {服務: 8, 集散: [10, 12], 次要: [15, 20]}',
     '    基地內部層級: {服務: 8, 集散: [8], 次要: [8]}',
     T + "test_道路層級真的形成且寬度分布可驗證"),
    ("拿掉層級寬度必須遞減的檢查", SRC / "siting.py",
     '    if not (tiers["主要道路"] > tiers["次要道路"] >= tiers["服務道路"]):',
     "    if False:",
     T + "test_道路層級寬度不遞減必須硬錯"),
    ("主要道路改用最窄的層級寬度（層級不形成）", SRC / "generate.py",
     '            line=to_world(spine), width_m=tiers["主要道路"], tier="主要道路",',
     '            line=to_world(spine), width_m=tiers["服務道路"], tier="主要道路",',
     T + "test_道路層級真的形成且寬度分布可驗證"),
    ("軸線裁切改用整條 intersection（多段相加）", SRC / "subdivide.py",
     "    return min(cands, key=lambda c: (round(c.distance(near), 6), -round(c.length, 6)))",
     "    return max(cands, key=lambda c: round(c.length, 6))",
     G + "test_軸線裁切只取含起點的那一段連續截線"),
    ("次要道路只佈在主軸射程內（射程外不切分）", SRC / "generate.py",
     "        x = minx + span_x * i / m",
     "        x = xa + L * i / m",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[L形]"),
    ("環路的放射間距改按環線長度算（少算三倍條數）", SRC / "generate.py",
     "    m = max(2, round(band_mid_len / a))", "    m = max(2, round(ring.length / a))",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[方整]"),

    # ── ④ 滯洪：反向規則
    ("滯洪改配鄰既有排水路側（★ 已作廢的反向規則）", SRC / "generate.py",
     "    d_det = direction_towards(\n        site_geom, access.frontage.mid if access.frontage is not None else (entry.x, entry.y),",
     "    _dr = next((c for c in (reading.channels if reading else ()) if c.kind == '排水渠道'), None)\n"
     "    d_det = direction_towards(\n"
     "        site_geom, (_dr.geom.centroid.x, _dr.geom.centroid.y) if _dr is not None else "
     "(access.frontage.mid if access.frontage is not None else (entry.x, entry.y)),",
     T + "test_滯洪不得配到排水渠道側_那是已作廢的反向規則"),
    ("滯洪依據不點名 drainage_outlet 與已作廢的舊規則", SRC / "generate.py",
     '            "★ 初版規則「滯洪設施配鄰既有排水路側」**方向相反，已作廢**"',
     '            "（略）"',
     T + "test_滯洪不得配到排水渠道側_那是已作廢的反向規則"),
    # ── ④ 滯洪：宣告 vs 量測（code-review 抓到的無聲錯誤）
    ("滯洪不量實際落點（回到只宣告方位）", SRC / "generate.py",
     "    det_dists = sorted(\n"
     "        (round(pp.distance(access.line), 1), round(pp.area, 1)) for pp in det_parts\n"
     "    )",
     "    det_dists = [(0.0, round(sum(pp.area for pp in det_parts), 1))]",
     T + "test_滯洪實際落點必須量出來而不是只宣告[方整]"),
    ("滯洪距離量到基地重心而不是臨路段", SRC / "generate.py",
     "        (round(pp.distance(access.line), 1), round(pp.area, 1)) for pp in det_parts",
     "        (round(pp.distance(site_geom.centroid), 1), round(pp.area, 1)) for pp in det_parts",
     T + "test_滯洪實際落點必須量出來而不是只宣告[方整]"),
    ("滯洪偏離不留痕（★ 交付宣稱與幾何不符卻沒有任何徵兆）", SRC / "generate.py",
     "    if det_far:\n        params[\"滯洪池_偏離臨路段側\"] = (",
     "    if False:\n        params[\"滯洪池_偏離臨路段側\"] = (",
     T + "test_滯洪偏離臨路段側必須留痕"),
    ("滯洪偏離判定恆為空（門檻形同不存在）", SRC / "generate.py",
     "    det_far = [(dd, aa) for dd, aa in det_dists if dd > det_far_thr]",
     "    det_far = []",
     T + "test_滯洪偏離臨路段側必須留痕"),
    ("滯洪偏離留痕恆為真（訊號變雜訊）", SRC / "generate.py",
     "    if det_far:\n        params[\"滯洪池_偏離臨路段側\"] = (",
     "    if True:\n        params[\"滯洪池_偏離臨路段側\"] = (",
     T + "test_滯洪未偏離時不得留痕"),
    ("方位欄改回會被當成事實讀的名字", SRC / "generate.py",
     '        "滯洪池_規則指定方位": access.compass,',
     '        "滯洪池_方位": access.compass,',
     T + "test_滯洪實際落點必須量出來而不是只宣告[方整]"),
    ("配置改回「先找整塊塞得下的」（退而取遠塊）", SRC / "generate.py",
     "            done = False\n            for blk in ranked[:_MAX_CUT_ATTEMPTS]:",
     "            if whole is not None:\n"
     "                assigned.append((use, whole))\n"
     "                available.remove(whole)\n"
     "                got += whole.area\n"
     "                continue\n"
     "            done = False\n            for blk in ranked[:_MAX_CUT_ATTEMPTS]:",
     T + "test_滯洪優先自靠排水側的街廓切出_不得退而取遠塊"),
    ("滯洪聲明不點名兩個軸（與方位欄互相抵銷）", SRC / "generate.py",
     '            "★ 這裡有**兩個軸**，不要混讀："',
     '            "（略）"',
     T + "test_滯洪聲明須同時涵蓋區位與面積"),

    ("滯洪聲明只提區位、不提面積是殘額", SRC / "generate.py",
     '            f"面積 {max(det_residual, det_min):,.0f} ㎡ 是「公設目標扣除隔離綠帶、道路、"\n'
     '            f"鄰里公園後的**殘額**」"',
     '            f"面積 {max(det_residual, det_min):,.0f} ㎡。"',
     T + "test_滯洪聲明須同時涵蓋區位與面積"),
    ("滯洪聲明不點名二十二之一", SRC / "generate.py",
     '            + "，**與 100 年重現期逕流量無關，不得視為已檢核審議規範二十二之一**。"',
     '            + "。"',
     T + "test_滯洪聲明須同時涵蓋區位與面積"),
    ('滯洪預設改標地下式（面積全額計入三十六點分子）', SRC / "generate.py",
     '        det_placements = (("滯洪池", det_area - 綠地補足_m2, d_det),)',
     '        det_placements = (("公園兼滯洪池", det_area - 綠地補足_m2, d_det),)',
     T + "test_滯洪預設地面式且不計入三十六點分子"),
    ("滯洪殘額改用公園的**目標**面積而非實得面積", SRC / "generate.py",
     "    det_residual = inrange_ratio * site_area - public_now - park_actual",
     "    det_residual = inrange_ratio * site_area - public_now - park_area",
     # ★ 指跨形狀那一條而不是「公園實得不足」那條：後者用 2,500 ㎡ 的街廓檔位，
     #   公園實得恆小於目標，殘額用哪一個都讓公設**超額**（量到的差一樣）。
     #   跨形狀那條才量得到**短少**方向：實測改壞後公設差落在 −0.0186~+0.0261，
     #   基準是精確 0.0000。
     T + "test_公設比例不得低於範圍內目標亦不得大幅超額"),

    # ── ⑥ 鄰里公園
    # ★ 忠實還原修法前的行為：舊迴圈遇到「比缺口小的街廓」會整塊拿走再繼續累加，
    #   公園因此配成 3,996 ㎡ ＋ 294 ㎡ 兩塊。
    ("鄰里公園改回累加（比缺口小的街廓整塊拿走再繼續）", SRC / "generate.py",
     "        if blk.area <= park_area + _AREA_EPS:\n            continue",
     "        if blk.area <= park_area + _AREA_EPS:\n"
     "            assigned.append((\"公園\", blk))\n"
     "            available.remove(blk)\n"
     "            park_area -= blk.area\n"
     "            continue",
     T + "test_鄰里公園為一塊集中而非散開"),
    ("鄰里公園最小量體門檻拿掉", SRC / "generate.py",
     "    park_area = max(park_need, P.鄰里公園最小面積_m2)",
     "    park_area = park_need",
     T + "test_鄰里公園達最小可用量體"),
    ("公園位置檔位失效（兩檔都置中）", SRC / "generate.py",
     '    if position == "中央":', "    if True:",
     T + "test_鄰里公園位置檔位真的改變位置"),
    ("公園的既有社區側改走方位預設表（不用判讀）", SRC / "generate.py",
     "        comm = [f for f in reading.frontages if f.kind == \"既有社區\" and f.length_m > 0]",
     "        comm = []",
     T + "test_判讀有社區介面時區位是實算而非規則推定"),
    ("無社區介面時不退回街道端頭", SRC / "generate.py",
     "        if reading.street_ends:\n            e = min(reading.street_ends,",
     "        if False:\n            e = min(reading.street_ends,",
     T + "test_鄰既有社區側無社區介面時退回街道端頭再退回方位預設"),

    # ── ⑤⑦ 街廓、逐零件、面積閉合
    ("逐零件判定改成對整個幾何判定（多零件只要一個夠寬就過）", SRC / "generate.py",
     "        return all(\n"
     "            pp.area >= min_area and has_min_width(pp, min_width) and road_frontage_ok(pp)\n"
     "            for pp in parts\n"
     "        )",
     "        return b.area >= min_area and has_min_width(b, min_width) and road_frontage_ok(b)",
     T + "test_逐零件判定_交付宗地不含一維幾何與次門檻碎塊[L形]"),
    ("取出塊不要求是單一多邊形", SRC / "generate.py",
     "        if single_part and (len(parts) != 1 or g.geom_type != \"Polygon\"):",
     "        if False:",
     G + "test_取塊必須是單一多邊形"),
    ("可建築街廓不檢查臨路（交付未臨路的住宅區）", SRC / "generate.py",
     "            pp.area >= min_area and has_min_width(pp, min_width) and road_frontage_ok(pp)",
     "            pp.area >= min_area and has_min_width(pp, min_width)",
     T + "test_不得出現未臨路街廓[L形]"),
    ("道路不最後推導（沿用配置前算好的道路，碎片憑空消失）", SRC / "generate.py",
     "    used = unary_union([g for _u, g in assigned] + buildable + list(gb.parts))\n"
     "    non_block = _polygonal(site_geom.difference(used))",
     "    non_block = road_pre",
     T + "test_綠帶切離的零星地塊不得整組淘汰"),
    ("綠帶切離的零星塊改成一律淘汰（善化案 24 組全滅）", SRC / "generate.py",
     "        big = [p for p in minor if p.area > min_area]",
     "        big = list(minor)",
     T + "test_綠帶切離的零星地塊不得整組淘汰"),
    ("街廓統計改用可建築街廓（藏起被編為公設的那幾塊）", SRC / "generate.py",
     "    grid_areas = sorted(round(b.area, 1) for b in kept)",
     "    grid_areas = sorted(round(b.area, 1) for b in buildable)",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[方整]"),
    ("道路率超出區間時不說明原因", SRC / "generate.py",
     "    if not (lo <= road_ratio <= hi):\n        params[\"道路率超出合理區間\"] = (",
     "    if False:\n        params[\"道路率超出合理區間\"] = (",
     # ★ 原指向 06R 的方整測資：現行參數下其道路率全在區間內，`else` 從未執行（實測 GREEN）
     T3 + "test_道路率超出合理區間時須說明原因_且確有樣本"),
    ('公設目標不扣代用地比例（多吃 5% 可建築土地）', SRC / "generate.py",
     '    inrange_ratio = max(0.0, base_pub - substitute_land_ratio)',
     '    inrange_ratio = base_pub',
     T + "test_公設比例不得低於範圍內目標亦不得大幅超額"),
    ("三十六點目標不扣已有的隔離綠帶（公園被重複要求）", SRC / "generate.py",
     "    park_need = max(0.0, need_parkgreen - gb.area_m2)",
     "    park_need = need_parkgreen",
     T + "test_公園綠地達三十六點目標且不得大幅超額"),

    # ── 掃描維度、可追溯性、明確未做的事
    ("初版的切分方向維度復活", SRC / "generate.py",
     'ROAD_FORMS: tuple[str, ...] = ("單一脊線", "環路")',
     'ROAD_FORMS: tuple[str, ...] = ("單一脊線", "環路")\nSWEEP_AXIS_NAMES = ("長軸", "短軸", "正南北")',
     T + "test_初版被否決的兩個掃描維度已退場"),
    ("作業順序的依據不寫進 params", SRC / "generate.py",
     '        "作業順序": [\n'
     '            {"序": s.序, "項目": s.項目, "規則": s.規則, "provenance": s.provenance, "依據": s.依據}\n'
     "            for s in rules.steps\n        ],",
     '        "作業順序": [{"序": s.序, "項目": s.項目, "規則": s.規則,\n'
     '                      "provenance": s.provenance, "依據": ""} for s in rules.steps],',
     T + "test_七步作業順序的依據在params可追溯"),
    ("作業順序排錯不硬錯", SRC / "siting.py",
     "    if [s.序 for s in steps] != sorted(s.序 for s in steps):",
     "    if False:",
     T + "test_作業順序排錯必須硬錯"),
    ("配置參數缺 provenance 不硬錯", SRC / "siting.py",
     "        prov[key] = _require_provenance(q, key, \"配置參數\")",
     "        prov[key] = str(q.get(f'{key}_provenance', ''))",
     T + "test_配置參數缺provenance必須硬錯"),
    ("出入口位置檔位允許端點 0 與 1", SRC / "siting.py",
     "    if not entries or any(not (0.0 < t < 1.0) for t in entries):",
     "    if False:",
     T + "test_出入口位置檔位落在開區間外必須硬錯"),
    ("道路層級缺一層不硬錯", SRC / "siting.py",
     "    missing = [t for t in TIER_ORDER if t not in tiers]",
     "    missing = []",
     T + "test_道路層級缺一層必須硬錯"),
    ("人行步道未模擬不明講", SRC / "generate.py",
     '            "★ 本版**未模擬人行步道**：三十七點（主要道路人行步道 ≥1.5 m）因此無量值，"',
     '            "人行步道：略。"',
     T + "test_人行步道未模擬必須明講"),
    ("既有街道端頭未作硬約束不明講", SRC / "generate.py",
     '            f"判讀取得 {len(reading.street_ends)} 個既有街道端頭，"\n'
     '            "本版**未**以其為路網硬約束（二十七點道路系統串聯既有社區 → ticket 07）"',
     '            "既有街道端頭：略。"',
     T + "test_既有街道端頭未作為硬約束必須明講"),
    ("誤引非都市總編§26 的二條聯外道路要求", SRC / "generate.py",
     '            "列待人工確認。本規範不要求二條獨立聯外道路（那是非都市總編§26，不可互引）。"',
     '            "列待人工確認。並應設置二條獨立聯外道路。"',
     T + "test_袋狀端點迴車空間列人工確認且不得誤引非都市條文"),
    ("淘汰統計把首見參數串進 key（統計碎成一堆 1）", SRC / "generate.py",
     '            _bump(rejections, "配置與先前候選完全相同（參數不同但幾何一致）")',
     '            _bump(rejections, f"配置與 {seen_layout[sig]} 完全相同")',
     T + "test_重複參數組合的淘汰訊息必須是固定字串"),

    # ══════════════════ 06R2：道路方位（使用者專業判斷級，2026-09-01）
    ("方位不吸附正向（改用內向法向）", SRC / "generate.py",
     "        axis_deg, axis_basis = snapped",
     "        axis_deg, axis_basis = inward, snapped[1]",
     T + "test_偏斜基地的主要與次要道路必須被扳正[19.0]"),
    ("方位吸附不確認該向指向基地內（取最近者）", SRC / "generate.py",
     "        if site_geom.contains(Point(entry.x + math.cos(r) * 0.5, entry.y + math.sin(r) * 0.5)):",
     "        if True:",
     T + "test_方位吸附須確認該向指向基地內"),
    ("正向的失效訊息不指出可切回順基地軸", SRC / "generate.py",
     "        \"★ 這是**正向基準製造的新失效路徑**，與「內縮後為空」不是同一件事：\"",
     "        \"（略）\"",
     T + "test_正向的淘汰理由與既有失效型態分開"),
    ('切回順基地軸不留痕（params）', SRC / "generate.py",
     '    if road_orientation != P.道路方位基準:\n        params["⚠道路方位基準已切回"] = (',
     '    if False:\n        params["⚠道路方位基準已切回"] = (',
     T + "test_road_orientation旗標可切回且全程留痕"),
    ('切回順基地軸不留痕（生成報告）', SRC / "generate.py",
     '    if road_orientation != P.道路方位基準:\n        notes.append(',
     '    if False:\n        notes.append(',
     T + "test_road_orientation旗標可切回且全程留痕"),
    ("YAML 的方位基準不驗證（打錯字靜默退回預設）", SRC / "siting.py",
     "    if str(q[\"道路方位基準\"]) not in ROAD_ORIENTATIONS:",
     "    if False:",
     T + "test_YAML的方位基準打錯字必須硬錯"),
    ("正向容差放寬到 30 度（形同不檢查）", RULES,
     "  正向容差_度: 2.0", "  正向容差_度: 30.0",
     T + "test_偏離正向的角度必須量得出來"),
    ("正向佔比改依段數加權（一條 300 m 斜路等於一條 3 m 正向截線）", SRC / "subdivide.py",
     "    total = sum(L for L, _b in segs)\n"
     "    within = sum(L for L, b in segs if deviation_from_cardinal(b) <= tol_deg)",
     "    total = float(len(segs))\n"
     "    within = float(sum(1 for _L, b in segs if deviation_from_cardinal(b) <= tol_deg))",
     T + "test_偏離正向的角度必須量得出來"),
    ("偏離正向只看 0 度、不看 90 度", SRC / "subdivide.py",
     "    b = bearing_deg % 90.0\n    return min(b, 90.0 - b)",
     "    b = bearing_deg % 180.0\n    return min(b, 180.0 - b)",
     T + "test_偏離正向的角度必須量得出來"),
    ("空幾何的加權偏離回 0 而不是 None", SRC / "subdivide.py",
     "    if total <= 0:\n        return None\n"
     "    return sum(L * deviation_from_cardinal(b) for L, b in segs) / total",
     "    if total <= 0:\n        return 0.0\n"
     "    return sum(L * deviation_from_cardinal(b) for L, b in segs) / total",
     T + "test_偏離正向的角度必須量得出來"),

    # ══════════════════ 06R2：綠帶收邊排（混合方位）
    ("收邊道路改用 buffer 外環（端帽與綠帶垂直）", SRC / "generate.py",
     "            cols.extend(offset_inward(arc, P.隔離綠帶寬度_m + d, core))",
     "            cols.extend([\n"
     "                g for g in parts_of_lines(\n"
     "                    LineString(max(parts_of(gb_union.buffer(d)), key=lambda z: z.area)\n"
     "                               .exterior.coords).intersection(core)\n"
     "                ) if g.length >= MIN_FRONTAGE_M\n"
     "            ])",
     T + "test_綠帶收邊排順界線且為等寬帶[19.0]"),
    ("偏移曲線改用 mitre join（折點拉尖角，等寬帶不等寬）", SRC / "generate.py",
     "            cur = arc.offset_curve(sgn * dist, join_style=1)",
     "            cur = arc.offset_curve(sgn * dist, join_style=2)",
     T + "test_折點多的綠帶界線上收邊排仍須為等寬帶"),
    ("收邊道路歸為次要道路（把順界線的斜路算進正向指標）", SRC / "generate.py",
     "            line=col, width_m=tiers[\"服務道路\"], tier=\"服務道路\",",
     "            line=col, width_m=tiers[\"服務道路\"], tier=\"次要道路\",",
     T + "test_收邊道路不得計入主要或次要道路"),
    ("收邊排不成立時不留痕", SRC / "generate.py",
     "    if apron.degraded:\n        params[\"⚠綠帶收邊排未能成立\"] = apron.basis",
     "    if False:\n        params[\"⚠綠帶收邊排未能成立\"] = apron.basis",
     T + "test_收邊排不成立時必須留痕而非靜默"),
    ("深度階梯不檢查遞減（確定性失守）", SRC / "siting.py",
     "    if not ladder or any(not (0.0 < x <= 1.0) for x in ladder) or list(ladder) != sorted(",
     "    if False or any(not (0.0 < x <= 1.0) for x in ladder) or list(ladder) == sorted(",
     T + "test_收邊排深度階梯必須遞減且可用者優先"),
    ("平行服務道路延進收邊排（與斜的收邊道路夾出楔形）", SRC / "generate.py",
     "                grid_w if not grid_w.is_empty else core_w,",
     "                core_w,",
     T + "test_平行服務道路不得延進綠帶收邊排"),

    # ══════════════════ 06R2：街廓深度與深寬比
    ("深度與寬度取反（深寬比會 >1）", SRC / "subdivide.py",
     "    return edges[0], edges[-1]",
     "    return edges[-1], edges[0]",
     T + "test_街廓深度與深寬比進params且兩種定義都報[方整]"),
    ("街廓深度改用「面積÷長邊」（兩種定義混用）", SRC / "generate.py",
     "    深度 = sorted(d for d, _w in 深度資料 if d > 0)",
     "    深度 = sorted(round(b.area / w, 1) for b, (_d, w) in zip(buildable, 深度資料) if w > 1e-9)",
     T + "test_街廓深度與深寬比進params且兩種定義都報[方整]"),
    ("量測定義不寫進 params", SRC / "generate.py",
     "            \"★ 兩種定義都報，數字不可互換：\"",
     "            \"（略）\"",
     T + "test_街廓深度與深寬比進params且兩種定義都報[方整]"),
    ("深度統計對象改為全部路網街廓（不是可建築街廓）", SRC / "generate.py",
     "    深度資料 = [block_depth_and_width(b) for b in buildable]",
     "    深度資料 = [block_depth_and_width(b) for b in kept]",
     T + "test_街廓深度與深寬比進params且兩種定義都報[方整]"),
    ("比較表不加配置量化表", SRC / "report.py",
     "    quant = wb.create_sheet(\"配置量化\")",
     "    quant = wb.create_sheet(\"其他\")",
     T + "test_街廓深度與深寬比進比較表"),
    ("比較表的深度欄位改成等效均勻深度（張冠李戴）", SRC / "report.py",
     "                _g(dep, \"平均\"), _g(dep, \"中位\"), _g(dep, \"最小\"), _g(dep, \"最大\"),",
     "                _g(eq, \"平均\"), _g(eq, \"中位\"), _g(eq, \"最小\"), _g(eq, \"最大\"),",
     T + "test_街廓深度與深寬比進比較表"),

    # ══════════════════ 06R2：連帶修掉的兩個錯
    ("分支間距改回用正向格網區的深度（收邊排裡出現未切開的大片）", SRC / "generate.py",
     "    core_depth = max(0.0, maxy) + max(0.0, -miny)\n"
     "    core_rows = max(1, math.ceil(core_depth / P.街廓深度上限_m))\n"
     "    b_ref = core_depth / core_rows",
     "    b_ref = (depth_pos + depth_neg) / max(1, rows)",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[L形]"),
    ('公園整塊指派改回「取排序第一塊」（三十六點短少）', SRC / "generate.py",
     '            whole = max(cands, key=lambda b: (round(b.area, 6), round(b.bounds[0], 6)))',
     '            whole = cands[0]',
     T + "test_鄰里公園整塊指派時必須取可選的最大塊"),
    ('三十六點短少不留痕', SRC / "generate.py",
     '    if 公園綠地面積 < (eff_pg + P.餘裕) * site_area - 1.0:',
     '    if False:',
     # ★ 原指向 06R 的跨形狀測試：現行參數下那批候選**無一短少**，⇔ 不變式在
     #   兩邊都是空集合時恆成立（實測 GREEN）。改指向確有 6/18 短少樣本的壓力測資。
     T3 + "test_公園單塊放不下時由滯洪殘額移撥綠地_三十四點不變"),

    # ══════════════════ 06R3 A 部：Layer 2 取嚴合併
    ("Layer 2 完全不載入（靜默走回只查全國規範）", SRC / "rules.py",
     "    l2 = layer2_path or find_layer2(plan_area, rules_dir)",
     "    l2 = layer2_path",
     L2 + "test_依計畫區自動載入layer2並取嚴"),
    ("取嚴改成取寬（min/max 對調）", SRC / "rules.py",
     "_STRICTER = {\"gte\": max, \"lte\": min}",
     "_STRICTER = {\"gte\": min, \"lte\": max}",
     L2 + "test_依計畫區自動載入layer2並取嚴"),
    ("★★ 無對應的獨立項自行掛到十三點上", SRC / "rules.py",
     "        target = r2.spec.get(\"對應layer1\")",
     "        target = r2.spec.get(\"對應layer1\") or \"connection_width\"",
     L2 + "test_連接部分長度是獨立項_不得掛在十三點上"),
    ("取嚴不留痕（門檻來源留空）", SRC / "rules.py",
     "            層級=\"layer1+layer2\", 門檻來源=來源,",
     "            層級=\"layer1+layer2\", 門檻來源=\"\",",
     L2 + "test_取嚴後必須留痕_看得出原全國值是多少"),
    ("門檻來源到不了 GateItem", SRC / "evaluate.py",
     "        門檻來源=rule.門檻來源,", "        門檻來源=\"\",",
     L2 + "test_門檻來源進比較表"),
    ("合併後把兩層條號串在一起（十四點這個 key 會消失）", SRC / "rules.py",
     "            id=base.id, 名稱=base.名稱, 條號=base.條號,\n"
     "            類型=base.類型,",
     "            id=base.id, 名稱=base.名稱, 條號=f\"{base.條號}／{r2.條號}\",\n"
     "            類型=base.類型,",
     L2 + "test_合併後條號仍是layer1的條號"),
    ("Layer 2 依檔名比對而不是檔內計畫區欄", SRC / "rules.py",
     "        if str(doc.get(\"計畫區\", \"\")).strip() == plan_area.strip():",
     "        if plan_area.strip() in f.stem:",
     L2 + "test_依檔內計畫區欄比對_不是檔名"),
    ("同一計畫區有多份 Layer 2 時取第一份", SRC / "rules.py",
     "    if len(hits) > 1:", "    if False:",
     L2 + "test_同一計畫區有多份layer2必須硬錯"),
    ("對應的 id 打錯時靜默略過（加碼門檻無聲消失）", SRC / "rules.py",
     "        if target not in by_id:", "        if False:",
     L2 + "test_對應layer1的id打錯必須硬錯"),
    ("缺 Layer 2 時不標記 missing（警語路徑失效）", SRC / "rules.py",
     "        layer2_missing = True\n\n    return RuleSet(",
     "        layer2_missing = False\n\n    return RuleSet(",
     L2 + "test_缺layer2的計畫區仍走警語路徑"),
    ("Layer 2 的待人工確認項目不合併", SRC / "rules.py",
     "        manual_items = manual_items + _parse_manual_items(doc2)",
     "        manual_items = manual_items",
     L2 + "test_layer2的待人工確認項目不得進Gate逐項表"),

    # ══════════════════ 06R3 A 部：Layer 2 臨路長度（⚠善化零覆蓋的子決定）
    ("多段臨路改成加總（零星臨路會湊過 100 公尺）", SRC / "reading.py",
     "    合格.sort(key=lambda t: (-round(t[0], 6), t[1].compass))\n"
     "    best_len, best_f = 合格[0]",
     "    合格.sort(key=lambda t: (-round(t[0], 6), t[1].compass))\n"
     "    best_len, best_f = sum(x[0] for x in 合格), 合格[0][1]",
     L2 + "test_多段臨路取最長連續段_不加總"),
    ("不篩道路寬度（臨 12 公尺路的長段也算）", SRC / "reading.py",
     "        if f.road_width_m < min_road_width_m:",
     "        if False:",
     L2 + "test_只計臨寬度足夠之計畫道路"),
    ("用判讀的分組長度而不是邊界線的連通零件", SRC / "reading.py",
     "        for part in _line_parts(f.boundary):\n"
     "            合格.append((part.length, f))",
     "        合格.append((f.length_m, f))",
     L2 + "test_同一介面的不相接兩段不得當成一段"),
    ("無合格段時回 0.0 而不是 None", SRC / "reading.py",
     "    if not 合格:\n        return None, (",
     "    if not 合格:\n        return 0.0, (",
     L2 + "test_無合格段時回None不回零"),
    ("pipeline 用寫死的 15.0 而不是 Layer 2 的門檻", SRC / "pipeline.py",
     "        min_w = w_rule.threshold_for(target_zone) if w_rule is not None else None",
     "        min_w = 0.0",
     L2 + "test_pipeline端到端_layer2生效且臨路長度接得上"),
    ("pipeline 不把臨路長度傳給 metrics（接線漏掉）", SRC / "pipeline.py",
     "            access_frontage_length_m=access_frontage_length_m,",
     "            access_frontage_length_m=None,",
     L2 + "test_pipeline端到端_layer2生效且臨路長度接得上"),

    # ══════════════════════════════════════════ ticket 06R3 B 部（依通過審議配置校準）
    #
    # T3 = 06R3 的 B 部測試檔。★ 每一點都對應一個「這裡改壞了會無聲」的機制。

    # ── B-1 主導邊界方向
    ("主導方向改用窄視窗（≈固定分箱）", SRC / "subdivide.py",
     "    window_deg: float = 5.0,",
     "    window_deg: float = 0.5,",
     T3 + "test_主導方向須用滑動視窗_固定分箱會把主導群切在箱界上"),
    ("mod90 圓平均改成算術平均", SRC / "subdivide.py",
     "    return round((math.degrees(math.atan2(sy, sx)) / 4.0) % 90.0, 4)",
     "    return round(\n"
     "        sum(L * b for L, b in items) / max(sum(L for L, _ in items), 1e-9), 4\n"
     "    )",
     T3 + "test_mod90圓平均不得用算術平均_跨0與90的群會落在最遠處"),
    ("mod90 距離忘了繞回（88 與 2 變成差 86）", SRC / "subdivide.py",
     "    d = abs(a_deg - b_deg) % 90.0\n    return min(d, 90.0 - d)",
     "    d = abs(a_deg - b_deg) % 90.0\n    return d",
     T3 + "test_mod90距離視平行與垂直皆為對位"),
    ("邊界全短於門檻時仍猜一個方向", SRC / "subdivide.py",
     '        return 0.0, {\n            "主導邊界方向_度": 0.0,',
     '        return 45.0, {\n            "主導邊界方向_度": 45.0,',
     T3 + "test_全部邊界都短於取樣門檻時退回正向並留痕_不得猜方向"),
    ("對基準格網的偏差改用 mod 180（垂直不算對位）", SRC / "subdivide.py",
     "    d = (bearing_deg - base_deg) % 90.0\n    return min(d, 90.0 - d)",
     "    d = (bearing_deg - base_deg) % 180.0\n    return min(d, 180.0 - d)",
     T3 + "test_偏斜基地的路網對位主導邊界_而不是正向"),
    ("YAML 方位基準退回正向", RULES,
     "  道路方位基準: 主導邊界",
     "  道路方位基準: 正向",
     T3 + "test_偏斜基地的路網對位主導邊界_而不是正向"),
    ("次級群未實作的留痕被拿掉", SRC / "subdivide.py",
     '        detail["★次級格網"] = (',
     '        detail["次級格網_已實作"] = (',
     T3 + "test_次級格網未實作時必須留痕_不得只是不做"),

    # ── B-2 隔離手段：綠地／道路由有效門檻牽引
    ("隔離綠帶一律鋪滿義務側（比例寫死）", SRC / "generate.py",
     "    if 全用綠地可得 > need_pg > 0.0:\n        green_fraction = need_pg / 全用綠地可得",
     "    if False:\n        green_fraction = need_pg / 全用綠地可得",
     T3 + "test_有效門檻愈高則綠地用得愈多_比例不得寫死"),
    ("忽略呼叫端餵入的有效門檻，一律用 YAML 全國值", SRC / "generate.py",
     "    eff_pg = P.公園綠地目標比例 if eff_park_green_ratio is None else float(eff_park_green_ratio)",
     "    eff_pg = P.公園綠地目標比例",
     T3 + "test_門檻缺值時退回全國值並留痕_不得靜默沿用"),
    ("毗鄰農業介面改量全周界（不只義務側）", SRC / "generate.py",
     "        [f.boundary for f in (reading.greenbelt_frontages if reading else ())",
     "        [f.boundary for f in (reading.frontages if reading else ())",
     T3 + "test_住宅區不得毗鄰農業介面_逐零件量_不是抽樣宣告"),

    # ── B-3 街廓放大
    ("未切分的大塊改成只回報不淘汰", SRC / "generate.py",
     "_MAX_BLOCK_MULTIPLE = 2.0",
     "_MAX_BLOCK_MULTIPLE = 100.0",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[L\u5f62]"),
    ("分支門檻退回 8 公尺（短樁分支照樣算分支）", SRC / "generate.py",
     "        if ln is None or ln.length < P.街廓深度下限_m:\n            continue\n        n_rib += 1",
     "        if ln is None or ln.length < MIN_FRONTAGE_M:\n            continue\n        n_rib += 1",
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[L\u5f62]"),
    ("交叉性護欄改回只看層級（連接段就算分支）", SRC / "generate.py",
     '    return any(\n        a.tier == "次要道路" and a.role.startswith(_RIB_ROLE_PREFIX) for a in axes\n    )',
     '    return any(a.tier == "次要道路" for a in axes)',
     T + "test_街廓面積區間必須一併回報_平均數會藏起未切分的大塊[L\u5f62]"),
    # ★ 第一版的這一點改的是歸納檔本身——測試拿參數與歸納檔比，兩邊一起變，恆 GREEN。
    #   「參數不是由歸納檔讀出」的真正突變是載入器**寫死**，不是改資料。
    ('載入器寫死深度上下限（不再由歸納檔讀出）', SRC / "siting.py",
     '        "街廓尺度.生成目標.深度m",\n        lambda v: [float(v["下限"]), float(v["上限"])],',
     '        "街廓尺度.生成目標.深度m",\n        lambda v: [60.0, 110.0],',
     T3 + "test_歸納檔的值一改生成參數就跟著改"),
    ('街廓目標面積退回 06R2 的檔位', RULES_IND,
     '    面積ha: {下限: 0.6, 上限: 1.2, 典型: 0.9}',
     '    面積ha: {下限: 0.6, 上限: 1.1, 典型: 0.7}',
     T3 + "test_街廓平均面積落在區間_不得斷言等於實案值"),

    # ── B-4 路口 5 公尺截角
    ("截角判定面改成全部道路面", SRC / "generate.py",
     '_JUNCTION_TIERS: tuple[str, ...] = ("主要道路", "次要道路")',
     '_JUNCTION_TIERS: tuple[str, ...] = ("主要道路", "次要道路", "服務道路")',
     T3 + "test_截角判定面只取主次要道路_不含服務道路"),
    ('截角改成只看頂點貼不貼道路（削整條沿街邊界）', SRC / "generate.py",
     '        if _edge_on_road(prev, here) and _edge_on_road(here, nxt):',
     '        if _edge_on_road(prev, here) or _edge_on_road(here, nxt):',
     T3 + "test_截角只切兩邊都貼道路的頂點_不得削整條沿街邊界"),
    ("截下的三角形不回傳（面積閉合靠容差吸收）", SRC / "generate.py",
     "    cut = [g for g in sorted_parts_list(parts_of(lost)) if g.area > _AREA_EPS]\n    return new, cut",
     "    cut = []\n    return new, cut",
     T3 + "test_截角面積必須回傳_不得憑空消失"),
    ('截角不查表、退回寫死常數 5 m', SRC / "generate.py",
     '                b, _junction, 0.0, size_fn=_chamfer_size, notes=截角說明',
     '                b, _junction, 5.0, size_fn=None, notes=截角說明',
     T3 + "test_配置中的截角腰長逐角查表"),

    # ── B-5 出入口兩處
    # ★ 這一點原本定位在 `_build_one` 的清單推導、測試指向整合測試——實測 **GREEN**：
    #   合成基地不一定生得出零星接觸段，分類錯了在整合層看不出來。
    #   分類規則已抽成純函式 `split_entrance_segments`，突變點與測試一併降到單元層。
    ("零星接觸段也算一處出入口（「兩處」變永真）", SRC / "generate.py",
     "    大 = sorted(round(float(x), 1) for x in lengths if float(x) >= min_m)",
     "    大 = sorted(round(float(x), 1) for x in lengths)",
     T3 + "test_接觸段分類_零星段不得被算成一處出入口"),
    ("YAML 出入口處數改回 1", RULES,
     "  出入口處數: 2",
     "  出入口處數: 1",
     T3 + "test_兩處出入口的間距不得小於門檻"),
    ("第二處出入口不檢查最小間距", SRC / "generate.py",
     '            if pt.distance(entry) < P.出入口最小間距_m:\n                第二出入口_否決.append(',
     '            if False:\n                第二出入口_否決.append(',
     T3 + "test_兩處出入口的間距不得小於門檻"),
    ("出入口兩處的 provenance 不再標明「不是法條」", SRC / "generate.py",
     '            "★★ **不是法條**：本規範**不要求**二條獨立聯外道路（那是**非都市土地**"',
     '            "（依審議規範二十五點消防救災路線之要求）"',
     T3 + "test_出入口兩處的provenance必須標明不是法條"),
    # ★ 原本指向 `test_兩處出入口的間距不得小於門檻`——實測 **GREEN**：
    #   該測試的 `else`（開不出第二處）分支在合成基地上從未執行，等於零斷言。
    #   已補一組臨路段短於最小間距的測資，突變點改指向它。
    ("第二處出入口不成立時不留原因", SRC / "generate.py",
     '                "第二處出入口_未成立原因": 第二出入口_否決 or ["未記錄"],',
     '                "第二處出入口_未成立原因": None,',
     T3 + "test_臨路段短於最小間距時開不出第二處且必須留原因"),

    # ── B-6 道路層級的分布
    ('零碎路寬護欄失效', SRC / "siting.py",
     '    零碎 = {k: v for k, v in tiers.items() if v not in 整數檔}',
     '    零碎 = {}',
     T3 + "test_層級寬度不在整數檔者必須硬錯"),
    ("「≥10 公尺」的層級門檻改成 ≥8 公尺（佔比恆為 1.0）", SRC / "generate.py",
     "                    if P.道路層級寬度_m.get(t, 0.0) >= 10.0",
     "                    if P.道路層級寬度_m.get(t, 0.0) >= 8.0",
     T3 + "test_十公尺以上佔比的分母是逐層扣除後的道路面積"),

    # ── B-7 滯洪與公園合併（新維度帶進來的四條無聲退化）
    ('合併型式的殘額不依實得面積重算（公設安靜短少）', SRC / "generate.py",
     '            (("滯洪池", 合併補配_m2, d_det),) if 合併補配_m2 > _AREA_EPS else ()',
     '            ()',
     T + "test_公設比例不得低於範圍內目標亦不得大幅超額"),
    ("置中的零向量直接拿去取塊（退化成整塊指派、公設超額）", SRC / "generate.py",
     "    for blk in ranked[:_MAX_CUT_ATTEMPTS]:\n        if blk.area <= park_area + _AREA_EPS:\n            continue\n        cut = cut_piece(\n            blk, _cut_vec, park_area,",
     "    for blk in ranked[:_MAX_CUT_ATTEMPTS]:\n        if blk.area <= park_area + _AREA_EPS:\n            continue\n        cut = cut_piece(\n            blk, d.vector, park_area,",
     T + "test_公設比例不得低於範圍內目標亦不得大幅超額"),
    ("公園整塊指派改回無條件取最大（目標小時超額 20 個百分點）", SRC / "generate.py",
     '        達標 = [b for b in cands if b.area >= park_area - _AREA_EPS]\n        if 達標:',
     '        達標 = []\n        if 達標:',
     T + "test_鄰里公園整塊指派時必須取可選的最大塊"),
    ("公園面積用寫死的「公園」而非 park_use（合併候選歸零）", SRC / "generate.py",
     '        "鄰里公園_面積_m2": round(\n            sum(g.area for u, g in assigned if u == park_use), 1\n        ),',
     '        "鄰里公園_面積_m2": round(\n            sum(g.area for u, g in assigned if u == "公園"), 1\n        ),',
     T + "test_鄰里公園達最小可用量體"),
    ("合併時不列人工確認地下式", SRC / "generate.py",
     '        params["⚠公園兼滯洪池_須人工確認地下式"] = (',
     '        params["公園兼滯洪池_計入說明"] = (',
     T3 + "test_滯洪與公園合併時必須列人工確認地下式_且比例可驗"),
    ("合併塊短少補配的留痕被拿掉", SRC / "generate.py",
     '        "滯洪_合併塊短少補配_m2": round(合併補配_m2, 1),',
     '        "滯洪_合併塊短少補配_m2": 0.0,',
     T + "test_滯洪預設地面式且不計入三十六點分子"),

    # ── B-8 方位基準的警示不得恆亮
    ("方位警示改回與寫死的「正向」比較（恆亮）", SRC / "generate.py",
     '    if road_orientation != P.道路方位基準:\n        params["⚠道路方位基準已切回"] = (',
     '    if road_orientation != "正向":\n        params["⚠道路方位基準已切回"] = (',
     T3 + "test_方位基準切回時才留痕_不得恆亮"),

    # ══════════════════════════════════════════ 06R3 續：臺南歸納參數／截角查表／移撥封頂
    ('策略檔與載入器的來源節不一致也不報錯', SRC / "siting.py",
     '        if 宣告節 != 節:',
     '        if False:',
     T3 + "test_策略檔的來源節與載入器不一致必須硬錯"),
    ('標實測歸納卻寫死數值也接受', SRC / "siting.py",
     '        if key in q and q[key] != INDUCED_MARK and prov.get(key) == "實測歸納" and key not in 歸納來源:',
     '        if False:',
     T3 + "test_實測歸納的參數不得在策略檔寫死數值"),
    ('截角附表不對稱也接受', SRC / "siting.py",
     '    if asym:\n        raise StrategyError',
     '    if False:\n        raise StrategyError',
     T3 + "test_截角附表不對稱時載入必須硬錯"),
    ('截角查表改用銀行家捨入（14.5 → 14）', SRC / "siting.py",
     '        return int(math.floor(float(x) + 0.5))',
     '        return int(round(float(x)))',
     T3 + "test_截角查表規則_四捨五入_表列之間_交叉角"),
    ('截角交叉角門檻改成 ≥120°（120° 本身也免截）', SRC / "siting.py",
     '        if angle_deg > self.max_angle_deg:',
     '        if angle_deg >= self.max_angle_deg:',
     T3 + "test_截角查表規則_四捨五入_表列之間_交叉角"),
    ('表列欄之間取較大欄（18 m 當 20 m 查）', SRC / "siting.py",
     '        fit = max(x for x in self.widths if x <= r)',
     '        fit = min(x for x in self.widths if x >= r)',
     T3 + "test_截角查表規則_四捨五入_表列之間_交叉角"),
    ('座向常態只看正向（主導邊界那一支失效）', SRC / "generate.py",
     '            min(deviation_from(axis_deg % 180.0, grid_base),\n                deviation_from_cardinal(axis_deg % 180.0)) <= P.道路對位邊界容差_度',
     '            deviation_from_cardinal(axis_deg % 180.0) <= P.道路對位邊界容差_度',
     T3 + "test_不規則偏斜基地的座向對位主導邊界且屬常態"),
    ('三十六點留痕改回比全國 10%（有效門檻 15% 失效）', SRC / "generate.py",
     '        "公園綠地目標比例": round(eff_pg + P.餘裕, 6),',
     '        "公園綠地目標比例": round(P.公園綠地目標比例 + P.餘裕, 6),',
     T3 + "test_三十六點在有效門檻拉高後仍須達標_這是本票的成敗判準"),
    ('公園單塊不足時不移撥綠地', SRC / "generate.py",
     '    if 擬移撥_m2 >= hy.最小街廓面積_m2:',
     '    if False:',
     T3 + "test_公園單塊放不下時由滯洪殘額移撥綠地_三十四點不變"),
    ('獨立型式移撥不保留滯洪最小量體', SRC / "generate.py",
     '        可移撥 = max(0.0, det_area - det_min)',
     '        可移撥 = max(0.0, det_area)',
     T3 + "test_移撥綠地後滯洪量體不得低於最小量體_含合併塊內份額"),
    ('合併型式移撥不計塊內份額（補配可被移撥光）', SRC / "generate.py",
     '        可移撥 = max(0.0, det_residual - max(0.0, det_min - 滯洪塊內_m2))',
     '        可移撥 = max(0.0, det_residual)',
     T3 + "test_移撥綠地後滯洪量體不得低於最小量體_含合併塊內份額"),
    ('取塊後的自交幾何不修（收尾 TopologyException）', SRC / "generate.py",
     '                if not g.is_valid:\n                    g2 = _polygonal(make_valid(g))',
     '                if False:\n                    g2 = _polygonal(make_valid(g))',
     T3 + "test_偏斜基地的路網對位主導邊界_而不是正向"),

]

# ★★ 以下機制**無法以測試釘住**，逐條記錄理由。留一個恆綠的 case 在上面，
#    會讓人以為有防線——那和恆真斷言是同一件事（04b 已立此先例）。
#
# | 機制 | 為什麼釘不住 |
# |---|---|
# | `sorted_parts_list` 的排序 | GEOS 對**同一份輸入**的零件順序在同一個 build 上是固定的，所以「不排序」與「排序」在本機的兩次執行都給同一個答案。它防的是 GEOS／shapely 換版之後順序改變，那是跨版本的縱深防禦，單機測不出來。 |
# | `_BISECT_ROUNDS` 固定迭代次數 | 同上：提前跳出在同一台機器上仍然確定。它防的是不同 libm 的浮點路徑差異。 |
# | `rank_blocks` 的四捨五入 tiebreak | 同上：同一份輸入的浮點結果固定，翻不出順序差異。 |
# | `net.parts > 1` 與 `net.primary_parts > 1` 兩道 return | **剪枝步驟（`_prune_disconnected`）之後這兩個條件已不可達**——它們是 backstop。量測本身有測試守著（`test_主要道路自身不連續會被回報`、`test_軸線路網的連通性以零件數判定`，突變皆轉紅）。 |
# | 出入口**淘汰檢查**那一行的探針 | 直接取交集在該處是**高估**（幻影），高估不會觸發淘汰，因此觀察不到差異。交付值那一行有測試釘住（本表 case「交付的出入口接觸長度直接取交集」）。 |
# | 交付前的 `_polygonal(g)` | `cut_piece` 已先正規化成純面幾何，這一道是縱深防禦，現行路徑上取不到 1-D 殘渣。 |
# | `offset_inward` 的「哪一側是內側」判斷 | 函式本身有 `sgn` 迴圈：錯側取不到落在 core 內的線時會自動改另一側，因此固定取一側**多半無害**。只有在「錯側的偏移曲線仍與 core 有可觀交集」的凹形界線上才有差別，尚未構造出能穩定重現的測資。 |
# | 取塊剩餘零件回收進 `available` | 面積閉合由「道路最後推導」保證（該機制有 case 守著），不回收只是品質損失（那些碎塊少了成為公設或住宅區的機會），量不到。 |



def main(argv: list[str]) -> int:
    want = {int(a) for a in argv if a.isdigit()}
    bad: list[str] = []
    ran = 0
    for i, (name, path, old, new, test) in enumerate(CASES, 1):
        if want and i not in want:
            continue
        ran += 1
        original = io.open(path, encoding="utf-8", newline="").read()
        # ★ 定位字串一律以 LF 書寫，但工作區的檔案在 Windows 上是 CRLF
        #   （`core.autocrlf`）。不換行尾的話，所有**跨行**的定位字串都會命中 0 次
        #   而被記成 SKIP——那看起來像「原始碼改過了」，實際上是腳本自己在比對
        #   兩種行尾。（讀寫給 newline="" 則是為了不把整個檔案的行尾改掉：
        #   預設的 universal-newline 會讓每跑一次檢查，被碰過的檔案全部變成
        #   「已修改」，還原也還不回原樣。）
        eol = "\r\n" if "\r\n" in original else "\n"
        old = old.replace("\n", eol)
        new = new.replace("\n", eol)
        if original.count(old) != 1:
            print(f"[SKIP ] {i:>2}. {name}：定位字串命中 {original.count(old)} 次（需更新此 case）")
            bad.append(f"{name}（SKIP）")
            continue
        io.open(path, "w", encoding="utf-8", newline="").write(
                original.replace(old, new, 1)
            )
        try:
            r = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "pytest", test,
                 "-p", "no:warnings", "-q", "--no-header", "-x"],
                cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=900,
            )
            red = r.returncode != 0
            print(f"[{'RED  ' if red else 'GREEN'}] {i:>2}. {name}")
            if not red:
                bad.append(f"{i}. {name}")
        finally:
            io.open(path, "w", encoding="utf-8", newline="").write(original)

    print()
    print(f"本次跑 {ran} 個突變點（全表 {len(CASES)} 個）。")
    if bad:
        print("★ 下列突變**沒有被抓到**——對應的測試守不到它宣稱要守的東西：")
        for n in bad:
            print("   -", n)
        return 1
    print("★ 全部突變都被抓到。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
