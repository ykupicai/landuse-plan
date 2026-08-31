# -*- coding: utf-8 -*-
"""build_context 接縫 — 對位：都市計畫分區、既有紋理錨點、坡度。

**ticket 04** 實作，**2026-08-31 依 Opus code-review 修正**。資料源優先序
（不可自行調換，寫死於 spec／CLAUDE.md，道路一項已依 review 結論更正）：

    分區判讀：      ① 縣市都發局 ArcGIS 圖台（`urbanplan_fetch.py`，系統 Python，
                    subprocess 呼叫）② 查無或未登錄縣市時 fallback 本機
                    2019 舊版粗版 shp，且必須在 notes／報告標示版本與精度限制
    道路資料：      **一律走本機 shp**（都市計畫分區的道路用地多邊形 ＋
                    `2021 國道省道以外道路` 既有道路中心線圖層），**不依賴圖台**。
                    ★ 這條是 review 對 spec 原文的更正：spec 原稱「圖台優先」對
                    分區判讀成立，對道路不成立——實測臺南／臺北兩縣市的圖台服務
                    （逐宗地分區層 `MergePlanUseZoning`／`UrbanPlan2`）對「道」類
                    分區皆回 0 筆，因為計畫道路不是宗地、不在該類圖層內。若沿用
                    「圖台優先」去讀道路，會讓報告顯示「查無臨接道路」而實際上
                    基地明明臨路——本機 shp 才有道路用地多邊形。
    坡度：          `slope_check.py`（Horn 演算法、全國 20m DTM），**必須**用
                    QGIS Python subprocess 呼叫；DEM 不可得或呼叫失敗時
                    `slope_pct=None`，明示「需人工確認、預設走平地分支」

刻意不給預設值：一個假的「平地、無錨點」Context 會讓下游安靜地跑完並產出看似
正常的結果。空值加上 notes 才會讓使用者知道這次執行少了什麼。

跨 repo 一律 subprocess ＋ 檔案交換，不 import `大量圖資轉換工具` 的模組
（該專案的 osgeo 依賴與本產線的雙直譯器安排見 CLAUDE.md／paths.py）。
"""
from __future__ import annotations

import functools
import json
import subprocess
import tempfile
from pathlib import Path

import geopandas as gpd
import yaml
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry

from .paths import DataPathError, DataPaths
from .seams import Anchor, Context, Site

# ---------------------------------------------------------------- 縣市判定

# `全台都市計畫土地使用分區.shp` 的 `name_c` 欄第一碼 → 縣市。
#
# ★ provenance：這不是內政部公告的官方對照表，是本票在該 shp 全表 201,327 筆
#   （430 種 (name_c, name) 組合）上，逐一比對計畫名稱中可辨識的地名（鄉鎮市區、
#   水庫、科學園區等）反推出來的——約 1/3 的計畫名稱本身就帶縣市全名可直接核對
#   （如「基隆市主要計畫」），其餘以台灣地理常識核對地名所屬縣市。25 個出現
#   過的字碼全數核對過，且經 code-review 以全表覆核確認完整正確。B/L 同為
#   臺中市、D/R 同為臺南市、E/S 同為高雄市，是 2010 年直轄市合併前舊縣市各自
#   編碼、合併後未重編的緣故（如 L=舊臺中縣轄區的大甲/后里/石岡、R=舊臺南縣
#   轄區的永康/歸仁/關廟）。
#
# 若日後改版字碼有異動、或新增縣市使不再落在此表，county 會落回 None——
# 不會靜默對到錯的縣市。啟動時另以 `_validate_name_code_table()` 核對本表的
# 值是否都在 `county_registry.yaml` 登錄的 22 縣市名單內，防止手誤打錯字。
_NAME_CODE_COUNTY = {
    "A": "臺北市", "B": "臺中市", "C": "基隆市", "D": "臺南市", "E": "高雄市",
    "F": "新北市", "G": "宜蘭縣", "H": "桃園市", "I": "嘉義市", "J": "新竹縣",
    "K": "苗栗縣", "L": "臺中市", "M": "南投縣", "N": "彰化縣", "O": "新竹市",
    "P": "雲林縣", "Q": "嘉義縣", "R": "臺南市", "S": "高雄市", "T": "屏東縣",
    "U": "花蓮縣", "V": "臺東縣", "W": "金門縣", "X": "澎湖縣", "Z": "連江縣",
}


def _normalize_county(name: str | None) -> str | None:
    """「台」→「臺」正規化。沿用 `county_registry.yaml` `_meta` 記載的既有慣例：
    地籍 shp 檔名用「台」，該檔 `counties` 鍵一律用「臺」。本模組所有縣市字串
    （`_NAME_CODE_COUNTY`、`STABLE_ARCGIS_COUNTIES`）皆已用「臺」，這裡是防禦性
    正規化——避免任何未來資料源回傳「台」系寫法時比對失敗。
    """
    if not name:
        return name
    return name.replace("台", "臺")


class CountyTableError(RuntimeError):
    """`_NAME_CODE_COUNTY` 的值與 `county_registry.yaml` 登錄的縣市名單對不上。硬錯。"""


