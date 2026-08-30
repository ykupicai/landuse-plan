# -*- coding: utf-8 -*-
"""read_site 接縫 — 三種輸入 adapter 收斂為同一個 Site。

ticket 01 只實作合成基地（測試與骨架用）。
**ticket 04** 補 SHP/GPKG；清冊與 DXF 由 **ticket 05** 補。
"""
from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import pyogrio
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .seams import Site

TARGET_CRS = "EPSG:3826"

# 台灣（含金門、馬祖）TWD97 TM2（EPSG:3826）座標的粗略合理範圍。沿用
# `大量圖資轉換工具/scripts/check_zones.py` 既有的防呆技法：CRS 標錯（例如
# 整層其實是 TWD67 或經緯度卻標成 3826）時，座標數值會落在這個範圍外，及早
# 攔下比讓後續幾何運算悄悄算出一個天文數字的面積要好。
#
# ★ 2026-08-31 code-review 抓到：原範圍（x:60,000~420,000）把金門、馬祖整個
#   排除在外——以 pyproj 實算金門金城 x≈-22,115、金門烈嶼 x≈-29,938、
#   馬祖東引 y≈2,917,636，皆落在原範圍外。而 `_NAME_CODE_COUNTY`
#   （context.py）本就登錄了 W=金門、Z=連江，圖資也確有「金門特定區計畫」與
#   多筆連江風景特定區計畫——金門案會被本函式誤判為「CRS 標錯」而硬錯拒收，
#   是假性硬錯（使用者會去改一個沒壞的東西）。改寬為涵蓋本島＋澎湖＋金門＋
#   馬祖＋綠島／蘭嶼等外島的範圍，仍窄到能攔截經緯度誤標等離譜錯誤。
_TWD97_TM2_BOUNDS = (-40_000, 2_400_000, 420_000, 2_930_000)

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


def _split_path_and_layer(path: str | Path) -> tuple[Path, str | None]:
    """支援 `路徑::圖層名` 語法（多圖層 GPKG 的明確指定）。

    用雙冒號而非單冒號，是為了與 Windows 磁碟機代號（如 C 磁碟路徑開頭的單一
    冒號）共存——rsplit 只切最後一個「連續兩個冒號」，帶磁碟機代號的路徑加上
    ::圖層 仍會正確切成 (原路徑, 圖層名)，不會被磁碟機代號那個單冒號誤切。
    """
    s = str(path)
    if "::" in s:
        raw_path, layer = s.rsplit("::", 1)
        return Path(raw_path), layer
    return Path(s), None


