# -*- coding: utf-8 -*-
"""ticket 04b 的**反轉測試（mutation）檢查器**——把機制改壞，確認測試會紅。

CLAUDE.md 五之一節的追加規則 3：「反轉檢查要用程式跑，不是用腦補。」這支腳本就是
那條規則的執行體。ticket 04b 用它跑了五輪、38 個突變點，抓到 **7 條**自己寫的
守不到東西的斷言（其中一條連帶翻出真正的判準錯誤、一條翻出真正的產線 bug）——
而那 7 條在寫的當下我都「想過反轉會紅」。腦補的命中率不夠。

用法（worktree 根目錄）：

    python -X utf8 tests/mutation_check_04b.py

每個 case ＝（說明、檔案、要被替換的原字串、替換成什麼、該測試）。腳本會逐個
套用突變 → 只跑那一條測試 → **在 finally 裡還原原檔**。全部突變都必須讓對應測試
變紅（RED）；出現 GREEN 就是那條測試守不到它宣稱要守的東西。

⚠ 本腳本**會暫時改寫 `src/landuse_plan/` 下的檔案**。還原寫在 `finally` 裡，
  正常中斷（Ctrl-C）也會還原；但若程序被強殺，請先 `git diff` 確認沒有殘留。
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
T = "tests/test_reading_04b.py::"

CASES = [

    ("殘片護欄拿掉（不看面積）", SRC / "reading.py",
     "        substantial = sum(1 for a in areas if a >= _NECK_MIN_PART_AREA_M2)",
     "        substantial = len(areas)",
     T + "test_連接部分寬度_雜訊尺度的疙瘩不得決定答案"),
    ("殘片門檻改回含比例項", SRC / "reading.py",
     "        substantial = sum(1 for a in areas if a >= _NECK_MIN_PART_AREA_M2)",
     "        substantial = sum(1 for a in areas if a >= max(_NECK_MIN_PART_AREA_M2, 0.005 * site.area))",
     T + "test_連接部分寬度_實質小分肢必須被量到而非濾掉"),
    ("侵蝕改用 mitre join style", SRC / "reading.py",
     "_EROSION_JOIN_STYLE = 1  # shapely JOIN_STYLE.round",
     "_EROSION_JOIN_STYLE = 2  # mutation",
     T + "test_善化案十三點連接部分寬度"),
    ("頸寬改用最小外接矩形短邊", SRC / "reading.py",
     "    prev = 0.0\n    w = _NECK_COARSE_STEP_M",
     "    _cs = list(site.minimum_rotated_rectangle.exterior.coords)\n"
     "    return round(min(Point(_cs[i]).distance(Point(_cs[i + 1])) for i in range(2)), 1), 'mut'\n"
     "    prev = 0.0\n    w = _NECK_COARSE_STEP_M",
     T + "test_連接部分寬度量到真實狹頸"),
    ("不相連基地也去量寬度", SRC / "reading.py",
     "    if len(parts) > 1:\n        return 0.0, (",
     "    if False:\n        return 0.0, (",
     T + "test_連接部分寬度_不相連基地為0且指向法定擬制"),
    ("路寬改用射線全部截線長度相加", SRC / "reading.py",
     "    nearest = min(parts, key=lambda g: g.distance(at))\n    return nearest.length",
     "    return sum(g.length for g in parts)",
     T + "test_路寬取最近的連續截線_不把兩條路加起來"),
    # ★ 這裡**刻意沒有**「路寬改取最小值 → 善化案測試」這個 case。
    #   它曾經在，而且永遠是 GREEN——善化案 13 段取樣全是 40.0~40.3，
    #   min 與中位數相同，那筆真實資料**無法**分開兩種量法。
    #   那正是本票反轉測試的第 6 條發現（見 PROJECT_STATUS）。
    #   守這個機制的是下面第 33~36 個 case（合成形：min 5.0／median 20.0／max 33.0）。
    #   留一個恆綠的 case 在這裡，會讓人以為有防線——那和恆真斷言是同一件事。
    ("實體寬度過濾拿掉", SRC / "reading.py",
     "    keep = [p for p in _polygons(geom) if not p.buffer(-min_width_m / 2.0).is_empty]",
     "    keep = list(_polygons(geom))",
     T + "test_實體寬度過濾_公分級細絲不得被量成臨路面"),
    ("臨路判定改成純距離", SRC / "reading.py",
     "        if not road_local.is_empty and road_local.distance(probe) < _ACCESS_HIT_M:",
     "        if not road_local.is_empty and road_local.distance(seg) < _ACCESS_HIT_M:",
     T + "test_臨路段須在邊界外側_純距離會誤收轉角另一側的路"),
    ("首尾接回拿掉", SRC / "reading.py",
     '    if len(groups) > 1 and groups[0]["kind"] == groups[-1]["kind"] and groups[0]["zone"] == groups[-1]["zone"]:',
     "    if False:",
     T + "test_首尾接回_跨越環起點的介面不得被切成兩筆"),
    ("街道端頭只取全域最近", SRC / "reading.py",
     "    return sorted(dedup.values(), key=lambda e: e.distance_m)",
     "    _s = sorted(dedup.values(), key=lambda e: e.distance_m)\n    return _s[:1]",
     T + "test_街道端頭取局部極小_不只取全域最近"),
    ("街道端頭上下限拿掉", SRC / "reading.py",
     "            if not (_STREET_END_MIN_M < cur <= _STREET_END_MAX_M):",
     "            if False:",
     T + "test_街道端頭排除已臨接與過遠者"),
    ("渠道名稱回退到 stn_cns", SRC / "context.py",
     "    name = _first_field(row, _CHANNEL_NAME_FIELDS)\n    if not name:\n        return UNNAMED_ANCHOR",
     '    name = _first_field(row, _CHANNEL_NAME_FIELDS) or _first_field(row, ("stn_cns",))\n'
     "    if not name:\n        return UNNAMED_ANCHOR",
     T + "test_渠道名稱無sys_cns時標無名_不得回退到工作站名"),
    ("排水出口側改依最近排水渠道", SRC / "reading.py",
     "    if primary is not None:\n        outlet_compass = primary.compass",
     "    if primary is not None:\n"
     "        _nd = next((c for c in channels if c.kind == '排水渠道'), None)\n"
     "        outlet_compass = _nd.compass if _nd else primary.compass",
     T + "test_善化案排水出口側為臨路側_不得依圖資改寫成鄰排水渠道側"),
    ("灌溉渠道也標成排水渠道", SRC / "context.py",
     '_CHANNEL_SUB_SHPS = (\n    ("灌溉渠道", "農田/灌溉渠道.shp"),',
     '_CHANNEL_SUB_SHPS = (\n    ("排水渠道", "農田/灌溉渠道.shp"),',
     T + "test_善化案灌溉與排水渠道必須分開且名稱可識別"),
    ("OSM 失敗改成靜默回空", SRC / "reading.py",
     '        return [], [\n            "⚠ OSM（Overpass）取得失敗，本次判讀**沒有**現況街道名稱與層級、"',
     '        return [], ["OSM 範圍內查無街道。"], "查無"\n'
     '        _dead = [\n            "⚠ OSM（Overpass）取得失敗，本次判讀**沒有**現況街道名稱與層級、"',
     T + "test_OSM取得失敗必須留痕且不得寫成查無綠道"),
    ("Overpass 不換鏡像", SRC / "reading.py",
     "    for endpoint in OVERPASS_ENDPOINTS:",
     "    for endpoint in OVERPASS_ENDPOINTS[:1]:",
     T + "test_Overpass主端點失敗要換鏡像且User_Agent須為ASCII"),
    ("判讀圖不裁到視窗", SRC / "readmap.py",
     "    def draw(geom, attrs: str, *, clip: bool = True) -> list[str]:",
     "    def draw(geom, attrs: str, *, clip: bool = False) -> list[str]:",
     T + "test_判讀圖所有繪製座標必須落在畫布內"),
    ("灌溉與排水畫成同色", SRC / "readmap.py",
     '    "灌溉渠道": ("#3B8ED0", 2.2, "4 3"),',
     '    "灌溉渠道": ("#1F6FB2", 2.2, "4 3"),',
     T + "test_判讀圖區分灌溉與排水且標出臨路段"),
    ("checkpoint 不存判讀", SRC / "pipeline.py",
     '                "reading": reading_to_dict(ctx.reading) if ctx.reading is not None else None,',
     '                "reading": None,',
     T + "test_續跑不得遺失判讀"),
    ("run_state 塞幾何", SRC / "reading.py",
     "    if with_geometry:",
     "    if True:",
     T + "test_run_state用的判讀不塞幾何"),
    ("十三／十四不傳進 metrics", SRC / "pipeline.py",
     "            connection_width_m=connection_width_m,\n            access_road_width_m=access_road_width_m,",
     "",
     T + "test_pipeline端到端_判讀落進run_state與判讀圖"),
    ("run_state 的判讀拿掉", SRC / "pipeline.py",
     '                "判讀": reading_to_dict(reading, with_geometry=False),',
     "",
     T + "test_pipeline端到端_判讀落進run_state與判讀圖"),
    ("計畫道路不成為錨點", SRC / "context.py",
     "        anchors.extend(road_polys)",
     "        anchors.extend([])",
     T + "test_善化案計畫道路必須成為錨點"),
    ("隔離綠帶義務側含既有社區", SRC / "reading.py",
     '_GREENBELT_OBLIGED_KINDS = ("農業區",)',
     '_GREENBELT_OBLIGED_KINDS = ("農業區", "既有社區")',
     T + "test_善化案農業區介面為隔離綠帶義務側"),
    ("道路多邊形過大就放棄（初版根因）", SRC / "reading.py",
     "        if road_polys:",
     "        if road_polys and max(g.area for g in road_polys) < 500_000:",
     T + "test_善化案唯一臨路段與該處路寬"),
    ("無臨路段改成靜默", SRC / "reading.py",
     '        degradations.append("查無臨計畫道路邊界段（十四點無量值）")',
     "        pass",
     T + "test_無臨路段時留痕且不硬錯"),
    ("停用 OSM 改成安靜跳過", SRC / "reading.py",
     '        degradations.append("OSM 查詢已停用")',
     "        pass",
     T + "test_停用OSM必須留痕"),
    ("報告未判讀分支與查無共用一句", SRC / "report.py",
     '            "⚠ 本次執行**未進行**周邊條件判讀（判讀需資料層圖資；"',
     '            "查無周邊條件。"\n        )\n        r.bold = True\n        return\n'
     '        _dead = p.add_run(\n'
     '            "⚠ 本次執行**未進行**周邊條件判讀（判讀需資料層圖資；"',
     T + "test_判讀進報告且未判讀與查無寫成不同的話"),
    ("道路關鍵字不含國道省道", SRC / "context.py",
     '_ROAD_INCLUDE_HINTS = ("道路", "公路", "國道", "省道", "縣道", "市道", "鄉道")',
     '_ROAD_INCLUDE_HINTS = ("道路", "公路")',
     T + "test_道路關鍵字補國道省道後仍排除步道與鐵路"),
    ("分區分類把農業區併入既有社區", SRC / "reading.py",
     '    if "農業" in zone:\n        return "農業區"',
     '    if "農業" in zone:\n        return "既有社區"',
     T + "test_邊界介面分類"),
    ("方位改用中點群的方位角平均（跨0/360會壞）", SRC / "reading.py",
     "    px = sum(p[0] for p in pts) / len(pts)\n    py = sum(p[1] for p in pts) / len(pts)\n"
     "    brg = _compass_bearing(px - cx, py - cy)",
     "    _bs = [_compass_bearing(p[0] - cx, p[1] - cy) for p in pts]\n"
     "    brg = (sum(_bs) / len(_bs) + 180.0) % 360.0\n"
     "    px = py = 0.0",
     T + "test_方位由幾何位置判定_不得用法向算術平均"),

    ("路寬改取最小值", SRC / "reading.py",
     "        width = round(statistics.median(ws), 1) if ws else None",
     "        width = round(min(ws), 1) if ws else None", T),
    ("路寬改取最大值", SRC / "reading.py",
     "        width = round(statistics.median(ws), 1) if ws else None",
     "        width = round(max(ws), 1) if ws else None", T),
    ("離散旗標永遠 False", SRC / "reading.py",
     "        dispersed = bool(ws) and width is not None and width > 0 and (",
     "        dispersed = False and (", T),
    ("min/max 不回報", SRC / "reading.py",
     "        wmin = round(min(ws), 1) if ws else None",
     "        wmin = None if ws else None", T),

    ("回 0 筆當成成功（不換鏡像）", SRC / "reading.py",
     '            if n == 0:\n                # ★ 見 docstring：0 筆視為該端點不可用，不是「該地沒有道路」。\n'
     '                attempts.append(f"{endpoint}：HTTP 200 但回 0 條 highway（視為該端點不可用，換鏡像）")\n'
     "                continue",
     "            if False:\n                pass", T),
    ("全端點皆空改回「查無」", SRC / "reading.py",
     '        all_empty = bool(attempts) and all("回 0 條" in a for a in attempts)',
     "        all_empty = False", T),

    # ── 04b 後補：OSM 案件快取（可複現性）。全 8 條 2026-09-01 實跑，皆紅。
    #    快取本身會製造一種新的無聲錯誤——拿到別的基地的路網——M2 就是守它的。
    ("不讀快取（永遠 miss）", SRC / "reading.py",
     'hit = cached if cached is not None and cached.get("bbox_key") == key else None',
     "hit = None", T + "test_快取命中不再打網路且資料一致"),
    ("不比對 bbox（永遠命中）★最危險的無聲錯誤", SRC / "reading.py",
     'hit = cached if cached is not None and cached.get("bbox_key") == key else None',
     "hit = cached", T + "test_不同基地不得共用快取"),
    ("取得失敗也寫快取", SRC / "reading.py",
     "        payload, attempts = fetcher(bbox_wgs84)\n        if payload is not None:",
     "        payload, attempts = fetcher(bbox_wgs84)\n        if True:",
     T + "test_取得失敗不得寫快取"),
    ("移除 refresh 失敗時的回退分支", SRC / "reading.py",
     "        if hit is not None:\n            # 取得失敗但手上有同 bbox 的舊快取",
     "        if False:\n            # 取得失敗但手上有同 bbox 的舊快取",
     T + "test_refresh取得失敗時回退用舊快取並留痕"),
    ("命中不留痕（不寫「自快取」與取得時間）", SRC / "reading.py",
     'f"自快取（{cache_path.name}，原始取得時間 {hit.get(\'fetched_at\', \'未記錄\')}）"\n'
     '                f"：{n} 條 highway"',
     'f"取得 {n} 條 highway"',
     T + "test_快取命中須進osm_status讓報告看得到來源與時間"),
    ("忽略 refresh 參數", SRC / "reading.py",
     "if hit is not None and not refresh:", "if hit is not None:",
     T + "test_osm_refresh強制重取並覆寫快取"),
    ("移除壞快取的 try/except", SRC / "reading.py",
     "        try:\n            d = json.loads(cache_path.read_text(encoding=\"utf-8\"))\n"
     "        except Exception:  # noqa: BLE001 — 快取壞掉就當沒有，不讓它擋住判讀\n"
     "            return None",
     "        d = json.loads(cache_path.read_text(encoding=\"utf-8\"))",
     T + "test_快取檔壞掉不得擋住判讀"),
    ("快取鍵精度變粗（低於送出的 query）", SRC / "reading.py",
     'return f"{lat0:.6f},{lon0:.6f},{lat1:.6f},{lon1:.6f}"',
     'return f"{lat0:.2f},{lon0:.2f},{lat1:.2f},{lon1:.2f}"',
     T + "test_快取鍵與送出的query同格式"),

]


def main() -> int:
    bad: list[str] = []
    for i, (name, path, old, new, test) in enumerate(CASES, 1):
        original = io.open(path, encoding="utf-8").read()
        if original.count(old) != 1:
            print(f"[SKIP ] {i:>2}. {name}：定位字串命中 {original.count(old)} 次（需更新此 case）")
            bad.append(f"{name}（SKIP）")
            continue
        io.open(path, "w", encoding="utf-8").write(original.replace(old, new, 1))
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
                bad.append(name)
        finally:
            io.open(path, "w", encoding="utf-8").write(original)

    print()
    print(f"共 {len(CASES)} 個突變點。")
    if bad:
        print("★ 下列突變**沒有被抓到**——對應的測試守不到它宣稱要守的東西：")
        for n in bad:
            print("   -", n)
        return 1
    print("★ 全部突變都被抓到。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
