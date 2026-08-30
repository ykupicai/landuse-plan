# -*- coding: utf-8 -*-
"""ticket 04 — 真實基地輸入與對位。

分三類：
1. `read_shp_or_gpkg()` 的健壯性（缺 CRS、非面幾何、座標系標錯）——合成資料，快、無網路。
2. `_aggregate_composition` / `_looks_residential_or_commercial` / `_approx_strip_width`
   等純函數的邊界情境——合成資料，快、無網路。
3. `build_context()` 對真實座標的端到端行為——用本機 `大量圖資轉換工具` 圖資（含一次
   QGIS subprocess 呼叫 slope_check.py，約需數秒至數十秒），以及一個會打縣市圖台
   即時 API 的測試（網路不可用時自動 skip，不當作測試失敗）。

真實座標（EPSG:3826）皆於 2026-08-30 以 `全台都市計畫土地使用分區.shp` 逐一核對
確實落在對應分區內，見本檔各 fixture 的註解。
"""
from __future__ import annotations

import geopandas as gpd
import pytest
from shapely.geometry import LineString, box

from landuse_plan.context import (
    SLOPE_DEM_CAVEAT,
    SLOPE_METHOD_CAVEAT,
    _aggregate_composition,
    _approx_strip_width,
    _looks_like_road,
    _looks_residential_or_commercial,
    _zone_value,
    build_context,
)
from landuse_plan.paths import load_data_paths
from landuse_plan.report import write_site_analysis
from landuse_plan.seams import Anchor, Context, Site
from landuse_plan.site import SiteReadError, read_site, read_shp_or_gpkg

# ---------------------------------------------------------------- fixtures：真實座標

# 南投(含南崗地區)都市計畫、住宅區內部代表點附近的 40×40m 小方塊（2026-08-30 以
# `geom.contains(box)` 核對成立）。南投縣不在 STABLE_ARCGIS_COUNTIES，用它測試
# 「本機 fallback」是全程無網路、確定性的。
_NANTOU_BOX = box(217343.54, 2645410.79, 217383.54, 2645450.79)

# 臺南市主要計畫、住宅區內部代表點附近的 40×40m 小方塊（同樣核對過 contains 成立）。
# 臺南市在 STABLE_ARCGIS_COUNTIES，用它測試「縣市圖台優先」的即時路徑。
_TAINAN_BOX = box(166331.93, 2540813.37, 166371.93, 2540853.37)


def _write_site_shp(tmp_path, geom, name="site.shp", crs="EPSG:3826"):
    p = tmp_path / name
    gdf = gpd.GeoDataFrame({"id": [1]}, geometry=[geom], crs=crs)
    gdf.to_file(p)
    return p


# ==================================================================== read_shp_or_gpkg


def test_shp單一多邊形面積正確(tmp_path):
    p = _write_site_shp(tmp_path, box(160000, 2500000, 160100, 2500100))
    site = read_site(p)
    assert site.area_m2 == pytest.approx(10_000.0)
    assert site.crs == "EPSG:3826"
    assert str(p.name) in site.source


def test_多筆面dissolve成單一基地(tmp_path):
    """用重疊方塊而非只共邊不重疊的方塊——後者對 naive `sum()` 也會算對，
    測不出「有沒有真的做 unary_union 去重疊」（T4，2026-08-31 code-review）。
    重疊區域被兩筆都涵蓋時，正確的 dissolve 面積 < 兩筆面積相加。
    """
    p = tmp_path / "multi.shp"
    a = box(160000, 2500000, 160060, 2500060)  # 面積 3600
    b = box(160050, 2500050, 160110, 2500110)  # 面積 3600，與 a 重疊 (160050,2500050)-(160060,2500060)＝100
    gdf = gpd.GeoDataFrame({"id": [1, 2]}, geometry=[a, b], crs="EPSG:3826")
    gdf.to_file(p)
    site = read_site(p)
    naive_sum = a.area + b.area
    correct_union = a.union(b).area
    assert correct_union < naive_sum, "測試前提：兩方塊必須真的重疊，否則測不出去重疊語意"
    assert site.area_m2 == pytest.approx(correct_union)
    assert site.area_m2 != pytest.approx(naive_sum)


