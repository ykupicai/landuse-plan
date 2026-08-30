# -*- coding: utf-8 -*-
"""幾何 → LayoutMetrics 的轉換層。

這一層存在的唯一理由，是讓 `evaluate()` 保持純函數。所有「怎麼從圖形算出數字」的
知識集中在這裡；「數字算出來之後怎麼判」的知識集中在 evaluate。兩者不混。

ticket 01 只算面積類。寬度類（聯外道路、連接部分、退縮、步道）與強度類
（建蔽、容積）由 **ticket 02**（判準）與 **ticket 04/06**（幾何來源）補。
"""
from __future__ import annotations

from .seams import Context, Layout, LayoutMetrics

# 分區面積總和與基地面積的容許偏差。幾何運算會有微量誤差，但 0.1% 以上的落差
# 代表切分本身有問題（重疊／空隙／越界），不是浮點噪音。
AREA_CLOSURE_TOLERANCE = 0.001


class AreaClosureError(ValueError):
    """分區面積總和與基地面積不符。硬錯——比例算得出來但會是錯的。"""

# ⚠ 下列分類**尚未經 ticket 02 逐條查證**。它們是 ticket 01 為了走通鏈路而先給的
#   合理分類，不是查證過的權威判斷。ticket 02 的實作者請勿直接沿用——那張票的
#   職責就是依條文核定這些集合。

# 何者計入「公共設施用地」——依審議規範三十四點與都市計畫法四十二條的用地分類。
# ★ 不含「公用設備用地」：它在三十四點是與公共設施用地並列的獨立成分，
#   另計入 utility_facility_area_m2，重複計入會灌水。
PUBLIC_FACILITY_USES = {
    "道路用地",
    "公園",
    "綠地",
    "廣場",
    "兒童遊樂場",
    "公園兼滯洪池",
    "滯洪池",
    "停車場",
}

# 三十四點的第二個法定成分，與 PUBLIC_FACILITY_USES 互斥。
UTILITY_FACILITY_USES = {"公用設備用地"}

# 何者計入三十六點的「公園、綠地、廣場、兒童遊樂場」——★不含道路。
#
# ★ 地上／地下滯洪的分野（依《都市計畫公共設施用地多目標使用辦法》§3③）：
#   - `公園兼滯洪池`＝**地下式**滯洪，公園本體仍是公園，**全額計入**分子。
#     要用這個類別，須另證開挖 ≤50%、覆土 ≥2 m，且經計畫書敘明。
#   - `滯洪池`＝**地面式**，是獨立的公共設施用地，**不計入**三十六點分子
#     （水面不是公園綠地廣場兒童遊樂場）。
#   兩者都計入三十四點的公共設施用地。
#
# ⚠ 生成器（ticket 06）預設產「滯洪池」。無 DEM 時無從得知地上或地下，
#   而預設不計入是**假性不通過**方向、預設計入是**假性通過**方向，取保守側。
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

    # 不變式：各分區面積總和應約等於基地面積。差太多代表切分有重疊或空隙，
    # 那會讓所有比例的分子或分母失真——而比例照樣算得出來，是無聲錯誤。
    total_parcel_area = sum(p.area_m2 for p in layout.parcels)
    if site_area_m2 > 0:
        drift = abs(total_parcel_area - site_area_m2) / site_area_m2
        if drift > AREA_CLOSURE_TOLERANCE:
            raise AreaClosureError(
                f"配置 {layout.layout_id} 的分區面積總和 {total_parcel_area:,.2f} ㎡ "
                f"與基地面積 {site_area_m2:,.2f} ㎡ 相差 {drift:.2%}，"
                f"超出容許 {AREA_CLOSURE_TOLERANCE:.2%}。"
                "可能成因：切分重疊、切分有空隙、或部分用地落在基地外。"
            )

    return LayoutMetrics(
        total_area_m2=site_area_m2,
        public_facility_area_m2=area_of(PUBLIC_FACILITY_USES),
        utility_facility_area_m2=area_of(UTILITY_FACILITY_USES),
        substitute_land_area_m2=substitute_land_area_m2,
        park_green_plaza_playground_m2=area_of(PARK_GREEN_USES),
        commercial_area_m2=area_of({"商業區"}),
        slope_pct=context.slope_pct if context else None,
        target_zone=target_zone,
    )
