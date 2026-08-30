# -*- coding: utf-8 -*-
"""generate 接縫 — 產生候選配置。

ticket 01 只產一個固定切分的配置，用途是驗通鏈路，**不是規劃**。
真正的遞迴切分＋參數掃描見 **ticket 06**，既有紋理延伸硬約束見 **ticket 07**。

即使是這個佔位版本也遵守一條下游會繼承的紀律：**確定性**——同輸入同參數必得同輸出。
"""
from __future__ import annotations

from typing import Sequence

from shapely.geometry import box

from .seams import Context, Layout, Parcel, Site

# 佔位切分比例。ticket 06 會以參數掃描取代整段。
_STUB_SPLIT = (
    ("住宅區", 0.60),
    ("道路用地", 0.15),
    ("公園", 0.10),
    ("綠地", 0.15),
)


def generate(site: Site, context: Context, params: dict | None = None) -> Sequence[Layout]:
    """產生候選配置。ticket 01 回傳長度 1 的序列。"""
    params = dict(params or {})
    minx, miny, maxx, maxy = site.geom.bounds
    height = maxy - miny

    parcels: list[Parcel] = []
    cursor = miny
    for use, share in _STUB_SPLIT:
        top = cursor + height * share
        strip = box(minx, cursor, maxx, top).intersection(site.geom)
        if not strip.is_empty:
            parcels.append(Parcel(use=use, geom=strip, area_m2=strip.area))
        cursor = top

    return [Layout(layout_id="L0001", parcels=tuple(parcels), params=params)]