def test_多圖層gpkg未指定圖層時必須硬錯(tmp_path):
    """S1 阻擋級 bug 回歸測試：GPKG 常見多圖層（`大量圖資轉換工具` 的
    `圖層.gpkg` 慣例），不指定 layer= 時 `gpd.read_file()` 只讀第一層——
    reviewer 實測「圖框 1000×1000 ＋ 基地 100×100」兩層會靜默回
    `area=1,000,000`（圖框面積）且 source 看起來完全正常。必須硬錯並列出
    圖層名，要求以 `路徑::圖層名` 指定。
    """
    p = tmp_path / "multi.gpkg"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[box(160000, 2500000, 161000, 2501000)], crs="EPSG:3826"
    ).to_file(p, layer="圖框", driver="GPKG")
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[box(160400, 2500400, 160500, 2500500)], crs="EPSG:3826"
    ).to_file(p, layer="基地", driver="GPKG")

    with pytest.raises(SiteReadError, match="圖層"):
        read_site(p)

    # 用 `路徑::圖層名` 明確指定後可正常讀取，且真的讀到指定那一層（不是第一層）
    site = read_site(f"{p}::基地")
    assert site.area_m2 == pytest.approx(10_000.0)


def test_不相連dissolve必須在source留下部分數提示(tmp_path):
    """spec 髒資料條款明列「圖框與計畫範圍同層」；不相連的多筆面 dissolve 後
    若不留任何提示，使用者無從判斷這是『多宗不相鄰基地』還是『圖框沒濾掉』
    （T6，2026-08-31 code-review 新增覆蓋）。
    """
    p = tmp_path / "disjoint.shp"
    a = box(160000, 2500000, 160050, 2500050)
    b = box(170000, 2510000, 170050, 2510050)  # 與 a 相距甚遠，不相連
    gpd.GeoDataFrame({"id": [1, 2]}, geometry=[a, b], crs="EPSG:3826").to_file(p)
    site = read_site(p)
    assert "不相連" in site.source
    assert "2" in site.source


def test_缺CRS必須硬錯(tmp_path):
    p = tmp_path / "nocrs.shp"
    gpd.GeoDataFrame({"id": [1]}, geometry=[box(160000, 2500000, 160100, 2500100)]).to_file(p)
    with pytest.raises(SiteReadError, match="座標系"):
        read_shp_or_gpkg(p)


def test_非面幾何時必須硬錯(tmp_path):
    p = tmp_path / "lines.shp"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[LineString([(160000, 2500000), (160100, 2500100)])], crs="EPSG:3826"
    ).to_file(p)
    with pytest.raises(SiteReadError, match="多邊形"):
        read_shp_or_gpkg(p)


def test_座標超出台灣範圍必須硬錯(tmp_path):
    """CRS 標成 EPSG:3826 但座標其實是別的座標系（例如經緯度）——不得猜著用。"""
    p = tmp_path / "wrongcrs.shp"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[box(120.0, 23.0, 120.001, 23.001)], crs="EPSG:3826"
    ).to_file(p)
    with pytest.raises(SiteReadError, match="TWD97|範圍外"):
        read_shp_or_gpkg(p)


def test_檔案不存在必須硬錯(tmp_path):
    with pytest.raises(SiteReadError):
        read_shp_or_gpkg(tmp_path / "not_here.shp")


