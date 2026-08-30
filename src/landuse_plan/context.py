# -*- coding: utf-8 -*-
"""build_context 接縫 — 對位：都市計畫分區、既有紋理錨點、坡度。

**ticket 04** 實作。資料源優先序（不可自行調換，寫死於 spec／CLAUDE.md）：

    周邊都市計畫分區：① 縣市都發局 ArcGIS 圖台（`urbanplan_fetch.py`，系統 Python，
                        subprocess 呼叫）② 查無或未登錄縣市時 fallback 本機
                        2019 舊版粗版 shp，且必須在 notes／報告標示版本與精度限制
    坡度：            `slope_check.py`（Horn 演算法、全國 20m DTM），**必須**用
                        QGIS Python subprocess 呼叫；DEM 不可得或呼叫失敗時
                        `slope_pct=None`，明示「需人工確認、預設走平地分支」

刻意不給預設值：一個假的「平地、無錨點」Context 會讓下游安靜地跑完並產出看似
正常的結果。空值加上 notes 才會讓使用者知道這次執行少了什麼。

跨 repo 一律 subprocess ＋ 檔案交換，不 import `大量圖資轉換工具` 的模組
（該專案的 osgeo 依賴與本產線的雙直譯器安排見 CLAUDE.md／paths.py）。
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

import geopandas as gpd
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from .paths import DataPathError, DataPaths
from .seams import Anchor, Context, Site

# ---------------------------------------------------------------- 縣市判定

# `全台都市計畫土地使用分區.shp` 的 `name_c` 欄第一碼 → 縣市。
#
# ★ provenance：這不是內政部公告的官方對照表，是本票在該 shp 的 430 種
#   (name_c, name) 組合上，逐一比對計畫名稱中可辨識的地名（鄉鎮市區、水庫、
#   科學園區等）反推出來的——約 1/3 的計畫名稱本身就帶縣市全名可直接核對
#   （如「基隆市主要計畫」），其餘以台灣地理常識核對地名所屬縣市。25 個出現
#   過的字碼全數核對過。B/L 同為臺中市、D/R 同為臺南市、E/S 同為高雄市，
#   是 2010 年直轄市合併前舊縣市各自編碼、合併後未重編的緣故（如 L=舊臺中縣
#   轄區的大甲/后里/石岡、R=舊臺南縣轄區的永康/歸仁/關廟）。
#
# 若日後改版字碼有異動、或新增縣市使不再落在此表，county 會落回 None——
# 不會靜默對到錯的縣市。
_NAME_CODE_COUNTY = {
    "A": "臺北市", "B": "臺中市", "C": "基隆市", "D": "臺南市", "E": "高雄市",
    "F": "新北市", "G": "宜蘭縣", "H": "桃園市", "I": "嘉義市", "J": "新竹縣",
    "K": "苗栗縣", "L": "臺中市", "M": "南投縣", "N": "彰化縣", "O": "新竹市",
    "P": "雲林縣", "Q": "嘉義縣", "R": "臺南市", "S": "高雄市", "T": "屏東縣",
    "U": "花蓮縣", "V": "臺東縣", "W": "金門縣", "X": "澎湖縣", "Z": "連江縣",
}

# `urbanplan_fetch.py` 已實測打通、可自動嘗試的縣市（見 PROJECT_STATUS.md／spec）。
# ★ 這是本產線「已驗證可用」的清單，不等於 urbanplan_fetch.py 內部 COUNTY 登錄表
#   的全部縣市——該腳本另有新北市／花蓮縣已探勘但本產線未列入自動嘗試、以及
#   新竹縣標 unstable。新增縣市前請先依 CLAUDE.md「新接一支 sibling 腳本先實跑
#   確認」的同一紀律核實後才擴充此清單，不要直接抄 urbanplan_fetch.COUNTY 全部鍵。
STABLE_ARCGIS_COUNTIES = ("臺南市", "高雄市", "彰化縣", "桃園市", "臺北市")

_LOCAL_ZONE_FIELD = "zone"          # 本機 fallback shp 的分區欄
_LOCAL_NAME_FIELD = "name"          # 本機 fallback shp 的都市計畫區名欄
_LOCAL_PLAN_NO_FIELDS = ("plan_c", "plan_")  # 依序嘗試；兩者常見皆為空
_LOCAL_ZONE_SOURCE = "本機shp(2019舊版、粗版)"
_ARCGIS_ZONE_SOURCE = "縣市圖台"

_RESIDENTIAL_COMMERCIAL_HINTS = ("住宅", "商業")
# 縣市圖台的 ZONE_USE 常只回簡稱（臺南市「住八」「住五-2」而非「住宅區(第八種)」，
# 2026-08-30 以真實臺南座標實測發現），故另補一組「簡稱樣式」偵測：住／商開頭
# 接數字、中文數字或連字號。純字面 in 判斷會漏掉這類簡稱，讓既有社區錨點在
# 縣市圖台來源下系統性失效——這不是邊角案例，是圖台資料的常態格式。
_RESIDENTIAL_COMMERCIAL_ABBR_RE = re.compile(r"^[住商][\d一二三四五六七八九十\-]")


def _looks_residential_or_commercial(zone: str) -> bool:
    if any(h in zone for h in _RESIDENTIAL_COMMERCIAL_HINTS):
        return True
    return bool(_RESIDENTIAL_COMMERCIAL_ABBR_RE.match(zone))

# 既有紋理錨點搜尋半徑（公尺）。ticket 07 才會真正拿這些錨點做硬約束，這裡先給
# 保守值走通鏈路；若日後 07 發現半徑不夠涵蓋真實案例，回頭調這裡並記錄理由。
_ANCHOR_SEARCH_RADIUS_M = 300.0
_COMMUNITY_SEARCH_RADIUS_M = 500.0  # 與 spec 公設效益服務圈半徑一致，非巧合

# 既有道路／溝渠圖層在 `大量圖資轉換工具` 內的相對子路徑。這是與 sibling repo
# 內部資料夾結構的耦合（PROJECT_STATUS.md 已知風險 5 的同一類），該專案改資料夾
# 結構這裡就要跟著改。
_ROAD_SUB_SHPS = ("道路/市區道路(路街).shp", "道路/市區道路(巷弄).shp")
_CHANNEL_SUB_SHP = "農田/排水渠道.shp"


def _bbox_with_margin(geom: BaseGeometry, margin: float) -> tuple[float, float, float, float]:
    minx, miny, maxx, maxy = geom.bounds
    return (minx - margin, miny - margin, maxx + margin, maxy + margin)


def _read_local_zoning(paths: DataPaths, bbox: tuple[float, float, float, float]) -> gpd.GeoDataFrame | None:
    """讀本機 2019 舊版 fallback shp，bbox 過濾（該 shp 有 .qix 空間索引，過濾很快）。"""
    try:
        path = paths.layer("都市計畫分區")
    except DataPathError:
        return None
    try:
        return gpd.read_file(path, bbox=bbox)
    except Exception:  # noqa: BLE001 — 讀檔失敗不得讓整條產線硬停，由呼叫端記警示
        return None


def _county_for_local_row(row) -> str | None:
    code = str(row.get("name_c") or "")
    return _NAME_CODE_COUNTY.get(code[:1]) if code else None


def _pick_containing_or_largest(gdf: gpd.GeoDataFrame, site_geom: BaseGeometry):
    """優先取『包含基地代表點』的圖徵，否則取與基地相交面積最大者。"""
    if gdf is None or gdf.empty:
        return None
    rep = site_geom.representative_point()
    containing = gdf[gdf.geometry.contains(rep)]
    if not containing.empty:
        return containing.iloc[0]
    inter_area = gdf.geometry.apply(lambda g: g.intersection(site_geom).area)
    if inter_area.max() <= 0:
        return None
    return gdf.loc[inter_area.idxmax()]


def _localize(site: Site, paths: DataPaths) -> tuple[str | None, str | None, str | None, gpd.GeoDataFrame | None]:
    """先用本機 fallback shp 判定『基地大概在哪個縣市』，只為了決定要不要嘗試
    縣市圖台——不代表最終採用本機 shp 的分區數字（縣市圖台查得到時以圖台為準）。
    """
    bbox = _bbox_with_margin(site.geom, 60.0)
    local_gdf = _read_local_zoning(paths, bbox)
    if local_gdf is None or local_gdf.empty:
        return None, None, None, local_gdf

    hit = _pick_containing_or_largest(local_gdf, site.geom)
    if hit is None:
        return None, None, None, local_gdf

    county = _county_for_local_row(hit)
    plan_area = str(hit.get(_LOCAL_NAME_FIELD) or "").strip() or None
    plan_no = None
    for f in _LOCAL_PLAN_NO_FIELDS:
        v = hit.get(f)
        if v is not None and str(v).strip() and str(v).strip().lower() != "nan":
            plan_no = str(v).strip()
            break
    return county, plan_area, plan_no, local_gdf


def _fetch_arcgis(
    county: str, site: Site, paths: DataPaths, tmp_dir: Path
) -> tuple[gpd.GeoDataFrame | None, str]:
    """呼叫 `urbanplan_fetch.py`（系統 Python，subprocess）。回傳 (結果或 None, 說明字串)。

    任何失敗（未登錄、逾時、網路錯誤、圖台回查無）一律回 None＋原因，由呼叫端
    決定 fallback，不在這裡吞掉錯誤也不在這裡讓整條產線硬停——縣市圖台是「優先」
    不是「唯一」，其暫時不可用不該讓 build_context 整個失敗。
    """
    try:
        interpreter = paths.interpreter_for("urbanplan_fetch.py")
    except DataPathError as e:
        return None, f"直譯器未登錄：{e}"

    script = paths.sibling_script("urbanplan_fetch.py")
    xmin, ymin, xmax, ymax = _bbox_with_margin(site.geom, 60.0)
    out_dir = tmp_dir / "縣市圖台"
    cmd = [
        interpreter, str(script),
        "--county", county,
        "--bbox", str(xmin), str(ymin), str(xmax), str(ymax),
        "--out", str(out_dir),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
        )
    except subprocess.TimeoutExpired:
        return None, f"{county} 圖台逾時（90 秒）"
    except OSError as e:
        return None, f"{county} 圖台呼叫失敗：{type(e).__name__}: {e}"

    shp = out_dir / "都市計畫_縣市圖台.shp"
    if proc.returncode != 0 or not shp.exists():
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        reason = tail[-1] if tail else f"exit={proc.returncode}"
        return None, f"{county} 圖台查無資料或呼叫失敗（{reason}）"

    try:
        gdf = gpd.read_file(shp)
    except Exception as e:  # noqa: BLE001
        return None, f"{county} 圖台輸出讀取失敗：{type(e).__name__}: {e}"
    if gdf.empty:
        return None, f"{county} 圖台查詢範圍內無都市計畫分區"
    return gdf, f"{county} 圖台查得 {len(gdf)} 筆"


def _zone_value(row, *fields: str) -> str:
    for f in fields:
        v = row.get(f)
        if v is not None and str(v).strip() and str(v).strip().lower() != "nan":
            return str(v).strip()
    return ""


_ROAD_ZONE_HINT = "道"  # 涵蓋「道路用地」「快速道路用地」及圖台簡稱「道」
_TOUCHING_THRESHOLD_M = 2.0  # 視為與基地相鄰（考慮浮點與線化誤差留一點餘裕）


def _approx_strip_width(geom: BaseGeometry) -> float:
    """局部寬度粗估：取最小旋轉外接矩形（minimum rotated rectangle）較短一邊。

    ★ 試過「2×面積/周長」（對長寬比夠大的狹長矩形才會逼近寬度；長寬比不夠大
    時公式其實是調和平均數 `LW/(L+W)`，會系統性低估——10m×40m 的矩形算出 8.0
    而非 10.0，2026-08-30 用合成矩形實測發現）。最小旋轉外接矩形沒有這個
    長寬比依賴，對任意矩形狀的道路截片都直接給出真實短邊。

    ★ 僅供初步檢核用（本產線『聯外道路檢核』的粗篩），不得作為『連接部分
    最小寬度』（審議規範十三點）等法定門檻的精確依據——那需要實測或
    CAD 圖面上的量測，且屬 ticket 02/06/07 的職責範圍。對非矩形、彎曲或
    T 字形路口截片仍會失真。
    """
    if geom is None or geom.is_empty:
        return 0.0
    mrr = geom.minimum_rotated_rectangle
    if mrr.geom_type != "Polygon":
        return 0.0
    coords = list(mrr.exterior.coords)
    if len(coords) < 4:
        return 0.0
    edge_lengths = [
        Point(coords[i]).distance(Point(coords[i + 1])) for i in range(min(2, len(coords) - 1))
    ]
    if not edge_lengths:
        return 0.0
    return round(min(edge_lengths), 1)


def _aggregate_composition(
    gdf: gpd.GeoDataFrame, site: Site, *, zone_fields: tuple[str, ...]
) -> tuple[dict, ...]:
    """周邊都市計畫分區組成與距離——依分區類型彙總筆數／總面積／最近距離。

    分區文字含「道」（道路用地／快速道路用地／圖台簡稱「道」）且與基地相鄰
    （距離 ≤ `_TOUCHING_THRESHOLD_M`）者，另外粗估緊鄰基地那一段的寬度
    （`臨接寬度概估_m`，見 `_approx_strip_width` 的方法與限制說明）——這是
    『聯外道路檢核（含連接部分寬度）』的資料來源，供基地分析報告使用。
    """
    if gdf is None or gdf.empty:
        return ()
    buckets: dict[str, dict] = {}
    edge_band = site.geom.buffer(15.0).difference(site.geom.buffer(-0.5))
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        zone = _zone_value(row, *zone_fields) or "（未標註分區）"
        dist = round(geom.distance(site.geom), 1)
        b = buckets.setdefault(
            zone, {"分區": zone, "筆數": 0, "面積_m2": 0.0, "最近距離_m": dist}
        )
        b["筆數"] += 1
        b["面積_m2"] += geom.area
        if dist < b["最近距離_m"]:
            b["最近距離_m"] = dist
        if _ROAD_ZONE_HINT in zone and dist <= _TOUCHING_THRESHOLD_M:
            local = geom.intersection(edge_band)
            if not local.is_empty:
                width = _approx_strip_width(local)
                prev = b.get("臨接寬度概估_m")
                if width > 0 and (prev is None or width < prev):
                    b["臨接寬度概估_m"] = width
    out = sorted(buckets.values(), key=lambda b: (b["最近距離_m"], -b["面積_m2"]))
    for b in out:
        b["面積_m2"] = round(b["面積_m2"], 1)
    return tuple(out)


def _community_anchors(
    gdf: gpd.GeoDataFrame, site: Site, *, zone_fields: tuple[str, ...], name_field: str
) -> list[Anchor]:
    """既有社區位置——以鄰近的住宅區／商業區分區作代理，非人口普查資料。"""
    if gdf is None or gdf.empty:
        return []
    out: list[Anchor] = []
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        zone = _zone_value(row, *zone_fields)
        if not _looks_residential_or_commercial(zone):
            continue
        dist = geom.distance(site.geom)
        if dist > _COMMUNITY_SEARCH_RADIUS_M:
            continue
        name = _zone_value(row, name_field) or zone
        out.append(Anchor(kind="既有社區", geom=geom.representative_point(), name=f"{name}（{zone}，約{dist:.0f}m）"))
    return out


def _road_anchors(site: Site, paths: DataPaths) -> tuple[list[Anchor], str | None]:
    """既有計畫道路端點——取『既有道路』圖層內、基地緩衝範圍內路段的兩端點。

    ★ 這裡是道路中心線圖層的真實端點（非近似），但兩端點是否恰好是與基地
    銜接的那一端未經幾何判定——ticket 07 使用前仍須自行篩選離基地最近者。
    """
    try:
        base = paths.layer("既有道路")
    except DataPathError as e:
        return [], f"既有道路圖層不可用：{e}"

    bbox = _bbox_with_margin(site.geom, _ANCHOR_SEARCH_RADIUS_M)
    out: list[Anchor] = []
    seen: set[tuple[float, float]] = set()
    for rel in _ROAD_SUB_SHPS:
        shp = base / rel
        if not shp.exists():
            continue
        try:
            g = gpd.read_file(shp, bbox=bbox)
        except Exception:  # noqa: BLE001 — 單一子圖層讀檔失敗不擋其他子圖層
            continue
        name_field = "RDNAME" if "RDNAME" in g.columns else ("ROADNAME" if "ROADNAME" in g.columns else None)
        for _, row in g.iterrows():
            geom = row.geometry
            if geom is None or geom.is_empty or geom.distance(site.geom) > _ANCHOR_SEARCH_RADIUS_M:
                continue
            coords = list(geom.coords) if geom.geom_type == "LineString" else None
            if not coords:
                continue
            name = str(row.get(name_field) or "").strip() if name_field else ""
            for pt in (coords[0], coords[-1]):
                key = (round(pt[0], 1), round(pt[1], 1))
                if key in seen:
                    continue
                seen.add(key)
                out.append(Anchor(kind="既有計畫道路", geom=Point(pt), name=name))
    return out, None


def _channel_anchors(site: Site, paths: DataPaths) -> tuple[list[Anchor], str | None]:
    """溝渠軸線——取『農田水利灌排』圖層內、基地緩衝範圍內的排水渠道中心線。"""
    try:
        base = paths.layer("農田水利灌排")
    except DataPathError as e:
        return [], f"農田水利灌排圖層不可用：{e}"

    shp = base / _CHANNEL_SUB_SHP
    if not shp.exists():
        return [], f"排水渠道子圖層不存在：{shp}"

    bbox = _bbox_with_margin(site.geom, _ANCHOR_SEARCH_RADIUS_M)
    try:
        g = gpd.read_file(shp, bbox=bbox)
    except Exception as e:  # noqa: BLE001
        return [], f"排水渠道讀檔失敗：{type(e).__name__}: {e}"

    out: list[Anchor] = []
    for _, row in g.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty or geom.distance(site.geom) > _ANCHOR_SEARCH_RADIUS_M:
            continue
        name = str(row.get("stn_cns") or row.get("sys_cls") or "").strip()
        out.append(Anchor(kind="溝渠", geom=geom, name=name))
    return out, None


# ---------------------------------------------------------------- 坡度

# 兩個必須逐字載明的口徑（slope_check.py 產出的 `口徑` 欄本身就是這兩句話，
# 這裡保留一份常數是為了：呼叫失敗、DEM 不可得而拿不到 slope_check 輸出時，
# 仍能把同樣的誠實聲明寫進 notes——不因為量不到坡度就連警語一起省略）。
SLOPE_METHOD_CAVEAT = (
    "條文判定單位為坵塊圖平均坡度（坵塊法）；本產線為 DEM 網格坡度（Horn 演算法），"
    "屬業界通用替代法，不等同坵塊法、不得取代實測地形測量"
)
SLOPE_DEM_CAVEAT = (
    "DEM 為 20 公尺網格且資料早於 2010，近年整地開挖不會反映，小尺度陡坡會被平滑掉"
)


def _dem_slope(site: Site, paths: DataPaths, tmp_dir: Path) -> tuple[float | None, str, list[str]]:
    """呼叫 `slope_check.py`（**必須**用 QGIS Python，subprocess）。

    DEM 不可得或呼叫失敗：`slope_pct=None`，notes 明示「需人工確認」且
    **明示預設走平地分支**——不得靜默假設坡度為 0。
    """
    dem_layer = paths.layers.get("全國DEM")
    if dem_layer is None or not dem_layer.exists:
        return None, "未取得", [
            "DEM 不可得（NAS 全國 20m DTM 未掛載或路徑失效）：坡度需人工確認，"
            "本次執行預設走平地分支（無法自動判斷坡度分級對建蔽容積分支的影響）。",
        ]

    try:
        interpreter = paths.interpreter_for("slope_check.py")
    except DataPathError as e:
        return None, "未取得", [f"坡度分級無法執行：{e}。需人工確認，本次執行預設走平地分支。"]

    script = paths.sibling_script("slope_check.py")
    site_shp = tmp_dir / "坡度輸入" / "site.shp"
    site_shp.parent.mkdir(parents=True, exist_ok=True)
    gpd.GeoDataFrame({"id": [1]}, geometry=[site.geom], crs=site.crs).to_file(site_shp)

    out_dir = tmp_dir / "坡度分級"
    cmd = [interpreter, str(script), "--joined", str(site_shp), "--out", str(out_dir), "--no-verify"]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
    except subprocess.TimeoutExpired:
        return None, "未取得", ["坡度分級逾時（180 秒）：需人工確認，本次執行預設走平地分支。"]
    except OSError as e:
        return None, "未取得", [
            f"坡度分級呼叫失敗（{type(e).__name__}: {e}）：需人工確認，本次執行預設走平地分支。"
        ]

    result_json = out_dir / "坡度分級.json"
    if proc.returncode != 0 or not result_json.exists():
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        reason = tail[-1] if tail else f"exit={proc.returncode}"
        return None, "未取得", [
            f"坡度分級執行失敗（{reason}）：需人工確認，本次執行預設走平地分支。"
        ]

    try:
        res = json.loads(result_json.read_text(encoding="utf-8"))
        slope_pct = float(res["坡度統計pct"]["平均"])
    except Exception as e:  # noqa: BLE001
        return None, "未取得", [
            f"坡度分級輸出解析失敗（{type(e).__name__}: {e}）：需人工確認，本次執行預設走平地分支。"
        ]

    notes = [SLOPE_METHOD_CAVEAT, SLOPE_DEM_CAVEAT]
    return slope_pct, "slope_check.py（DEM 網格坡度，Horn 演算法，全國20m DTM）", notes


# ---------------------------------------------------------------- 主入口


def build_context(site: Site, paths: DataPaths | None = None, *, use_county_api: bool = True) -> Context:
    """對位：都市計畫分區（含 Layer1/Layer2 之前的原始分區資料）、既有紋理錨點、坡度。

    `paths=None` 時（`--skip-path-check` 或呼叫端尚未載入資料層）誠實回一個
    全空 Context，不臆測——這是 ticket 01 立下、下游沿用至今的紀律。

    `use_county_api`：正式執行請維持預設 `True`（依 spec 資料源優先序，縣市圖台
    優先）。設為 `False` 僅供離線測試（不打網路）強制走本機 fallback；正式執行
    若要跳過縣市圖台，本函式仍會在 notes 留痕，不是安靜跳過。
    """
    if paths is None:
        return Context(
            zone_source="未取得",
            slope_pct=None,
            slope_source="未取得",
            notes=(
                "資料層路徑未提供（--skip-path-check 或呼叫端未載入），本次未執行對位，"
                "所有欄位均為空值，不得誤讀為『基地位於待判定區』",
            ),
        )

    notes: list[str] = []
    if not use_county_api:
        notes.append("本次執行停用縣市圖台查詢（use_county_api=False），直接採本機 fallback shp")

    with tempfile.TemporaryDirectory(prefix="landuse_context_") as tmp:
        tmp_dir = Path(tmp)

        county, local_plan_area, local_plan_no, local_gdf = _localize(site, paths)

        arcgis_gdf = None
        arcgis_note: str | None = None
        if use_county_api and county in STABLE_ARCGIS_COUNTIES:
            arcgis_gdf, arcgis_note = _fetch_arcgis(county, site, paths, tmp_dir)
        elif use_county_api and county is not None:
            arcgis_note = f"縣市『{county}』未列入本產線已驗證的圖台清單，退回本機 shp"
        elif use_county_api and county is None:
            arcgis_note = "本機 fallback shp 無法判定基地所屬縣市，退回本機 shp 之分區判讀"

        if arcgis_gdf is not None:
            zone_source = _ARCGIS_ZONE_SOURCE
            zone_gdf = arcgis_gdf
            zone_fields = ("ZONE", "ZONE_USE")
            name_field = "PLAN_AREA"
            hit = _pick_containing_or_largest(arcgis_gdf, site.geom)
            api_plan_area = (str(hit.get("PLAN_AREA") or "").strip() or None) if hit is not None else None
            api_plan_no = (str(hit.get("PLAN_NO") or "").strip() or None) if hit is not None else None
            # ★ 本機 shp 的 `name` 欄是都市計畫「計畫名稱」本身；部分縣市圖台的
            #   PLAN_AREA 實際映到行政區代碼而非計畫名稱（如臺南市 fields 表
            #   `"PLAN_AREA": "SC_AREACOD"`，實測回「南區」這類行政區名，不是
            #   「臺南市主要計畫」）——2026-08-30 以真實臺南座標實測發現。
            #   計畫「名稱」以本機 shp 為準，圖台結果留不到就退回本機；圖台的
            #   ZONE/ZONE_USE/BCR/FAR（本產線真正要精度的部分）仍優先採圖台。
            plan_area = local_plan_area or api_plan_area
            plan_no = api_plan_no or local_plan_no
        elif local_gdf is not None and not local_gdf.empty:
            zone_source = _LOCAL_ZONE_SOURCE
            zone_gdf = local_gdf
            zone_fields = (_LOCAL_ZONE_FIELD, "zone_s")
            name_field = _LOCAL_NAME_FIELD
            plan_area, plan_no = local_plan_area, local_plan_no
            prefix = f"{arcgis_note}。" if arcgis_note else ""
            notes.append(
                prefix + "周邊都市計畫分區採本機 2019 舊版、粗版 shp"
                "（`全台都市計畫土地使用分區.shp`）——截角與細長道路精度不足，"
                "涉及『連接部分寬度≥30公尺』等幾何門檻請人工覆核，不得直接採信本次自動判定"
            )
        else:
            zone_source = "未取得"
            zone_gdf = None
            zone_fields = ()
            name_field = ""
            plan_area, plan_no = local_plan_area, local_plan_no
            if arcgis_note:
                notes.append(arcgis_note)
            notes.append("周邊都市計畫分區查無資料（基地可能不在都市計畫區內，或超出圖資涵蓋範圍）")

        neighbor_zones = (
            _aggregate_composition(zone_gdf, site, zone_fields=zone_fields) if zone_gdf is not None else ()
        )

        anchors: list[Anchor] = []
        road_anchors, road_note = _road_anchors(site, paths)
        anchors.extend(road_anchors)
        if road_note:
            notes.append(road_note)
        elif not road_anchors:
            notes.append(f"基地 {_ANCHOR_SEARCH_RADIUS_M:.0f} 公尺範圍內查無既有計畫道路可供錨定")

        channel_anchors, channel_note = _channel_anchors(site, paths)
        anchors.extend(channel_anchors)
        if channel_note:
            notes.append(channel_note)
        elif not channel_anchors:
            notes.append(f"基地 {_ANCHOR_SEARCH_RADIUS_M:.0f} 公尺範圍內查無溝渠資料可供錨定")

        if zone_gdf is not None:
            comm = _community_anchors(zone_gdf, site, zone_fields=zone_fields, name_field=name_field)
            anchors.extend(comm)
            if not comm:
                notes.append(
                    f"基地 {_COMMUNITY_SEARCH_RADIUS_M:.0f} 公尺範圍內查無可辨識既有社區（住宅區／商業區）分區"
                )

        if plan_area is None:
            notes.append("未能判定基地所屬都市計畫區與計畫案號，需人工確認")
        elif plan_no is None:
            notes.append(f"都市計畫區已判定為「{plan_area}」，但查無計畫案號，需人工確認")

        slope_pct, slope_source, slope_notes = _dem_slope(site, paths, tmp_dir)
        notes.extend(slope_notes)

    return Context(
        plan_area=plan_area,
        plan_no=plan_no,
        zone_source=zone_source,
        neighbor_zones=neighbor_zones,
        anchors=tuple(anchors),
        slope_pct=slope_pct,
        slope_source=slope_source,
        notes=tuple(n for n in notes if n),
    )