@functools.lru_cache(maxsize=8)
def _validate_name_code_table(sibling_repo: str) -> None:
    """啟動時校驗：`_NAME_CODE_COUNTY` 的每個縣市值都必須在
    `county_registry.yaml` 的 `counties` 鍵集合內——把「反推表」降級為
    「反推＋權威校驗」，不在名單內即硬錯（不會是靜默的手誤打錯字）。

    以 `lru_cache` 包一層：同一次程序執行內只讀一次 yaml，不因為
    `build_context()` 被呼叫多次（測試套件常見）就重複讀檔。
    """
    registry_path = Path(sibling_repo) / "config" / "county_registry.yaml"
    if not registry_path.exists():
        raise CountyTableError(f"找不到縣市權威名單：{registry_path}")
    doc = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    known_counties = set((doc or {}).get("counties") or {})
    if not known_counties:
        raise CountyTableError(f"{registry_path} 讀不到 counties 鍵，無法校驗。")
    bad = {v for v in _NAME_CODE_COUNTY.values() if v not in known_counties}
    if bad:
        raise CountyTableError(
            f"_NAME_CODE_COUNTY 內有縣市值不在 {registry_path} 的權威名單內：{sorted(bad)}。"
            "這代表反推表可能打錯字或該縣市已改制，不得沿用——請核對後修正。"
        )


# `urbanplan_fetch.py` 已實測打通、可自動嘗試的縣市。
#
# ★ 2026-08-31 code-review 後擴充：原僅列 5 縣市（PROJECT_STATUS.md 當時的
#   「已實測」清單），漏了新北市／花蓮縣——這兩縣在 urbanplan_fetch.py 內部
#   COUNTY 登錄表**並未標 unstable**（只有新竹縣標 unstable），且本次已用
#   真實座標實跑成功（新北板橋一帶 62 筆、花蓮市一帶 87 筆）。新竹縣仍**不**
#   列入——urbanplan_fetch.py 明白記載其 token 為「短期輪替＋執行時 JS 動態
#   注入」，靜態自動化不穩定，這不是本產線可以繞過的限制。
#
# 新增縣市前請先依 CLAUDE.md「新接一支 sibling 腳本先實跑確認」的同一紀律
# 核實後才擴充此清單，不要只憑 urbanplan_fetch.COUNTY 有登錄就假設能用
# （新竹縣就是反例）。
STABLE_ARCGIS_COUNTIES = ("臺南市", "高雄市", "彰化縣", "桃園市", "臺北市", "新北市", "花蓮縣")

# 周邊都市計畫分區查詢的 bbox 外擴半徑（公尺）。
#
# ★ 阻擋級 bug 修正（2026-08-31 code-review）：原本寫死 60.0，但既有社區偵測
#   用 `_COMMUNITY_SEARCH_RADIUS_M=500.0` 判斷真實距離——60m 的查詢窗根本
#   不可能包含 500m 外的圖徵，「500 公尺服務圈把基地外既有社區計入」（spec
#   明定，ticket 08 要用）在 60m 窗下是死碼，永遠算不到窗外的既有社區。
#   改為兩者取大，確保只要圖徵的最近點落在 `_COMMUNITY_SEARCH_RADIUS_M` 內，
#   它的 bounding box 必然與查詢 bbox 相交（bbox 是粗篩，真正的距離判斷仍在
#   `_community_anchors()` 用真實幾何距離做，這裡只是不能讓粗篩窗口先把它濾掉）。
_ZONING_QUERY_MARGIN_M = max(500.0, 60.0)

_LOCAL_ZONE_FIELD = "zone"          # 本機 fallback shp 的分區欄（完整名稱，非簡稱）
_LOCAL_NAME_FIELD = "name"          # 本機 fallback shp 的都市計畫區名欄
_LOCAL_ZONE_SOURCE = "本機shp(2019舊版、粗版)"
_ARCGIS_ZONE_SOURCE = "縣市圖台"
_LOCAL_ROAD_SOURCE = "本機都市計畫分區shp（道路，不依賴縣市圖台——見模組說明）"


def _han_char_count(s: str) -> int:
    """字串中屬於中日韓表意文字（CJK Unified Ideographs）的字數。"""
    return sum(1 for ch in s if "一" <= ch <= "鿿")


def _zone_value(row, *fields: str) -> str:
    """從候選欄位中取『看起來最完整』的值——以**漢字字數**（非原始字串長度）
    為代理指標。

    ★ code-review 抓到：原本「取第一個非空欄位」在跨縣市圖台上會選錯欄——
    臺南市圖台 ZONE(NAME)＝簡稱「住五-2」、ZONE_USE(LAYER)＝全名「住宅區」；
    臺北市圖台 ZONE(使用分區)＝全名「第二種住宅區」、ZONE_USE(分區簡稱)＝簡稱
    「住2」——兩個縣市的「哪個欄位是全名」剛好相反，寫死取 ZONE 或寫死取
    ZONE_USE 對其中一邊必然是錯的。

    ★ 第一版改用「取原始字串長度較長者」，**在真實資料上就錯了**：臺南市
    「住五-2」原始字串長度 4（住、五、-、2）比「住宅區」的 3 還長，因為
    連字號與阿拉伯數字把字串撐長，卻沒有增加語意——選出「住五-2」會讓
    `_looks_residential_or_commercial` 找不到「住宅」字樣而誤判為非住宅
    （2026-08-31 補測時以真實臺南資料實測發現，是修 S8 時同一批問題裡
    自己引入的新 bug）。改成只數**漢字**字數（中文數字算漢字，阿拉伯數字、
    連字號、英文字母不算）：「住宅區」3 個漢字 > 「住五-2」2 個漢字（住、五），
    「第二種住宅區」6 個漢字 > 「住2」1 個漢字（住），兩個方向都選對。
    本機 shp 的 `zone`（全名）／`zone_s`（簡稱）亦符合此規律。原本為了
    『補救選錯欄位』另外加的簡稱樣式正則（`住/商` 開頭接數字）已隨此修正
    一併移除——選對欄位後全名裡本來就有「住宅」「商業」字樣，不需要再猜
    簡稱樣式。
    """
    best = ""
    for f in fields:
        v = row.get(f)
        if v is None:
            continue
        sv = str(v).strip()
        if not sv or sv.lower() == "nan":
            continue
        if _han_char_count(sv) > _han_char_count(best):
            best = sv
    return best