@pytest.mark.parametrize(
    "name,x,y",
    [
        ("金門金城", -22115, 2705725),
        ("金門烈嶼", -29938, 2705436),
        ("馬祖南竿", 143026, 2894712),
        ("馬祖東引", 199106, 2917636),
    ],
)
def test_金門馬祖座標不得被誤判為CRS標錯(tmp_path, name, x, y):
    """S10 回歸測試：原範圍（x:60,000~420,000）把金門、馬祖整個排除在外
    ——`_NAME_CODE_COUNTY` 明明登錄了 W=金門、Z=連江，圖資也確有金門特定區
    計畫與連江風景特定區計畫，金門／馬祖案件會被本函式誤判為『CRS 標記錯誤』
    而硬拒收，是假性硬錯（2026-08-31 code-review 以 pyproj 實算座標抓到）。"""
    p = tmp_path / f"{name}.shp"
    gpd.GeoDataFrame({"id": [1]}, geometry=[box(x, y, x + 100, y + 100)], crs="EPSG:3826").to_file(p)
    site = read_shp_or_gpkg(p)  # 不得拋錯
    assert site.area_m2 == pytest.approx(10_000.0)


def test_gpkg也可讀(tmp_path):
    p = tmp_path / "site.gpkg"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[box(160000, 2500000, 160100, 2500100)], crs="EPSG:3826"
    ).to_file(p, driver="GPKG")
    site = read_site(p)
    assert site.area_m2 == pytest.approx(10_000.0)


# ==================================================================== 純函數：分區組成／寬度估算／既有社區判斷


def test_住宅全名須辨識為既有社區候選_簡稱不再由此函式負責():
    """2026-08-31 code-review 修正：原本這個函式另外補了一組簡稱樣式正則
    （`住/商` 開頭接數字），是『`_zone_value` 選錯欄位』的補丁——臺南市圖台
    ZONE(NAME)＝簡稱、ZONE_USE(LAYER)＝全名，臺北市圖台恰好相反，寫死選哪個
    欄位對其中一邊必然錯。改成 `_zone_value` 一律選『看起來最完整』（字串最
    長）的候選值，選對欄位後這裡就只需要認全名，不必再認簡稱——簡稱辨識的
    測試已搬到 `test_zone_value選最長字串而非第一個非空欄位`。
    """
    assert _looks_residential_or_commercial("住宅區")
    assert _looks_residential_or_commercial("第二種商業區")
    assert not _looks_residential_or_commercial("農業區")
    assert not _looks_residential_or_commercial("道路用地")
    # 簡稱本身不再由這個函式辨識（那是 `_zone_value` 的職責）——如實記錄現狀，
    # 不是「應該要對」，避免日後有人誤以為這裡漏做了什麼又加回補丁正則。
    assert not _looks_residential_or_commercial("住五-2")


def test_zone_value選最長字串而非第一個非空欄位():
    """S8 回歸測試：臺南市圖台 ZONE(NAME) 是簡稱「住五-2」、ZONE_USE(LAYER)
    才是全名「住宅區」；臺北市圖台 ZONE(使用分區) 是全名「第二種住宅區」、
    ZONE_USE(分區簡稱) 才是簡稱「住2」——兩縣『哪個欄位是全名』剛好相反。
    """
    tainan_row = {"ZONE": "住五-2", "ZONE_USE": "住宅區"}
    assert _zone_value(tainan_row, "ZONE", "ZONE_USE") == "住宅區"

    taipei_row = {"ZONE": "第二種住宅區", "ZONE_USE": "住2"}
    assert _zone_value(taipei_row, "ZONE", "ZONE_USE") == "第二種住宅區"


@pytest.mark.parametrize(
    "zone,expected",
    [
        ("道路用地", True),
        ("主要計畫道路用地", True),
        ("計畫道路用地", True),
        ("高速公路用地", True),  # 含「公路」不含「道路」，仍須辨識為道路
        ("快速道路用地", True),
        # S9 回歸：以下兩者曾被單字「道」誤收，reviewer 實測會造成假性結論
        ("人行步道用地", False),  # 步道≠道路，2m 人行步道不應被當聯外道路
        ("鐵路用地兼供道路使用", False),  # 鐵路用地即使兼供道路使用，不當聯外道路
        ("行人專用道", False),
        ("農業區", False),
    ],
)
def test_looks_like_road排除人行步道與鐵路(zone, expected):
    assert _looks_like_road(zone) is expected


