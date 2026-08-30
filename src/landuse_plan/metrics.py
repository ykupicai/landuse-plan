# -*- coding: utf-8 -*-
"""幾何 → LayoutMetrics 的轉換層。

這一層存在的唯一理由，是讓 `evaluate()` 保持純函數。所有「怎麼從圖形算出數字」的
知識集中在這裡；「數字算出來之後怎麼判」的知識集中在 evaluate。兩者不混。

ticket 01 只算面積類。ticket 02 完成了**判準側**的寬度／幾何／強度型評估器，
並把對應的量測值開成 `metrics_from_layout()` 的具名參數；**這些值的幾何量測**
（道路寬度、連接部分寬度、退縮距離、步道寬度、建蔽容積、都市計畫種類）
仍待 **ticket 04**（對位與外部資料）與 **ticket 06**（生成器）填入。

★ 在它們填入之前，對應的 Gate 項目回「未完成判定」而不是通過或不通過。
  這是刻意的：把未量測預設成 0 會讓聯外道路判成不通過，預設成充足值會讓它假性通過，
  兩者都是無聲錯誤。
"""
from __future__ import annotations

from .seams import Context, Layout, LayoutMetrics

# 分區面積總和與基地面積的容許偏差。幾何運算會有微量誤差，但 0.1% 以上的落差
# 代表切分本身有問題（重疊／空隙／越界），不是浮點噪音。
AREA_CLOSURE_TOLERANCE = 0.001


class AreaClosureError(ValueError):
    """分區面積總和與基地面積不符。硬錯——比例算得出來但會是錯的。"""

# 下列分類已於 **ticket 02（2026-08-30）逐條核對**衍古知識庫 71 層重點筆記
# 〈都市計畫農業區變更使用審議規範-重點〉。provenance：法條。

# 何者計入「公共設施用地」——三十四點的第一成分。
# 依四十一點所列應捐贈之公設用地類別（道路、學校、公園、綠地、廣場、兒童遊樂場、
# 停車場）反推：這些即為本規範所稱之公共設施用地。學校用地本產線的生成器不劃設，
# 故不在 VALID_USES 內；日後若補上，須同步加入本集合。
# ★ 不含「公用設備用地」：它在三十四點是與公共設施用地並列的獨立成分，
#   另計入 utility_facility_area_m2，重複計入會灌水。
PUBLIC_FACILITY_USES = {
    "道路用地",
    "公園",
    "綠地",
    "廣場",
    "兒童遊樂場",
    "公園兼滯洪池",
    "停車場",
}

# 三十四點的第二個法定成分，與 PUBLIC_FACILITY_USES 互斥。
UTILITY_FACILITY_USES = {"公用設備用地"}

# 何者計入三十六點的「公園、綠地、廣場、兒童遊樂場」。
#
# ★ **不含道路用地與停車場**：它們計入三十四點的 40%，但三十六點的 10% 逐字只列
#   公園、綠地、廣場、兒童遊樂場四種。把 40% 的分子拿來當 10% 的分子，結果是
#   三十六點永遠通過——本條最容易抄錯的地方。
#
# ★ 「公園兼滯洪池」**全額計入**（ticket 02 定案，PROJECT_STATUS 原列待決）。
#   依據：三十五點明定範圍內劃設之公設用地得依《都市計畫公共設施用地多目標使用
#   辦法》作多目標使用（以非營業性公共使用為限），多目標使用不改變其用地類別——
#   公園兼滯洪池的法定用地類別仍是公園用地，故全額計入三十六點分子。
#   ⚠ 但二十二之一點的滯洪功能（100 年重現期）是另一回事，屬待人工確認
#   （runoff_and_detention），不因本項計入而視為已檢核。
PARK_GREEN_USES = {"公園", "綠地", "廣場", "兒童遊樂場", "公園兼滯洪池"}


def metrics_from_layout(
    layout: Layout,
    site_area_m2: float,
    context: Context | None = None,
    *,
    substitute_land_area_m2: float = 0.0,
    target_zone: str = "住宅區",
    # ── ticket 02 開的量測入口。**預設一律 None ＝ 未量測**。
    #    這些值不是從 Layout 的分區面積算得出來的：它們描述基地與周邊的幾何關係
    #    （ticket 04）或方案的開發強度設定（ticket 06）。在那兩張票接上之前，
    #    對應 Gate 項目回「未完成判定」，這比給任何預設值都誠實。
    access_road_width_m: float | None = None,
    connection_width_m: float | None = None,
    connection_severed_by_road: bool | None = None,
    setback_m: float | None = None,
    setback_exempt: bool | None = None,
    sidewalk_width_m: float | None = None,
    building_coverage_pct: float | None = None,
    floor_area_ratio_pct: float | None = None,
    area_exemption: str | None = None,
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
        # 都市計畫種類決定十二點的 3／5 公頃門檻，來自對位結果而非配置。
        plan_category=context.plan_category if context else None,
        area_exemption=area_exemption,
        access_road_width_m=access_road_width_m,
        connection_width_m=connection_width_m,
        connection_severed_by_road=connection_severed_by_road,
        setback_m=setback_m,
        setback_exempt=setback_exempt,
        sidewalk_width_m=sidewalk_width_m,
        building_coverage_pct=building_coverage_pct,
        floor_area_ratio_pct=floor_area_ratio_pct,
    )
