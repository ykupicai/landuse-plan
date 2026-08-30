# -*- coding: utf-8 -*-
"""read_site 接縫 — 三種輸入 adapter 收斂為同一個 Site。

ticket 01 只實作合成基地（測試與骨架用）。
**ticket 04** 補 SHP/GPKG；清冊與 DXF 由 **ticket 05** 補。
"""
from __future__ import annotations

from pathlib import Path

import geopandas as gpd
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .seams import Site

TARGET_CRS = "EPSG:3826"

# 台灣本島 TWD97 TM2（EPSG:3826）座標的粗略合理範圍。沿用 `大量圖資轉換工具/
# scripts/check_zones.py` 既有的防呆技法：CRS 標錯（例如整層其實是 TWD67 或
# 經緯度卻標成 3826）時，座標數值會落在這個範圍外，及早攔下比讓後續幾何運算
# 悄悄算出一個天文數字的面積要好——那也是本專案「缺 .prj／CRS 標錯是無聲的」
# 這條教訓的同一類風險。
_TWD97_TM2_BOUNDS = (60_000, 2_400_000, 420_000, 2_900_000)

# 讀檔時可接受的多邊形幾何型別；線／點型圖層混入同一 shp（已知髒資料型態，
# 見 CLAUDE.md／spec 的讀檔健壯性 smoke test 條款）一律濾除，不得讓它們
# 靜默污染面積計算。
_POLYGONAL = {"Polygon", "MultiPolygon"}


def synthetic_square(side_m: float = 100.0, *, origin: tuple[float, float] = (0.0, 0.0)) -> Site:
    """合成方形基地。骨架驗證與判準測試用，不代表任何真實案件。"""
    from shapely.geometry import Polygon

    x0, y0 = origin
    geom = Polygon(
        [(x0, y0), (x0 + side_m, y0), (x0 + side_m, y0 + side_m), (x0, y0 + side_m)]
    )
    return Site(geom=geom, area_m2=geom.area, source=f"合成方形基地 {side_m:g}×{side_m:g} m")


class SiteReadError(ValueError):
    """讀基地檔失敗或內容不可用。硬錯，不得猜一個座標系或空幾何頂替。"""


def read_shp_or_gpkg(path: Path) -> Site:
    """SHP／GPKG 基地範圍 adapter。多筆幾何一律 dissolve 成單一計畫範圍。

    ★ 座標系不猜。缺 CRS（常見於缺 .prj 的 shp——CLAUDE.md 已知陷阱之一：
    「缺 .prj 會導致座標系推測錯誤，是無聲的」）時硬錯，要求使用者確認後
    以 `.prj` 或 GPKG 內建 CRS 補齊，不自動假設 EPSG:3826。
    """
    p = Path(path)
    if not p.exists():
        raise SiteReadError(f"基地檔不存在：{p}")

    try:
        gdf = gpd.read_file(p)
    except Exception as e:  # noqa: BLE001 — 讀檔失敗一律轉為本模組的硬錯型別，訊息帶原因
        raise SiteReadError(f"無法讀取基地檔 {p}：{type(e).__name__}: {e}") from e

    if gdf.crs is None:
        raise SiteReadError(
            f"{p} 沒有座標系（shp 缺 .prj 或 gpkg 未寫入 CRS）。"
            "不得假設為 EPSG:3826——請確認來源後補齊座標系再重跑。"
        )

    is_poly = gdf.geometry.notna() & ~gdf.geometry.is_empty & gdf.geometry.geom_type.isin(_POLYGONAL)
    n_dropped = int((~is_poly).sum())
    gdf_poly = gdf[is_poly]
    if gdf_poly.empty:
        raise SiteReadError(
            f"{p} 讀不到任何多邊形幾何（{len(gdf)} 筆中面幾何 0 筆）。"
            "可能圖層混入點／線型態（如註記、中心線），或整層是空的。"
        )

    if str(gdf.crs) != TARGET_CRS:
        gdf_poly = gdf_poly.to_crs(TARGET_CRS)

    union: BaseGeometry = unary_union(list(gdf_poly.geometry))
    if union.is_empty:
        raise SiteReadError(f"{p} 的多邊形 dissolve 後為空幾何。")

    minx, miny, maxx, maxy = union.bounds
    bx0, by0, bx1, by1 = _TWD97_TM2_BOUNDS
    if not (bx0 <= minx and maxx <= bx1 and by0 <= miny and maxy <= by1):
        raise SiteReadError(
            f"{p} reproject 後座標落在台灣本島 TWD97 TM2 合理範圍外"
            f"（bounds={tuple(round(v) for v in union.bounds)}）。"
            "可能來源 CRS 標記錯誤（例如整層座標其實是經緯度或別的座標系卻標成 "
            f"{TARGET_CRS}），不得直接使用——請確認來源 CRS 後重跑。"
        )

    note = f"（濾除非面幾何 {n_dropped} 筆）" if n_dropped else ""
    return Site(
        geom=union,
        area_m2=union.area,
        source=f"SHP/GPKG：{p.name}（{len(gdf_poly)} 筆面幾何 dissolve{note}）",
        crs=TARGET_CRS,
    )


def read_site(source: str | Path) -> Site:
    """依來源型態分派 adapter。

    支援 `synthetic:<邊長>`（測試用）與 `.shp`／`.gpkg`（ticket 04）；
    其餘型態（地號清冊 xlsx、DXF）明確拋錯，不假裝支援——見 ticket 05。
    """
    s = str(source)
    if s.startswith("synthetic:"):
        return synthetic_square(float(s.split(":", 1)[1]))

    suffix = Path(s).suffix.lower()
    if suffix in (".shp", ".gpkg"):
        return read_shp_or_gpkg(Path(s))

    raise NotImplementedError(
        f"尚未支援的輸入來源：{s}。"
        "SHP/GPKG 見 ticket 04（本票已支援）；地號清冊與 DXF 見 ticket 05。"
    )