def _looks_residential_or_commercial(zone: str) -> bool:
    return any(h in zone for h in ("住宅", "商業"))


# 道路辨識：contains-based include／exclude，不是精確白名單——本機 2019 shp
# 實測「zone」欄含「道」的唯一值超過 300 種（道路兼供河川使用、道路用地(兼供
# 高速公路使用)……真實圖資的道路用地慣用「兼供 XX 使用」大量組合命名，窮舉
# 白名單不可行）。
#
# ★ code-review 抓到：原本用單字「道」比對，會誤收「人行步道用地」（步道≠
#   道路，2m 人行步道被印在『聯外道路檢核』下會給人快性不通過的印象）與
#   「鐵路用地兼供道路使用」（鐵路用地被當合格聯外，快性通過）。改成兩階段：
#   ①含「道路」或「公路」二字（比單字「道」更精準——「人行步道用地」不含
#   「道路」二字連續出現，「行人專用道」同理；「高速公路用地」不含「道路」
#   但含「公路」，仍要收）②再排除含「鐵路」者（鐵路用地即使兼供道路使用，
#   其主要性質是鐵路用地，不應被當作聯外道路的寬度依據）。
#
# ★ ticket 04b 補「國道／省道／縣道／市道／鄉道」五詞。依據：衍古
#   `cadastral-map-pipeline` SKILL 記載的既有缺口——原關鍵字表只認含「道路」
#   「公路」的名稱，**單「道」字結尾的「國道／省道」接不到**，實測造成基地東側
#   緊鄰省道、距離 0 m 卻算出「不臨路」。加這五詞不會誤收既有測試守著的反例
#   （「人行步道用地」「行人專用道」「鐵路用地兼供道路使用」皆仍為 False）。
_ROAD_INCLUDE_HINTS = ("道路", "公路", "國道", "省道", "縣道", "市道", "鄉道")
_ROAD_EXCLUDE_HINTS = ("鐵路",)


def _looks_like_road(zone: str) -> bool:
    if not zone:
        return False
    if any(h in zone for h in _ROAD_EXCLUDE_HINTS):
        return False
    return any(h in zone for h in _ROAD_INCLUDE_HINTS)


# 既有紋理錨點搜尋半徑（公尺）。ticket 07 才會真正拿這些錨點做硬約束，這裡先給
# 保守值走通鏈路；若日後 07 發現半徑不夠涵蓋真實案例，回頭調這裡並記錄理由。
_ANCHOR_SEARCH_RADIUS_M = 300.0
_COMMUNITY_SEARCH_RADIUS_M = 500.0  # 與 spec 公設效益服務圈半徑一致，非巧合

# 既有道路／溝渠圖層在 `大量圖資轉換工具` 內的相對子路徑。這是與 sibling repo
# 內部資料夾結構的耦合（PROJECT_STATUS.md 已知風險 5 的同一類），該專案改資料夾
# 結構這裡就要跟著改。
_ROAD_SUB_SHPS = ("道路/市區道路(路街).shp", "道路/市區道路(巷弄).shp")

# ★ ticket 04b：灌溉渠道與排水渠道**分開**（法規意義不同，見 `seams.Channel`）。
#   初版只讀排水渠道，且把它標成「溝渠」。
_CHANNEL_SUB_SHPS = (
    ("灌溉渠道", "農田/灌溉渠道.shp"),
    ("排水渠道", "農田/排水渠道.shp"),
)

# 渠道名稱欄位優先序，以及**禁用**欄位。
#
# ★★ `stn_cns` 是農田水利會「工作站」名稱。初版拿它當渠道名，導致善化案 31 個
#    錨點全叫「善化站」。這個常數存在的目的就是讓那個錯誤有名字、可被測試守住。
_CHANNEL_NAME_FIELDS = ("sys_cns",)
_CHANNEL_CLASS_FIELDS = ("sys_cls", "sys_type")
FORBIDDEN_CHANNEL_NAME_FIELDS = ("stn_cns", "stn", "mng_cns", "ia_cns", "grp_cns", "rot_cns")
UNNAMED_ANCHOR = "無名"


def _first_field(row, fields: tuple[str, ...]) -> str:
    for f in fields:
        v = str(row.get(f) or "").strip()
        if v and v.lower() != "nan":
            return v
    return ""


