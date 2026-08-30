# 土地使用計畫產線 — 跨帳號交接文件

**專案**：都市計畫農業區變更之土地使用計畫自動劃設與判準檢核
**v1 案型**：都市計畫農業區變更（都市計畫法§27Ⅰ 個案變更）
**實體標準**：《都市計畫農業區變更使用審議規範》FL003637（107.01.25 修正）
**建立日**：2026-08-30

## 開工前必讀

1. `PROJECT_STATUS.md` — 目前階段、已完成票、下一步
2. `.scratch` 來源的 `spec.md` 與 12 張票（隨 repo 移入 `docs/`）
3. 本文件的「環境與執行」「已知陷阱」兩節

> ⚠ 本產線涉及土地使用／開發。動工前依全域準則先查衍古 AI 知識庫總入口
> （`Z:\8. AI協作\知識庫\衍古\00_Index\`）。條號以 71 層重點筆記為準；
> 索引與案件筆記**不可當權威原文直接交付**。

---

## 一、產線總覽

```
基地範圍（地號清冊 / SHP·GPKG / DXF）
  ↓ read_site()        三種 adapter 收斂為 EPSG:3826 polygon
  ↓ build_context()    對位：都計分區、既有道路與溝渠、既有社區、坡度
  ↓ generate()         遞迴切分（骨幹）＋既有紋理延伸（硬約束）＋參數掃描 → N 案
  ↓ evaluate()         Layer1＋Layer2 取嚴 → Gate 過濾 → 三維度評分   ★純函數
  └→ 方案_NN.dxf（前3名）／方案比較表.xlsx／農變審核表.docx／基地分析報告.docx
     ／主題圖 PNG・qgz／run_state.json
```

### 四個接縫

型別定義在 `src/landuse_plan/seams.py`。

| 接縫 | 檔案 | 職責 |
|---|---|---|
| `read_site()` | `site.py` | 輸入 adapter |
| `build_context()` | `context.py` | 對位與外部資料取得 |
| `generate()` | `generate.py` | 候選配置生成 |
| **`evaluate()`** | `evaluate.py` | **判準檢核（純函數）** |

**`evaluate()` 必須維持純函數**——不讀檔、不連網、不碰 DEM、不碰幾何。它吃
`LayoutMetrics`（一組已解析的純量）。「怎麼從圖形算出數字」的知識全部集中在
`metrics.py`，「數字算出來之後怎麼判」集中在 `evaluate.py`，兩者不混。

理由：規範 62 點的邊界值測試是本產線測試量最大的地方。讓 evaluate 去摸圖層，
那批測試會由毫秒變分鐘、由穩定變成看網路臉色。任何「順手在這裡讀一下圖層」
的修改都要擋下來。

---

## 二、環境與執行

### 雙直譯器（2026-08-30 實測定案）

本機**沒有**單一 Python 能跑完全部相依。

| 直譯器 | 版本 | 有什麼 | 跑什麼 |
|---|---|---|---|
| 系統 Python | 3.14.0 | geopandas 1.1.2、shapely 2.1.2、ezdxf 1.4.4、openpyxl、python-docx、pyproj、PIL。**無 osgeo** | 產線主體 ＋ `urbanplan_fetch.py` |
| QGIS Python | 3.12.11（QGIS 3.40.12 LTR） | GDAL 3.11.4、PyQGIS、geopandas 1.0.1、shapely 2.0.6 | `slope_check.py`、`make_maps.py` |

實測結果：

| 腳本 | 系統 3.14 | 說明 |
|---|---|---|
| `urbanplan_fetch.py` | ✅ | 純 HTTP＋shapely |
| `slope_check.py` | ❌ | 函式內 deferred import `osgeo`（`--help` 會過，實跑才炸） |
| `make_maps.py` | ❌ | 模組層即 import 鏈到 osgeo |
| `road_access.py` | ❌ | **本產線不使用**——那是 LUIMAP 現況臨路，服務非都市案 |

**規則：跨 repo 一律 subprocess ＋ 檔案交換，不 import。**
呼叫 QGIS python 必須用 PowerShell（既有產線教訓：Git Bash 會因路徑空白失敗）：

```powershell
& "C:\Program Files\QGIS 3.40.12\bin\python-qgis-ltr.bat" <腳本>.py <參數>
```

分派登錄在 `config/data_paths.yaml` 的 `script_interpreter`，由
`DataPaths.interpreter_for()` 查詢。**新接一支 sibling 腳本時先實跑 `--help` 並
確認有無 deferred import，再登錄。**

### 執行

```powershell
python -X utf8 -m landuse_plan.cli --source synthetic:100 --case 骨架驗證
python -X utf8 -m pytest
```

`--skip-path-check` 僅供合成基地測試，正式執行不得使用。

### 圖資

**不複製任何圖資。** 全部指向 `大量圖資轉換工具`（約 33GB）與 NAS 全國 20m DTM，
登錄在 `config/data_paths.yaml`。啟動時逐項硬檢查，缺項一次列全並硬停。

代價是路徑耦合：該專案搬遷本產線會壞。`test_資料層路徑實際可用` 會立刻變紅，
那正是它的用途。

---

## 三、判準模型：兩層取嚴

```
Layer 1  全國：都市計畫農業區變更使用審議規範（FL003637）  一次建檔，全案共用
Layer 2  個案：該都市計畫的農業區變更原則（通檢後續辦理事項）  每個計畫一份 YAML
         └ 同一項目兩層都有規定時取較嚴者
