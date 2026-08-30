# -*- coding: utf-8 -*-
"""幾何 → LayoutMetrics 的轉換層。

這一層存在的唯一理由，是讓 `evaluate()` 保持純函數。所有「怎麼從圖形算出數字」的
知識集中在這裡；「數字算出來之後怎麼判」的知識集中在 evaluate。兩者不混。

ticket 01 只算面積類。寬度類（聯外道路、連接部分、退縮、步道）與強度類
（建蔽、容積）由 **ticket 02**（判準）與 **ticket 04/06**（幾何來源）補。
"""
from __future__ import annotations

from .seams import Context, Layout, LayoutMetrics

# 何者計入「公共設施用地」——依審議規範三十四點與都市計畫法四十二條的用地分類。
PUBLIC_FACILITY_USES = {
    "道路用地",
    "公園",
    "綠地",
    "廣場",
    "兒童遊樂場",
    "公園兼滯洪池",
    "停車場",
}

# 何者計入三十六點的「公園、綠地、廣場、兒童遊樂場」——★不含道路，也不含滯洪池面積
# 以外的部分；細節（滯洪池是否全額計入）由 ticket 02 依條文定案。
PARK_GREEN_USES = {"公園", "綠地", "廣場", "兒童遊樂場", "公園兼滯洪池"}


def metrics_from_layout(
    layout: Layout,
    site_area_m2: float,
    context: Context | None = None,
    *,
    substitute_land_area_m2: float = 0.0,
    target_zone: str = "住宅區",
) -> LayoutMetrics:
    def area_of(uses: set[str]) -> float:
        return sum(p.area_m2 for p in layout.parcels if p.use in uses)

    return LayoutMetrics(
        total_area_m2=site_area_m2,
        public_facility_area_m2=area_of(PUBLIC_FACILITY_USES),
        substitute_land_area_m2=substitute_land_area_m2,
        park_green_plaza_playground_m2=area_of(PARK_GREEN_USES),
        commercial_area_m2=area_of({"商業區"}),
        slope_pct=context.slope_pct if context else None,
        target_zone=target_zone,
    )