def _channel_name(row, *, with_class: bool = False) -> str:
    """渠道名稱：只取 `sys_cns`，無值時標「無名」。**絕不**回退到 `stn_cns`。"""
    name = _first_field(row, _CHANNEL_NAME_FIELDS)
    if not name:
        return UNNAMED_ANCHOR
    if with_class:
        cls = _first_field(row, _CHANNEL_CLASS_FIELDS)
        return f"{name}（{cls}）" if cls else name
    return name

# 局部寬度粗估的緩衝帶寬度（公尺）。
#
# ★ code-review 實測抓到兩個方向都危險的失真：原本 15.0（=善化 Layer 2「連接
#   計畫道路≥15公尺」門檻本身）會把 20m 寬道路攔腰截斷算成 15.0——剛好等於
#   門檻，會給「恰好壓線過關」的錯覺；改大到遠高於任何現行門檻（三十四點
#   30m、Layer2 常見 15m），寬路才不會被緩衝帶本身的寬度限制住。
_STRIP_WIDTH_BAND_M = 45.0
_TOUCHING_THRESHOLD_M = 2.0  # 視為與基地相鄰（考慮浮點與線化誤差留一點餘裕）
_STRIP_WIDTH_MIN_ASPECT = 3.0     # 長寬比門檻：低於此值形狀太接近方形，不給數字
_STRIP_WIDTH_MIN_CONVEXITY = 0.9  # 凸度門檻：低於此值視為轉角/L形等複雜幾何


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
    county = _NAME_CODE_COUNTY.get(code[:1]) if code else None
    return _normalize_county(county)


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


def _distinct_plan_names_intersecting(
    gdf: gpd.GeoDataFrame, site_geom: BaseGeometry, name_field: str
) -> list[str]:
    """基地實際相交（非僅 bbox）的圖徵中，有幾個相異的都市計畫區名稱。

    ★ ticket 03 才會處理跨計畫區基地的 Layer 2 合併邏輯（S18，本票不做）；
    這裡只負責偵測並回報，不做任何合併或選擇——>1 個相異名稱時，呼叫端必須
    把這件事**硬警示**寫進 notes，因為目前只會載入其中一份 Layer 2，另一份
    加碼規定會被完全略過而不自知。
    """
    if gdf is None or gdf.empty:
        return []
    names: set[str] = set()
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        if not geom.intersects(site_geom):
            continue
        v = str(row.get(name_field) or "").strip()
        if v and v.lower() != "nan":
            names.add(v)
    return sorted(names)


def _localize(
    site: Site, paths: DataPaths
) -> tuple[str | None, str | None, gpd.GeoDataFrame | None, str | None]:
    """先用本機 fallback shp 判定『基地大概在哪個縣市＋計畫名稱』，供決定要不要
    嘗試縣市圖台、以及道路資料一律採用的基礎——不代表分區組成最終數字必然採用
    本機 shp（縣市圖台查得到時，分區組成仍以圖台為準；道路一律用本機，見模組
    說明）。

    回傳 (county, plan_area, local_gdf, cross_plan_warning)。
    """
    bbox = _bbox_with_margin(site.geom, _ZONING_QUERY_MARGIN_M)
    local_gdf = _read_local_zoning(paths, bbox)
    if local_gdf is None or local_gdf.empty:
        return None, None, local_gdf, None

    cross_plan_warning = None
    distinct_names = _distinct_plan_names_intersecting(local_gdf, site.geom, _LOCAL_NAME_FIELD)
    if len(distinct_names) > 1:
        cross_plan_warning = (
            f"⚠ 基地同時與 {len(distinct_names)} 個相異都市計畫區相交："
            f"{distinct_names}——本函式僅回傳其中一個 plan_area，只會載入一份 "
            "Layer 2 加碼規定，另一份的加碼規定完全不會被檢核（無聲的門檻遺漏）。"
            "跨計畫區基地的正確處理方式待 ticket 03 定案，此為 ticket 04 範圍內"
            "能做的最大程度：偵測並硬警示，不臆測合併規則。"
        )

    hit = _pick_containing_or_largest(local_gdf, site.geom)
    if hit is None:
        return None, None, local_gdf, cross_plan_warning

    county = _county_for_local_row(hit)
    plan_area = str(hit.get(_LOCAL_NAME_FIELD) or "").strip() or None
    return county, plan_area, local_gdf, cross_plan_warning


def _fetch_arcgis(
    county: str, site: Site, paths: DataPaths, tmp_dir: Path
) -> tuple[gpd.GeoDataFrame | None, str]:
    """呼叫 `urbanplan_fetch.py`（系統 Python，subprocess）查**分區**資料。

    ★ 不用於道路——見模組說明。任何失敗（未登錄、逾時、網路錯誤、圖台回
    查無）一律回 None＋原因，由呼叫端決定 fallback，不在這裡吞掉錯誤也不在
    這裡讓整條產線硬停——縣市圖台是「優先」不是「唯一」，其暫時不可用不該讓
    build_context 整個失敗。
    """
    try:
        interpreter = paths.interpreter_for("urbanplan_fetch.py")
    except DataPathError as e:
        return None, f"直譯器未登錄：{e}"

    script = paths.sibling_script("urbanplan_fetch.py")
    xmin, ymin, xmax, ymax = _bbox_with_margin(site.geom, _ZONING_QUERY_MARGIN_M)
    out_dir = tmp_dir / f"縣市圖台_{county}"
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