def test_approx_strip_width對簡單矩形給出精確值():
    """改用最小旋轉外接矩形後，任意長寬比（只要通過長寬比門檻）都應給出精確值，
    不像舊的「2×面積/周長」公式在長寬比不夠大時系統性低估（T3 收緊，
    2026-08-31 code-review：10m×40m 舊公式算出 8.0 而非 10.0，本測試若改回
    舊公式會紅）。"""
    assert _approx_strip_width(box(0, 0, 100, 10)) == 10.0  # 長寬比10
    assert _approx_strip_width(box(0, 0, 40, 10)) == 10.0   # 長寬比4，舊公式在此僅得8.0


def test_approx_strip_width長寬比不足時回None():
    """長寬比 <3 時形狀可能不是簡單長條，不確定短邊就是寬度，回 None。"""
    assert _approx_strip_width(box(0, 0, 20, 10)) is None  # 長寬比2


def test_approx_strip_width轉角L形回None_不再高估():
    """S5 回歸測試：reviewer 合成實測轉角地形（L 形）用舊估計法算出 108.0
    （高估 8m 道路寬度 13.5 倍）。L 形非凸，凸度檢查應攔下它、回 None，
    而不是給一個看似合理實則離譜的數字。"""
    # 基地位於道路 T/L 字轉角內側，緊鄰道路呈 L 形環繞基地兩側
    l_shape = box(0, 0, 50, 8).union(box(42, 0, 50, 50))  # 一段沿X向、一段沿Y向，L形轉角
    assert l_shape.convex_hull.area > l_shape.area * 1.1, "測試前提：L 形本身須明顯非凸"
    assert _approx_strip_width(l_shape) is None


def test_approx_strip_width寬路不被緩衝帶截頂():
    """S5 回歸測試：舊版緩衝帶寬度 15.0 剛好等於善化 Layer2 門檻，20m 寬道路
    會被截頂算成 15.0——現改用 45m 緩衝帶（見 `_STRIP_WIDTH_BAND_M`），
    緩衝帶內單一矩形道路截片不應再被緩衝帶寬度本身限制住。"""
    wide_road = box(0, 0, 100, 20)  # 20m 寬道路，長寬比5，緊鄰基地一段
    assert _approx_strip_width(wide_road) == 20.0


def test_道路用地緊鄰基地時記錄臨接寬度概估():
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試")
    road = box(40, 0, 50, 40)  # 緊貼基地東側，寬 10m 的南北向道路
    gdf = gpd.GeoDataFrame({"zone": ["道路用地"]}, geometry=[road], crs="EPSG:3826")
    rows = _aggregate_composition(
        gdf, site, zone_fields=("zone",), source_label="測試來源", only_roads=True
    )
    assert len(rows) == 1
    assert rows[0]["分區"] == "道路用地"
    assert rows[0]["資料來源"] == "測試來源"
    assert rows[0]["臨接寬度概估_m"] == 10.0


def test_道路用地不緊鄰時不記錄寬度():
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試")
    road = box(100, 0, 110, 40)  # 距基地 60m，不算相鄰
    gdf = gpd.GeoDataFrame({"zone": ["道路用地"]}, geometry=[road], crs="EPSG:3826")
    rows = _aggregate_composition(
        gdf, site, zone_fields=("zone",), source_label="測試來源", only_roads=True
    )
    assert "臨接寬度概估_m" not in rows[0]


