# -*- coding: utf-8 -*-
"""read_site 接縫 — 三種輸入 adapter 收斂為同一個 Site。

ticket 01 只實作合成基地（測試與骨架用）。
真實輸入（SHP/GPKG）由 **ticket 04**、清冊與 DXF 由 **ticket 05** 補。
"""
from __future__ import annotations

from pathlib import Path

from shapely.geometry import Polygon

from .seams import Site


def synthetic_square(side_m: float = 100.0, *, origin: tuple[float, float] = (0.0, 0.0)) -> Site:
    """合成方形基地。骨架驗證與判準測試用，不代表任何真實案件。"""
    x0, y0 = origin
    geom = Polygon(
        [(x0, y0), (x0 + side_m, y0), (x0 + side_m, y0 + side_m), (x0, y0 + side_m)]
    )
    return Site(geom=geom, area_m2=geom.area, source=f"合成方形基地 {side_m:g}×{side_m:g} m")


def read_site(source: str | Path) -> Site:
    """依來源型態分派 adapter。

    ticket 01 只認 `synthetic:<邊長>`；其餘型態明確拋錯，不假裝支援。
    """
    s = str(source)
    if s.startswith("synthetic:"):
        return synthetic_square(float(s.split(":", 1)[1]))
    raise NotImplementedError(
        f"尚未支援的輸入來源：{s}。"
        "SHP/GPKG 見 ticket 04，地號清冊與 DXF 見 ticket 05。"
    )