def _fetch_arcgis_any_stable_county(
    site: Site, paths: DataPaths, tmp_dir: Path
) -> tuple[gpd.GeoDataFrame | None, str | None, list[str]]:
    """本機 2019 shp 判不出縣市時（例如基地座落在 2019 版之後新訂的都市計畫區、
    或本機 shp 剛好在這個位置沒有圖徵），仍不該直接放棄縣市圖台——那正是最
    需要現行版圖台的情況（本機 2019 舊資料在這裡本來就沒有東西可比對）。

    依序嘗試每個已驗證縣市，第一個查得到資料的即採用。回傳
    (成功的 gdf 或 None, 採用的縣市或 None, 各縣市嘗試結果說明列表)。
    """
    attempts: list[str] = []
    for county in STABLE_ARCGIS_COUNTIES:
        gdf, note = _fetch_arcgis(county, site, paths, tmp_dir)
        attempts.append(note)
        if gdf is not None:
            return gdf, county, attempts
    return None, None, attempts


def _approx_strip_width(geom: BaseGeometry) -> float | None:
    """局部寬度粗估：取最小旋轉外接矩形（minimum rotated rectangle）較短一邊，
    但**只在形狀近似單一凸矩形、且長寬比夠大時才給數字**，否則回 `None`。

    ★ code-review 合成實測抓到兩個方向都危險的失真，且原 docstring 只講
    「會失真」沒講方向與量級——這裡把兩個失敗模式與現在的處理方式都寫清楚：

    1. **轉角地形（L 形）會高估**：基地位於兩條道路交角、緊鄰段落沿基地邊界
       彎折成 L 形時，L 形的最小旋轉外接矩形會把兩段道路的跨距一起框進去，
       算出的「短邊」遠大於任一段道路的實際寬度——實測 8m 道路在 L 形轉角
       量出 108.0（高估 13.5 倍）。農業區變更案基地位於角地是常見型態，不是
       邊角案例。**處理方式**：先做凸度檢查（本身面積 / 凸包面積），
       低於 `_STRIP_WIDTH_MIN_CONVEXITY` 視為轉角／複雜幾何，回 `None`。
    2. **寬路可能被緩衝帶截頂**：緩衝帶（`_STRIP_WIDTH_BAND_M`）若小於道路
       實際寬度，量出的寬度會被緩衝帶寬度封頂，且封頂值不會超過緩衝帶寬度
       ——若緩衝帶剛好等於某個法定門檻（初版用 15.0，恰好是善化 Layer 2
       的門檻值），會給「恰好壓線過關」的錯覺。**處理方式**：緩衝帶已放大到
       45m（遠高於三十四點 30m、常見 Layer2 15m 門檻），且加上長寬比檢查
       （沿基地邊界的長度須為寬度的 `_STRIP_WIDTH_MIN_ASPECT` 倍以上）——
       長寬比不足時形狀可能不是簡單狹長道路截片，回 `None` 而非給一個可能
       被緩衝帶邊界影響的數字。

    ★ 這是本產線『聯外道路檢核』的粗篩，**不得作為**『連接部分最小寬度』
    （審議規範十三點）或『連接計畫道路寬度』（Layer 2 常見加碼項）等法定
    門檻的精確依據——那需要實測或 CAD 圖面上的量測，屬 ticket 02/06/07 的
    職責範圍。凡是形狀複雜、轉角、或長寬比不足的情形，一律回 `None`（『需
    人工量測』），沒有『可能失真的數字』這個中間狀態——要嘛有把握的估計，
    要嘛不提供。
    """
    if geom is None or geom.is_empty:
        return None
    if geom.geom_type != "Polygon":
        return None  # MultiPolygon＝緩衝帶內有不相連的多段道路截片，形狀複雜

    convex = geom.convex_hull
    if convex.area <= 0:
        return None
    convexity = geom.area / convex.area
    if convexity < _STRIP_WIDTH_MIN_CONVEXITY:
        return None  # 轉角／L 形等非凸形狀

    mrr = geom.minimum_rotated_rectangle
    if mrr.geom_type != "Polygon":
        return None
    coords = list(mrr.exterior.coords)
    if len(coords) < 4:
        return None
    edge_lengths = [
        Point(coords[i]).distance(Point(coords[i + 1])) for i in range(min(2, len(coords) - 1))
    ]
    if not edge_lengths or min(edge_lengths) <= 0:
        return None
    width, length = min(edge_lengths), max(edge_lengths)
    if length / width < _STRIP_WIDTH_MIN_ASPECT:
        return None  # 長寬比不足，形狀可能不是簡單長條，不確定短邊就是「寬度」

    return round(width, 1)