```

**這不是可選的精緻化。** 善化都市計畫要求連接計畫道路 ≥15 公尺，全國規範只要求
聯外道路 ≥8 公尺。只查 Layer 1 會回報「遠超門檻、過關」，而真正該檢核的門檻高出
將近一倍——**這種錯誤不會報錯，會一路走到都委會**。

Layer 2 缺檔時 `GateResult.layer2_missing` 為真，比較表與審核表**強制**顯示
「Layer 2 未建檔，Gate 結果僅供參考」。不得靜默套用全國通用值。

YAML schema 沿用 `大量圖資轉換工具/config/檢核清單/*.yaml` 的既有慣例
（`id / 名稱 / 條號 / 類型 / 級別 / 備註 / 查證`），新增可計算類型
`ratio` / `width` / `geometry` / `intensity`，以及 `provenance` 欄。

---

## 四、已知陷阱

1. **`osgeo` 不在系統 Python**。`slope_check.py` 是 deferred import，`--help` 會過但
   實跑才炸——不要用 `--help` 成功當作相容性證據。
2. **GDAL libopencad 只支援 DWG R2000**。案件 DWG 多為 2018（AC1032），
   QGIS 的 CAD 驅動開不了。DWG↔DXF 一律經 progeCAD 2025（`Icad.Application` COM
   已註冊於 HKCU；exe 為 `pcad.exe`）。
3. **本機 `全台都市計畫土地使用分區.shp` 是 2019 舊版粗版**，截角與細長道路會判錯。
   涉及「連接部分寬度 ≥30 公尺」這類幾何門檻時，**必須**走縣市都發局 ArcGIS 圖台
   （`urbanplan_fetch.py` 已通臺南／高雄／彰化／桃園／臺北等），本機 shp 僅作 fallback
   且須在報告標示精度限制。
4. **浮點累積誤差 vs 法定門檻**。比較前四捨五入到小數 6 位（`_COMPARE_NDIGITS`）。
   這是**判準決定**不是實作細節：目的只在吸收鞋帶公式在六位數座標上的累積誤差，
   **不是**法定容差。要調鬆它等於改變法定判定，須先確認是否違法。
5. **「無法判定」≠「不通過」**。資料不足或類型未實作時 `passed=None`，不得寫成
   `False`。把「還沒做」說成「不合規」是另一種無聲錯誤。
6. **Context 不得給假預設**。坡度不可預設 0、分區不可預設空——那會讓下游安靜地
   走平地分支並產出看似正常的結果。缺什麼寫進 `notes`。
7. **切分產生的細條會翻轉法律判定**。畸零地處理沿用 `split_road.py` 技法
   （銳角尖端弦切除、剔除寬度不足細條）。見衍古〈幾何差集的隱形產物會翻轉法律判定〉。
   ticket 06 實作於 `geom_hygiene.py`，並補上兩條原技法沒有的紀律：
   **切下的碎片一律回傳、由呼叫端併入相鄰用地**（丟掉會讓分區面積總和短少，
   而 `AreaClosureError` 正是抓這件事——修法是別弄丟，不是放寬容差）；
   **配置階段還會再生碎片，所以道路要最後才推導**（道路＝基地 − 全部已定用地），
   閉合才會恆成立。
8. **`A.difference(A.intersection(cutter))` 會炸**。GEOS 在銳角修剪後的多邊形上丟
   `TopologyException: side location conflict`。一律拿**同一個簡單矩形**分別做
   交集與差集（`piece = A∩box`、`rest = A−box`）：數值穩定，且面積和恆等於 A。
9. **內角要用有向角算，不能用 `acos` 夾角**。`acos` 對凹（reflex）頂點回傳的是
   360° 減內角，300° 的凹角會被算成 60° 而被當成銳角尖端切掉。改用 cross/dot 的
   `atan2`，凹頂點回 >180°。
10. **零寬度細絲會量出「幻影臨路」**。差集沿邊界留下的細絲**面積是 0**
   （實測兩份道路面的面積差僅 1e-15），但 `bounds` 一路伸到基地角落。
   對它外脹 5 公分就成了一條 5 公分寬的緞帶，讓一塊離實體道路 7.8 公尺、
   四面被包死的畸零綠地量到 14.5 公尺臨路而通過檢核——**檢核會過，
   但那條路不存在**，且全程沒有任何錯誤訊息。
   量臨路一律走 `subdivide.road_probe()`：**先 `buffer(-0.1)` 侵蝕掉細絲，
   再脹回來加探測距離**。兩個方向的錯誤都要防——只侵蝕不外脹會有偽陰性
   （兩次獨立 difference 的共用邊差 1e-13，邊界交集回傳空集，真臨路讀成 0）。
   見衍古〈幾何差集的隱形產物會翻轉法律判定〉第三例。
11. **候選全被否決時，先懷疑檢核本身**。正確的幾何被錯誤的量法否決，症狀與「無解」
   一模一樣。`generate()` 因此一律回傳**淘汰統計**（各條件否決次數），
   `GenerationError` 訊息內含它。同理由，「狹長基地路網無交叉」與「凹形基地切分落空」
   必須分開報——診斷指錯方向會讓使用者去改基地界線而不是調參數。

---

## 五、多 agent 分工

12 張票的模型分派已在票內標註。分派判準：**這張票錯了，會不會無聲。**

- **無聲錯誤類 → Opus**：判準編碼（02、03）、幾何演算法（06、07）、對抗性思考（09）、
  架構決定（01）
- **當場可見類 → Sonnet**：管線接合（04、05、12）、輸出格式（10、11）、評分實作（08）
- **不放 Haiku**：連呼叫既有出圖腳本也不放，出錯型態是「圖靜靜地畫錯」
- **code-review 模型另計**：無聲錯誤類的票，review 也要 Opus

08 的指標定義、11 的欄位對應表由 Opus 先定後才交 Sonnet 實作——可被鑽的指標定義、
填錯條次的對應表，都是無聲錯誤。

---

## 六、結案前

跑衍古〈案件成果沉澱機制〉的**結案回饋檢查七問**，命中就當下回寫知識庫。
本專案已知待回寫項目見 `PROJECT_STATUS.md` 的「待回寫知識庫」節。