def read_shp_or_gpkg(path: str | Path) -> Site:
    """SHP／GPKG 基地範圍 adapter。多筆幾何一律 dissolve 成單一計畫範圍。

    ★ 座標系不猜。缺 CRS（常見於缺 .prj 的 shp——CLAUDE.md 已知陷阱之一：
    「缺 .prj 會導致座標系推測錯誤，是無聲的」）時硬錯，要求使用者確認後
    以 `.prj` 或 GPKG 內建 CRS 補齊，不自動假設 EPSG:3826。

    ★ 2026-08-31 code-review 抓到的阻擋級問題：GPKG 常見多圖層（`大量圖資轉換
    工具` 的 `圖層.gpkg` 慣例即是），`gpd.read_file()` 不指定 `layer=` 時只讀
    第一層——實測「圖框 1000×1000 ＋ 基地 100×100」兩層的 GPKG 會靜默回
    `area=1,000,000`（圖框面積），`source` 卻照樣印「1 筆面幾何 dissolve」，
    完全看不出用錯了層。這不是邊角案例：分母灌 100 倍會讓公設比、面積門檻等
    多項法定判準假性通過或假性不通過，且使用者依 user story 2（丟既有 GPKG
    起案）操作就會撞上。多於一個空間圖層時一律硬錯並列出圖層名，要求以
    `路徑::圖層名` 明確指定；不得替使用者猜。
    """
    p, explicit_layer = _split_path_and_layer(path)
    if not p.exists():
        raise SiteReadError(f"基地檔不存在：{p}")

    if explicit_layer is None:
        try:
            layer_info = pyogrio.list_layers(p)
        except Exception:  # noqa: BLE001 — list_layers 本身失敗不擋，交給 read_file 自然報錯
            layer_info = None
        if layer_info is not None:
            spatial_layers = [str(name) for name, gtype in layer_info if gtype is not None]
            if len(spatial_layers) > 1:
                raise SiteReadError(
                    f"{p} 內含 {len(spatial_layers)} 個空間圖層："
                    f"{spatial_layers}——不得靜默只讀第一層（會把錯的圖層當基地，"
                    "分母/面積全部算錯且看起來完全正常）。"
                    f"請以 `路徑::圖層名` 明確指定，例如："
                    f"`{p}::{spatial_layers[0]}`。"
                )
            if len(spatial_layers) == 1:
                explicit_layer = spatial_layers[0]

    try:
        gdf = gpd.read_file(p, layer=explicit_layer) if explicit_layer else gpd.read_file(p)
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

    # ★ code-review 提醒（S17）：`str(gdf.crs) != TARGET_CRS` 是脆弱的比較法——
    #   同一個 EPSG:3826 可能以不同字串型式出現（完整 WKT、不同 pyproj 版本的
    #   repr…），字串不等不代表座標系真的不同，會多做一次不必要（但通常無害）
    #   的 reproject；反過來，若來源 CRS 字串「恰好」等於 `TARGET_CRS` 這個
    #   常數但實際定義有微妙差異（例如基準面不同但字串相同），也會被誤判為
    #   一致而跳過 reproject。改用 EPSG 代碼比較，代碼比對不上或無法辨識代碼
    #   時一律呼叫 `to_crs`（pyproj 用完整 CRS 定義做轉換，不需要先解出
    #   EPSG 代碼，即使來源沒有可辨識的 EPSG 代碼也能正確轉換）。
    if gdf_poly.crs.to_epsg() != 3826:
        gdf_poly = gdf_poly.to_crs(TARGET_CRS)

    union: BaseGeometry = unary_union(list(gdf_poly.geometry))
    if union.is_empty:
        raise SiteReadError(f"{p} 的多邊形 dissolve 後為空幾何。")

    minx, miny, maxx, maxy = union.bounds
    bx0, by0, bx1, by1 = _TWD97_TM2_BOUNDS
    if not (bx0 <= minx and maxx <= bx1 and by0 <= miny and maxy <= by1):
        raise SiteReadError(
            f"{p} reproject 後座標落在台灣（含金馬離島）TWD97 TM2 合理範圍外"
            f"（bounds={tuple(round(v) for v in union.bounds)}）。"
            "可能來源 CRS 標記錯誤（例如整層座標其實是經緯度或別的座標系卻標成 "
            f"{TARGET_CRS}），不得直接使用——請確認來源 CRS 後重跑。"
        )

    # ★ code-review 抓到：不相連的多筆面 dissolve 後不會有任何警示，但 spec
    #   的髒資料條款明列「圖框與計畫範圍同層」——實測兩個不相連方塊 dissolve
    #   成 MultiPolygon 後 source 只寫「2 筆面幾何 dissolve」，看不出這極可能
    #   是圖框沒濾掉、或誤含多宗不相鄰基地。不相連時把「分成幾個不相連部分」
    #   寫進 source，讓使用者自己判斷是否為多宗基地或誤含圖框。
    n_parts = len(union.geoms) if union.geom_type == "MultiPolygon" else 1
    parts_note = f"；dissolve 後為 {n_parts} 個不相連部分，請確認是否為多宗基地或誤含圖框" if n_parts > 1 else ""

    note = f"（濾除非面幾何 {n_dropped} 筆）" if n_dropped else ""
    layer_note = f"［圖層：{explicit_layer}］" if explicit_layer else ""
    return Site(
        geom=union,
        area_m2=union.area,
        source=f"SHP/GPKG：{p.name}{layer_note}（{len(gdf_poly)} 筆面幾何 dissolve{note}{parts_note}）",
        crs=TARGET_CRS,
    )


def read_site(source: str | Path) -> Site:
    """依來源型態分派 adapter。

    支援 `synthetic:<邊長>`（測試用）與 `.shp`／`.gpkg`（含 `路徑::圖層名`
    語法，ticket 04）；其餘型態（地號清冊 xlsx、DXF）明確拋錯，不假裝支援
    ——見 ticket 05。
    """
    s = str(source)
    if s.startswith("synthetic:"):
        return synthetic_square(float(s.split(":", 1)[1]))

    base_path, _ = _split_path_and_layer(s)
    suffix = base_path.suffix.lower()
    if suffix in (".shp", ".gpkg"):
        return read_shp_or_gpkg(s)

    raise NotImplementedError(
        f"尚未支援的輸入來源：{s}。"
        "SHP/GPKG 見 ticket 04（本票已支援）；地號清冊與 DXF 見 ticket 05。"
    )