def _aggregate_composition(
    gdf: gpd.GeoDataFrame,
    site: Site,
    *,
    zone_fields: tuple[str, ...],
    source_label: str,
    only_roads: bool,
) -> tuple[dict, ...]:
    """周邊都市計畫分區組成與距離——依分區類型彙總筆數／總面積／最近距離。

    每列附上 `資料來源`（S2 要求：報告必須逐項標明該節資料來源，不得讓讀者
    以為道路也來自圖台）。`only_roads` 控制這次呼叫要不要納入道路類分區：
    - `only_roads=False`（一般分區組成）：**排除**道路類（`_looks_like_road`），
      避免「圖台其實沒有道路資料」被誤植為「圖台查無道路」這種假結論——
      道路一律由另一次 `only_roads=True` 呼叫（用本機 shp）補上。
    - `only_roads=True`（道路檢核專用，呼叫端固定傳本機 shp）：只收道路類，
      並且對與基地相鄰（距離 ≤ `_TOUCHING_THRESHOLD_M`）者粗估緊鄰基地那一段
      的寬度（`臨接寬度概估_m`，見 `_approx_strip_width`）。
    """
    if gdf is None or gdf.empty:
        return ()
    buckets: dict[str, dict] = {}
    edge_band = site.geom.buffer(_STRIP_WIDTH_BAND_M).difference(site.geom.buffer(-0.5))
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        zone = _zone_value(row, *zone_fields) or "（未標註分區）"
        is_road = _looks_like_road(zone)
        if is_road != only_roads:
            continue
        dist = round(geom.distance(site.geom), 1)
        b = buckets.setdefault(
            zone,
            {"分區": zone, "筆數": 0, "面積_m2": 0.0, "最近距離_m": dist, "資料來源": source_label},
        )
        b["筆數"] += 1
        b["面積_m2"] += geom.area
        if dist < b["最近距離_m"]:
            b["最近距離_m"] = dist
        if is_road and dist <= _TOUCHING_THRESHOLD_M:
            local = geom.intersection(edge_band)
            if not local.is_empty:
                width = _approx_strip_width(local)
                if width is not None:
                    prev = b.get("臨接寬度概估_m")
                    if prev is None or width < prev:
                        b["臨接寬度概估_m"] = width
                else:
                    b.setdefault("寬度需人工量測", True)
    out = sorted(buckets.values(), key=lambda b: (b["最近距離_m"], -b["面積_m2"]))
    for b in out:
        b["面積_m2"] = round(b["面積_m2"], 1)
    return tuple(out)


def _community_anchors(
    gdf: gpd.GeoDataFrame,
    site: Site,
    *,
    zone_fields: tuple[str, ...],
    name_field: str,
) -> list[Anchor]:
    """既有社區位置——以鄰近的住宅區／商業區分區作代理，非人口普查資料。

    ★ code-review 提醒：須排除基地自身所在的分區——若基地本身恰好落在某個
    住宅／商業分區內（例如錯誤輸入、或非典型案型），該分區會 100% 包含基地
    代表點，把它當『既有社區』等於拿基地指自己當鄰居。以「該分區是否包含
    基地代表點」排除。
    """
    if gdf is None or gdf.empty:
        return []
    own_point = site.geom.representative_point()
    out: list[Anchor] = []
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        if geom.contains(own_point):
            continue  # 基地自身所在分區，不是「既有」社區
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
    """渠道軸線——『農田水利灌排』圖層內、基地緩衝範圍內的**灌溉渠道與排水渠道**。

    ★★ ticket 04b 修兩個 ticket 04 的缺陷：

    1. **名稱不得取 `stn_cns`。** 那是農田水利會的「工作站」名稱，不是渠道名稱。
       初版取它，善化一帶所有渠道的工作站都是「善化站」，於是 31 個錨點**全叫
       「善化站」**——欄位有值、程式不報錯、報告印得出來，而識別資訊為零。
       正確欄位是 `sys_cns`（系統名稱，如「善化支線」「南幹線放水路_(善化)」）。
       無可用識別時標「無名」，不得留空字串（空字串在報表上看起來像沒有這個欄位）。
    2. **灌溉渠道與排水渠道分開。** 初版只讀排水渠道、且 kind 一律標「溝渠」。
       兩者法規意義完全不同：灌溉渠道依判讀規則不得作為開發區排水之受納水體
       （二十二點另要求原有水路功能應儘量維持），排水渠道才是候選。混為一類，
       等於把法規判斷的前提消滅掉。
    """
    try:
        base = paths.layer("農田水利灌排")
    except DataPathError as e:
        return [], f"農田水利灌排圖層不可用：{e}"

    bbox = _bbox_with_margin(site.geom, _ANCHOR_SEARCH_RADIUS_M)
    out: list[Anchor] = []
    problems: list[str] = []
    for kind, rel in _CHANNEL_SUB_SHPS:
        shp = base / rel
        if not shp.exists():
            problems.append(f"{kind}子圖層不存在：{shp}")
            continue
        try:
            g = gpd.read_file(shp, bbox=bbox)
        except Exception as e:  # noqa: BLE001
            problems.append(f"{kind}讀檔失敗：{type(e).__name__}: {e}")
            continue
        for _, row in g.iterrows():
            geom = row.geometry
            if geom is None or geom.is_empty or geom.distance(site.geom) > _ANCHOR_SEARCH_RADIUS_M:
                continue
            out.append(Anchor(kind=kind, geom=geom, name=_channel_name(row, with_class=True)))
    return out, ("；".join(problems) if problems else None)