def test_only_roads參數正確篩選():
    """`only_roads=False` 應排除道路類（避免圖台缺道路資料被誤植為分區組成
    的一部分）；`only_roads=True` 應只收道路類。"""
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試")
    road = box(40, 0, 50, 40)
    park = box(0, 40, 40, 50)
    gdf = gpd.GeoDataFrame({"zone": ["道路用地", "公園"]}, geometry=[road, park], crs="EPSG:3826")

    non_road = _aggregate_composition(gdf, site, zone_fields=("zone",), source_label="x", only_roads=False)
    assert {r["分區"] for r in non_road} == {"公園"}

    road_only = _aggregate_composition(gdf, site, zone_fields=("zone",), source_label="x", only_roads=True)
    assert {r["分區"] for r in road_only} == {"道路用地"}


# ==================================================================== build_context：paths=None 誠實空值（延續 ticket 01 紀律）


def test_無paths時仍為誠實空值():
    ctx = build_context(Site(geom=box(0, 0, 10, 10), area_m2=100.0, source="t"))
    assert ctx.zone_source == "未取得"
    assert ctx.slope_pct is None
    assert ctx.notes


# ==================================================================== build_context：本機 fallback（南投，無網路，確定性）


@pytest.fixture(scope="module")
def real_paths():
    return load_data_paths()


def _read_box_site(tmp_path_factory, geom, name):
    d = tmp_path_factory.mktemp(name)
    p = _write_site_shp(d, geom, name=f"{name}.shp")
    return read_site(p)


@pytest.fixture(scope="module")
def nantou_site_real(tmp_path_factory):
    return _read_box_site(tmp_path_factory, _NANTOU_BOX, "nantou")


@pytest.fixture(scope="module")
def tainan_site_real(tmp_path_factory):
    return _read_box_site(tmp_path_factory, _TAINAN_BOX, "tainan")


def test_南投基地退回本機fallback且標示版本限制(real_paths, nantou_site_real):
    ctx = build_context(nantou_site_real, real_paths)
    assert ctx.zone_source == "本機shp(2019舊版、粗版)"
    assert ctx.plan_area == "南投(含南崗地區)都市計畫"
    assert any("2019 舊版" in n for n in ctx.notes), "採 fallback 時必須在 notes 標示版本與精度限制"
    assert any("精度不足" in n for n in ctx.notes)


def test_南投基地計畫案號一律不提供且留痕(real_paths, nantou_site_real):
    """S3 回歸測試：不論資料源，`plan_no` 一律為 None（實測各資料源回傳的都是
    分區代碼／簡稱／變更案名稱，沒有一個是真正的計畫案號），且必須在 notes
    明講『本產線不提供，請人工查證』，不是安靜留空讓人以為漏了。"""
    ctx = build_context(nantou_site_real, real_paths)
    assert ctx.plan_no is None
    assert any("計畫案號本產線不提供" in n for n in ctx.notes)


def test_南投基地道路資料一律標示本機來源(real_paths, nantou_site_real):
    """S2 回歸測試：即使分區組成這次走本機 fallback（南投本就不在
    STABLE_ARCGIS_COUNTIES），道路資料也必須明確標示其來源——這條規則不因
    分區組成走哪個來源而改變，兩者本來就是分開判斷的兩件事。

    ★ 用 `_looks_like_road` 篩選而非「有沒有寬度估計」——寬度估計只在道路
    緊鄰基地（≤2m）時才會附加，500m 查詢窗內的道路分區距離基地可能遠大於
    2m（本測試基地實測 103.5m），沒有寬度估計不代表沒有道路列。
    """
    ctx = build_context(nantou_site_real, real_paths)
    road_rows = [z for z in ctx.neighbor_zones if _looks_like_road(z["分區"])]
    assert road_rows, "500 公尺範圍內應能在本機 shp 找到道路用地分區"
    assert all("本機" in z["資料來源"] and "不依賴縣市圖台" in z["資料來源"] for z in road_rows)


def test_南投基地取得既有紋理錨點(real_paths, nantou_site_real):
    ctx = build_context(nantou_site_real, real_paths)
    kinds = {a.kind for a in ctx.anchors}
    assert "既有計畫道路" in kinds, "住宅區周邊 300 公尺內應有市區道路可錨定"


