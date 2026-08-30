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
    STABLE_ARCGIS_COUNTIES,
    SLOPE_DEM_CAVEAT,
    SLOPE_METHOD_CAVEAT,
    _aggregate_composition,
    _approx_strip_width,
    _looks_residential_or_commercial,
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
    p = tmp_path / "multi.shp"
    a = box(160000, 2500000, 160050, 2500050)
    b = box(160050, 2500000, 160100, 2500050)  # 與 a 共邊，不重疊
    gpd.GeoDataFrame({"id": [1, 2]}, geometry=[a, b], crs="EPSG:3826").to_file(p)
    site = read_site(p)
    assert site.area_m2 == pytest.approx(a.area + b.area)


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


def test_gpkg也可讀(tmp_path):
    p = tmp_path / "site.gpkg"
    gpd.GeoDataFrame(
        {"id": [1]}, geometry=[box(160000, 2500000, 160100, 2500100)], crs="EPSG:3826"
    ).to_file(p, driver="GPKG")
    site = read_site(p)
    assert site.area_m2 == pytest.approx(10_000.0)


# ==================================================================== 純函數：分區組成／寬度估算／既有社區判斷


def test_住宅簡稱與住宅全名皆須辨識為既有社區候選():
    assert _looks_residential_or_commercial("住五-2")
    assert _looks_residential_or_commercial("住八")
    assert _looks_residential_or_commercial("住宅區")
    assert _looks_residential_or_commercial("商1")
    assert _looks_residential_or_commercial("商業區")
    assert not _looks_residential_or_commercial("農業區")
    assert not _looks_residential_or_commercial("道路用地")


def test_approx_strip_width對狹長矩形近似合理():
    strip = box(0, 0, 100, 10)  # 長100寬10
    w = _approx_strip_width(strip)
    assert 8.0 < w < 10.5, f"寬度粗估 {w} 應接近真實寬度 10（容許狹長矩形近似誤差）"


def test_道路用地緊鄰基地時記錄臨接寬度概估():
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試")
    road = box(40, 0, 50, 40)  # 緊貼基地東側，寬 10m 的南北向道路
    gdf = gpd.GeoDataFrame({"zone": ["道路用地"]}, geometry=[road], crs="EPSG:3826")
    rows = _aggregate_composition(gdf, site, zone_fields=("zone",))
    assert len(rows) == 1
    assert rows[0]["分區"] == "道路用地"
    assert "臨接寬度概估_m" in rows[0]
    assert 8.0 < rows[0]["臨接寬度概估_m"] < 11.0


def test_道路用地不緊鄰時不記錄寬度():
    site = Site(geom=box(0, 0, 40, 40), area_m2=1600.0, source="測試")
    road = box(100, 0, 110, 40)  # 距基地 60m，不算相鄰
    gdf = gpd.GeoDataFrame({"zone": ["道路用地"]}, geometry=[road], crs="EPSG:3826")
    rows = _aggregate_composition(gdf, site, zone_fields=("zone",))
    assert "臨接寬度概估_m" not in rows[0]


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
    assert any("連接部分寬度" in n for n in ctx.notes)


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


def test_南投不在已驗證圖台清單中():
    assert "南投縣" not in STABLE_ARCGIS_COUNTIES


# ==================================================================== build_context：縣市圖台即時路徑（需要網路，不可用時 skip）


def test_臺南基地縣市圖台優先於本機(real_paths, tainan_site_real):
    ctx = build_context(tainan_site_real, real_paths, use_county_api=True)
    if ctx.zone_source != "縣市圖台":
        reason = "; ".join(
            n for n in ctx.notes if any(k in n for k in ("圖台", "逾時", "失敗"))
        )
        pytest.skip(f"縣市圖台本次不可達（可能無網路或服務暫停），退回本機 fallback：{reason or ctx.zone_source}")
    assert ctx.plan_area == "臺南市主要計畫"
    assert ctx.neighbor_zones, "圖台成功時應有周邊分區組成"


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
        neighbor_zones=({"分區": "道路用地", "筆數": 1, "面積_m2": 500.0, "最近距離_m": 0.0, "臨接寬度概估_m": 9.1},),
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