def _planned_road_anchors(
    gdf: gpd.GeoDataFrame | None, site: Site, *, zone_fields: tuple[str, ...]
) -> list[Anchor]:
    """**計畫道路**錨點——都市計畫分區的道路用地多邊形，裁切至基地周邊。

    ★★ ticket 04b 補的缺口：ticket 04 的 31 個錨點裡**道路 0 個**。原因是
       `_road_anchors()` 只讀 `2021 國道省道以外道路` 的「市區道路（路街／巷弄）」
       子圖層，而該圖層在善化一帶為 **0 筆**——基地明明臨台1線。計畫道路的來源
       是都市計畫分區的道路用地多邊形，不是那個現況道路中心線圖層。
       而它「dissolve 成一筆 738,396 ㎡」不是放棄的理由：裁到基地周邊即可用。
    """
    if gdf is None or gdf.empty:
        return []
    clip = site.geom.buffer(_ANCHOR_SEARCH_RADIUS_M)
    out: list[Anchor] = []
    for _, row in gdf.iterrows():
        geom = row.geometry
        if geom is None or geom.is_empty:
            continue
        zone = _zone_value(row, *zone_fields)
        if not _looks_like_road(zone):
            continue
        piece = geom.intersection(clip)
        if piece.is_empty:
            continue
        name = _zone_value(row, _LOCAL_NAME_FIELD) or zone or "無名"
        out.append(Anchor(kind="計畫道路", geom=piece, name=f"{zone}（{name}）"))
    return out


# ---------------------------------------------------------------- 坡度