def test_南投基地坡度呼叫誠實(real_paths, nantou_site_real):
    """不預先假設本機 NAS/QGIS 是否可用——量得到就核對兩個口徑逐字出現，
    量不到就核對「需人工確認」＋「預設走平地分支」有留痕，兩種情況都算通過，
    唯一不允許的是『沒有量到卻假裝量到』或『完全沒有任何說明』。
    """
    ctx = build_context(nantou_site_real, real_paths)
    if ctx.slope_pct is not None:
        assert isinstance(ctx.slope_pct, float)
        assert any(SLOPE_METHOD_CAVEAT in n for n in ctx.notes)
        assert any(SLOPE_DEM_CAVEAT in n for n in ctx.notes)
    else:
        assert any("平地分支" in n and "人工確認" in n for n in ctx.notes)


def test_停用縣市圖台時強制走本機且留痕(real_paths, tainan_site_real):
    """臺南市在 STABLE_ARCGIS_COUNTIES 內；use_county_api=False 應該讓它仍然
    走本機 fallback，且不是安靜跳過——notes 要留下『停用縣市圖台查詢』的痕跡。
    """
    ctx = build_context(tainan_site_real, real_paths, use_county_api=False)
    assert ctx.zone_source == "本機shp(2019舊版、粗版)"
    assert any("停用縣市圖台查詢" in n for n in ctx.notes)
    assert ctx.plan_area == "臺南市主要計畫"


# ==================================================================== build_context：縣市圖台即時路徑（需要網路，不可用時 skip）


def test_臺南基地縣市圖台優先於本機(real_paths, tainan_site_real):
    """T1 修正（2026-08-31 code-review）：原斷言 `plan_area == "臺南市主要計畫"`
    對兩條互斥路徑（圖台成功／停用圖台強制走本機）都成立——`plan_area` 一律
    以本機 shp 的 `name` 欄為準（見 build_context 內註解），對『圖台是否真的
    被採用』零鑑別力，同檔 `test_停用縣市圖台時強制走本機且留痕` 斷言一模一樣
    的值也會過。改斷言圖台獨有的產物：一般分區組成列的「資料來源」必須標示
    「縣市圖台」且含縣市名——這是只有圖台真的成功時才會出現的字串。

    同時一併驗證 S2 規則：即使分區組成走圖台，道路列仍必須標示本機來源
    （臺南／臺北圖台服務對道路是結構性零覆蓋，這條規則的存在理由）。
    """
    ctx = build_context(tainan_site_real, real_paths, use_county_api=True)
    if ctx.zone_source != "縣市圖台":
        reason = "; ".join(
            n for n in ctx.notes if any(k in n for k in ("圖台", "逾時", "失敗"))
        )
        pytest.skip(f"縣市圖台本次不可達（可能無網路或服務暫停），退回本機 fallback：{reason or ctx.zone_source}")

    def _is_road_row(z: dict) -> bool:
        return "道路" in str(z.get("資料來源", ""))

    general_rows = [z for z in ctx.neighbor_zones if not _is_road_row(z)]
    assert general_rows, "圖台成功時應有周邊分區組成"
    assert all(z["資料來源"].startswith("縣市圖台") for z in general_rows), (
        "分區組成的資料來源必須標示為縣市圖台，這是圖台真的被採用的直接證據"
    )
    assert any("臺南" in z["資料來源"] for z in general_rows)

    road_rows = [z for z in ctx.neighbor_zones if _is_road_row(z)]
    if road_rows:
        assert all("本機" in z["資料來源"] for z in road_rows), (
            "S2：道路資料必須一律標示本機來源，不因分區組成走圖台而改變"
        )


# ==================================================================== write_site_analysis


