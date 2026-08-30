# -*- coding: utf-8 -*-
"""build_context 接縫 — 對位：都市計畫分區、既有紋理錨點、坡度。

ticket 01 只回一個誠實的空 Context：所有欄位標「未取得」，坡度為 None。
實作由 **ticket 04** 補（圖台優先、本機 shp fallback、slope_check 走 QGIS python）。

刻意不給預設值：一個假的「平地、無錨點」Context 會讓下游安靜地跑完並產出看似
正常的結果。空值加上 notes 才會讓使用者知道這次執行少了什麼。
"""
from __future__ import annotations

from .paths import DataPaths
from .seams import Context, Site


def build_context(site: Site, paths: DataPaths | None = None) -> Context:
    return Context(
        zone_source="未取得",
        slope_pct=None,
        slope_source="未取得",
        notes=(
            "周邊都市計畫分區未取得（ticket 04 補：縣市圖台優先、本機 2019 shp fallback）",
            "既有紋理錨點未取得（ticket 04 補；ticket 07 將其列為硬約束）",
            "平均坡度需人工確認（ticket 04 接 slope_check，須 QGIS python）",
        ),
    )