# 兩個必須逐字載明的口徑（slope_check.py 產出的 `口徑` 欄本身就是這兩句話，
# 這裡保留一份常數是為了：呼叫失敗、DEM 不可得而拿不到 slope_check 輸出時，
# 仍能把同樣的誠實聲明寫進 notes——不因為量不到坡度就連警語一起省略）。
#
# ★ code-review 提醒（S19）：`report.py` 不得另外硬寫一份一模一樣的字串——
# 那樣改一邊不會紅、只會靜靜漂移。`report.py` 直接 import 這兩個常數。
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

    ★ code-review 提醒（S13）：`--dem` 明確傳入 `config/data_paths.yaml` 登錄
    的路徑，不倚賴 `slope_check.py` 自己的內建預設值——兩者目前恰好相同，
    但若日後只改了 `data_paths.yaml`（本產線宣稱的單一真相來源）卻沒同步改
    `slope_check.py` 的內建預設，兩者會悄悄分岔，本產線卻毫無所覺。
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
    cmd = [
        interpreter, str(script),
        "--joined", str(site_shp),
        "--out", str(out_dir),
        "--dem", str(dem_layer.path),
        "--no-verify",
    ]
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
    優先——但僅適用於**分區**，道路一律走本機 shp，見模組說明）。設為 `False`
    僅供離線測試（不打網路）強制走本機 fallback；正式執行若要跳過縣市圖台，
    本函式仍會在 notes 留痕，不是安靜跳過。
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

    _validate_name_code_table(str(paths.sibling_repo))

    notes: list[str] = []
    if not use_county_api:
        notes.append("本次執行停用縣市圖台查詢（use_county_api=False），直接採本機 fallback shp")

    with tempfile.TemporaryDirectory(prefix="landuse_context_") as tmp:
        tmp_dir = Path(tmp)

        county, local_plan_area, local_gdf, cross_plan_warning = _localize(site, paths)
        if cross_plan_warning:
            notes.append(cross_plan_warning)

        arcgis_gdf = None
        arcgis_county_used: str | None = None
        arcgis_note: str | None = None
        if use_county_api and county is not None and county in STABLE_ARCGIS_COUNTIES:
            arcgis_gdf, arcgis_note = _fetch_arcgis(county, site, paths, tmp_dir)
            arcgis_county_used = county if arcgis_gdf is not None else None
        elif use_county_api and county is not None:
            arcgis_note = f"縣市『{county}』未列入本產線已驗證的圖台清單，退回本機 shp"
        elif use_county_api and county is None:
            # ★ code-review 修正（S7）：本機 2019 shp 判不出縣市，往往正是「這裡
            # 最需要現行版圖台」的情況（新訂都市計畫、本機舊資料在這個位置根本
            # 沒圖徵）——不能因為判不出縣市就直接放棄圖台，改為依序嘗試所有
            # 已驗證縣市。
            arcgis_gdf, arcgis_county_used, attempts = _fetch_arcgis_any_stable_county(site, paths, tmp_dir)
            if arcgis_gdf is None:
                arcgis_note = (
                    "本機 fallback shp 無法判定基地所屬縣市；已嘗試全部已驗證縣市圖台"
                    f"（{list(STABLE_ARCGIS_COUNTIES)}）均未查得資料：{'；'.join(attempts)}"
                )
            else:
                arcgis_note = f"本機 shp 判不出縣市，改嘗試全部已驗證縣市圖台後由「{arcgis_county_used}」查得資料"

        if arcgis_gdf is not None:
            zone_source = _ARCGIS_ZONE_SOURCE
            general_source_label = f"縣市圖台（{arcgis_county_used}）"
            zone_gdf, zone_fields = arcgis_gdf, ("ZONE", "ZONE_USE")
            name_field = "PLAN_AREA"
            hit = _pick_containing_or_largest(arcgis_gdf, site.geom)
            api_plan_area = (str(hit.get("PLAN_AREA") or "").strip() or None) if hit is not None else None
            # ★ 本機 shp 的 `name` 欄是都市計畫「計畫名稱」本身；部分縣市圖台的
            #   PLAN_AREA 實際映到行政區代碼而非計畫名稱（如臺南市 fields 表
            #   `"PLAN_AREA": "SC_AREACOD"`，實測回「南區」這類行政區名，不是
            #   「臺南市主要計畫」）——2026-08-30 以真實臺南座標實測發現。
            #   計畫「名稱」以本機 shp 為準，圖台結果留不到就退回本機；圖台的
            #   ZONE/ZONE_USE/BCR/FAR（本產線真正要精度的部分）仍優先採圖台。
            plan_area = local_plan_area or api_plan_area
        elif local_gdf is not None and not local_gdf.empty:
            zone_source = _LOCAL_ZONE_SOURCE
            general_source_label = _LOCAL_ZONE_SOURCE
            zone_gdf, zone_fields = local_gdf, (_LOCAL_ZONE_FIELD, "zone_s")
            name_field = _LOCAL_NAME_FIELD
            plan_area = local_plan_area
            prefix = f"{arcgis_note}。" if arcgis_note else ""
            notes.append(
                prefix + "周邊都市計畫分區（不含道路）採本機 2019 舊版、粗版 shp"
                "（`全台都市計畫土地使用分區.shp`）——精度不足，涉及幾何門檻請人工覆核，"
                "不得直接採信本次自動判定"
            )
        else:
            zone_source = "未取得"
            general_source_label = "未取得"
            zone_gdf, zone_fields = None, ()
            name_field = ""
            plan_area = local_plan_area
            if arcgis_note:
                notes.append(arcgis_note)
            notes.append("周邊都市計畫分區查無資料（基地可能不在都市計畫區內，或超出圖資涵蓋範圍）")

        # ★ S3 修正：計畫案號不提供可靠來源。實測：臺北圖台 PLAN_NO 映到
        #   `分區代碼`（回「R3」，那是第三種住宅區代碼非案號）、桃園映到
        #   `PUBNO`（分區簡稱）、花蓮映到變更案名稱；本機 shp 的 plan_c/plan_
        #   實測是變更案編號與變更案名稱（非空率 11%/47%，不是計畫案號）。
        #   沒有一個來源給得出真正的「計畫案號」，繼續輸出這些值會被使用者
        #   依 user story 4 直接引用進送審文件——一律留 None，改用 notes
        #   明講「本產線不提供，需人工查證」。
        plan_no = None
        notes.append(
            "計畫案號本產線不提供：各資料源實測回傳的是分區代碼／分區簡稱／變更案名稱"
            "（例如臺北圖台曾回「R3」——第三種住宅區的分區代碼，不是計畫案號），"
            "沒有一個來源可信，請人工查證正式計畫案號。"
        )

        general_rows = (
            _aggregate_composition(
                zone_gdf, site, zone_fields=zone_fields, source_label=general_source_label, only_roads=False
            )
            if zone_gdf is not None
            else ()
        )

        # ★ S2 修正：道路資料一律走本機 shp（`local_gdf`，_localize 已讀好），
        #   不論分區組成本次是否採用了縣市圖台——道路是計畫道路多邊形，不是
        #   逐宗地分區，臺南／臺北圖台服務對它是結構性零覆蓋。
        road_rows = (
            _aggregate_composition(
                local_gdf, site, zone_fields=(_LOCAL_ZONE_FIELD, "zone_s"),
                source_label=_LOCAL_ROAD_SOURCE, only_roads=True,
            )
            if local_gdf is not None
            else ()
        )
        neighbor_zones = general_rows + road_rows
        if local_gdf is None or local_gdf.empty:
            notes.append("道路資料（本機都市計畫分區shp）查無圖徵，無法檢核聯外道路")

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
        if not channel_anchors:
            notes.append(
                f"基地 {_ANCHOR_SEARCH_RADIUS_M:.0f} 公尺範圍內查無渠道資料可供錨定"
                "（灌溉渠道與排水渠道皆無）"
            )

        # ★ ticket 04b：計畫道路必須成為錨點。ticket 04 的 31 個錨點裡道路 0 個，
        #   而基地明明臨台1線——`_road_anchors` 讀的現況道路中心線圖層在善化一帶
        #   為 0 筆。道路是路網骨架的起點，不是生成後才加的約束。
        road_polys = _planned_road_anchors(local_gdf, site, zone_fields=(_LOCAL_ZONE_FIELD, "zone_s"))
        anchors.extend(road_polys)
        if not road_polys:
            notes.append(
                f"⚠ 基地 {_ANCHOR_SEARCH_RADIUS_M:.0f} 公尺範圍內查無**計畫道路用地**"
                "分區可供錨定（本機都市計畫分區 shp）——無計畫道路者本案型依"
                "審議規範十四點無法成立，請人工覆核圖資"
            )

        if zone_gdf is not None:
            comm = _community_anchors(zone_gdf, site, zone_fields=zone_fields, name_field=name_field)
            anchors.extend(comm)
            if not comm:
                notes.append(
                    f"基地 {_COMMUNITY_SEARCH_RADIUS_M:.0f} 公尺範圍內查無可辨識既有社區（住宅區／商業區）分區"
                )

        if plan_area is None:
            notes.append("未能判定基地所屬都市計畫區，需人工確認")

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