def test_基地分析報告含逐字口徑_坡度未量到(tmp_path):
    ctx = Context(
        plan_area=None,
        plan_no=None,
        zone_source="未取得",
        neighbor_zones=(),
        anchors=(),
        slope_pct=None,
        slope_source="未取得",
        notes=("DEM 不可得，需人工確認，本次執行預設走平地分支。",),
    )
    site = Site(geom=box(0, 0, 100, 100), area_m2=10_000.0, source="測試基地")
    out = write_site_analysis(tmp_path / "基地分析報告.docx", site, ctx)
    assert out.exists()

    from docx import Document

    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "條文判定單位為坵塊圖平均坡度（坵塊法）；本產線為 DEM 網格坡度（Horn 演算法），" \
        "屬業界通用替代法，不等同坵塊法、不得取代實測地形測量。" in text
    assert "DEM 為 20 公尺網格且資料早於 2010，近年整地開挖不會反映，小尺度陡坡會被平滑掉。" in text
    assert "需人工確認" in text and "平地分支" in text


def test_基地分析報告含臨接寬度概估(tmp_path):
    ctx = Context(
        plan_area="測試都市計畫",
        plan_no=None,
        zone_source="本機shp(2019舊版、粗版)",
        neighbor_zones=(
            {
                "分區": "道路用地", "筆數": 1, "面積_m2": 500.0, "最近距離_m": 0.0,
                "臨接寬度概估_m": 9.1,
                "資料來源": "本機都市計畫分區shp（道路，不依賴縣市圖台——見模組說明）",
            },
        ),
        anchors=(),
        slope_pct=2.3,
        slope_source="slope_check.py",
        notes=(),
    )
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試基地")
    out = write_site_analysis(tmp_path / "report.docx", site, ctx)

    from docx import Document

    text = "\n".join(p.text for p in Document(out).paragraphs)
    assert "9.1" in text
    assert "道路用地" in text
    assert "不依賴縣市圖台" in text


# ==================================================================== checkpoint 續跑不得遺失 ticket 04 的欄位


def test_續跑不得遺失neighbor_zones與anchors(tmp_path):
    """`_save_context`/`_load_context` 在 ticket 04 之前恆為空欄位，補上序列化前
    若漏了 neighbor_zones 或 anchors，續跑時會安靜把這兩個欄位歸零——生成器
    （ticket 07）之後會拿著『查無錨點』的假結果跑下去而不自知。這裡直接測
    pipeline 層的存讀 round-trip，不透過完整 plan_case（較快、較聚焦）。
    """
    from landuse_plan.pipeline import _load_context, _save_context

    ctx = Context(
        plan_area="測試都市計畫",
        plan_no="測試案號",
        zone_source="本機shp(2019舊版、粗版)",
        neighbor_zones=({"分區": "道路用地", "筆數": 1, "面積_m2": 500.0, "最近距離_m": 0.0},),
        anchors=(
            Anchor(kind="既有計畫道路", geom=box(0, 0, 1, 1).centroid, name="測試路"),
        ),
        slope_pct=3.3,
        slope_source="slope_check.py",
        notes=("測試備註",),
    )
    _save_context(tmp_path, ctx)
    reloaded = _load_context(tmp_path)
    assert reloaded.neighbor_zones == ctx.neighbor_zones
    assert len(reloaded.anchors) == 1
    assert reloaded.anchors[0].kind == "既有計畫道路"
    assert reloaded.anchors[0].name == "測試路"
    assert reloaded.anchors[0].geom.equals(ctx.anchors[0].geom)


def test_load_context容忍舊版checkpoint缺neighbor_zones與anchors鍵(tmp_path):
    """T6 覆蓋缺口：ticket 01 時代寫下的 `context.json` 沒有 `neighbor_zones`／
    `anchors` 這兩個鍵（ticket 04 才新增）。續跑到一半換了程式版本、沿用舊
    checkpoint 檔案時，`_load_context` 不得因為缺鍵而拋錯或悄悄給錯的空值
    型別——用 `.get(...)` 容忍缺鍵、回退為空 tuple，且不拋例外。
    """
    import json as _json

    from landuse_plan.pipeline import _load_context

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    old_format = {
        "plan_area": "舊版計畫區",
        "plan_no": None,
        "zone_source": "未取得",
        # 刻意不含 neighbor_zones／anchors 鍵，模擬 ticket 01 時代的舊檔案
        "slope_pct": None,
        "slope_source": "未取得",
        "notes": ["舊版備註"],
    }
    (artifacts / "context.json").write_text(_json.dumps(old_format, ensure_ascii=False), encoding="utf-8")

    reloaded = _load_context(tmp_path)
    assert reloaded.neighbor_zones == ()
    assert reloaded.anchors == ()
    assert reloaded.plan_area == "舊版計畫區"


# ==================================================================== S12 縣市字碼對照表的權威校驗


def test_validate_name_code_table對真實county_registry通過(real_paths):
    """`_NAME_CODE_COUNTY` 已經全表核對正確（code-review 以 201,327 筆全表覆核
    確認），對真實 `county_registry.yaml` 校驗必須通過、不拋錯。"""
    from landuse_plan.context import _validate_name_code_table

    _validate_name_code_table.cache_clear()
    _validate_name_code_table(str(real_paths.sibling_repo))  # 不得拋錯


def test_validate_name_code_table抓到打錯字的縣市值(tmp_path):
    """啟動時校驗：`_NAME_CODE_COUNTY` 的值必須都在 `county_registry.yaml` 的
    `counties` 鍵集合內——刻意造一份假的 registry（不含「臺北市」）驗證會硬錯，
    確認校驗真的有在檢查，不是形式主義的必過測試。
    """
    import yaml as _yaml

    from landuse_plan.context import CountyTableError, _validate_name_code_table

    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "config").mkdir(parents=True)
    fake_registry = {"counties": {c: {} for c in ["臺中市", "基隆市"]}}  # 刻意漏掉多數縣市
    (fake_repo / "config" / "county_registry.yaml").write_text(
        _yaml.safe_dump(fake_registry, allow_unicode=True), encoding="utf-8"
    )

    _validate_name_code_table.cache_clear()
    with pytest.raises(CountyTableError, match="不在.*權威名單內"):
        _validate_name_code_table(str(fake_repo))
    _validate_name_code_table.cache_clear()  # 不污染後續測試的快取


# ==================================================================== S18 跨計畫區偵測（本票只偵測並警示，不合併 Layer 2）


def test_基地跨兩個都市計畫區時必須硬警示(real_paths):
    """S18：基地若同時與 >1 個相異都市計畫區相交，`build_context()` 只會回傳
    其中一個 `plan_area`，代表另一份 Layer 2 加碼規定完全不會被檢核——這是
    ticket 03 才會處理的合併邏輯，本票的責任只到「偵測並硬警示寫進 notes」。
    這裡直接測 `_distinct_plan_names_intersecting`，不依賴真的找到跨兩區的
    真實基地座標（現有 fixture 皆完整落在單一計畫區內）。
    """
    from shapely.geometry import box as _box

    from landuse_plan.context import _distinct_plan_names_intersecting

    site_geom = _box(0, 0, 100, 100)
    gdf = gpd.GeoDataFrame(
        {"name": ["計畫甲", "計畫乙"]},
        geometry=[_box(0, 0, 60, 100), _box(60, 0, 120, 100)],
        crs="EPSG:3826",
    )
    names = _distinct_plan_names_intersecting(gdf, site_geom, "name")
    assert names == ["計畫乙", "計畫甲"] or names == ["計畫甲", "計畫乙"]
    assert len(names) == 2


# ==================================================================== S16 台／臺 正規化


def test_normalize_county正規化台為臺():
    from landuse_plan.context import _normalize_county

    assert _normalize_county("台南市") == "臺南市"
    assert _normalize_county("臺南市") == "臺南市"
    assert _normalize_county(None) is None
