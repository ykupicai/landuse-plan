# -*- coding: utf-8 -*-
"""四個接縫的型別與簽章（ticket 01 定死，下游 11 張票全部繼承）。

接縫設計的核心決定：**`evaluate()` 是純函數**。

它吃 `LayoutMetrics`——一組已經解析成數值的量測結果——而不是幾何、不是檔案路徑、
不是圖層。所有外部資料（坡度百分比、周邊分區清單、聯外道路寬度）在進入 evaluate
之前就已經化為值。

這樣做的代價是多一層轉換；換到的是判準測試不依賴 33GB 圖資、不依賴線上圖台、
不依賴 DEM，可以純資料驅動、跑得飛快、不會因為圖台掛掉而變紅。規範 62 點的邊界值
測試全部落在這一層，那是本產線測試量最大的地方，不能讓它慢也不能讓它脆。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

# ---------------------------------------------------------------- 基地與脈絡


@dataclass(frozen=True)
class Site:
    """計畫範圍。三種輸入 adapter（清冊／SHP·GPKG／DXF）一律收斂為此型別。"""

    geom: Any  # shapely Polygon / MultiPolygon，EPSG:3826
    area_m2: float
    source: str  # 來源描述，寫進報告供追溯
    crs: str = "EPSG:3826"


@dataclass(frozen=True)
class Anchor:
    """基地外的既有紋理錨點。道路骨架必須接上它們（ticket 07 的硬約束）。"""

    kind: Literal["既有計畫道路", "溝渠", "既有社區"]
    geom: Any
    name: str = ""


@dataclass(frozen=True)
class Context:
    """對位結果。由 build_context() 產生，ticket 04 補齊。"""

    plan_area: str | None = None  # 都市計畫區名
    plan_no: str | None = None  # 計畫案號
    zone_source: str = "未取得"  # "縣市圖台" / "本機shp(2019粗版)" / "未取得"
    neighbor_zones: tuple[dict, ...] = ()
    anchors: tuple[Anchor, ...] = ()
    slope_pct: float | None = None  # None ＝ 需人工確認
    slope_source: str = "未取得"
    notes: tuple[str, ...] = ()  # 待人工確認事項


# ---------------------------------------------------------------- 配置


# 合法的用地類別。**這是白名單，不是說明文字。**
#
# 初版把 use 定成自由字串，只在 docstring 列合法值。實測後果：`兒童遊樂場用地`
# （多打「用地」二字，而都市計畫書圖的用地代碼慣例確實常帶這兩字）或尾隨空白，
# 都會讓該筆用地從所有比例的分子中**靜默消失**，沒有例外也沒有警告。
# ticket 05 的 DXF adapter 依 CAD 圖層名產生 use，而圖層命名不一致是已知的髒資料
# 型態——這道柵欄擋的是下游 5 張票的同類錯誤。
VALID_USES = frozenset(
    {
        "住宅區",
        "商業區",
        "工業區",
        "道路用地",
        "公園",
        "綠地",
        "廣場",
        "兒童遊樂場",
        "公園兼滯洪池",  # ★地下式滯洪：公園全額計入三十六點分子
        "滯洪池",  # ★地面式滯洪：獨立用地，不計入三十六點分子
        "停車場",
        "公用設備用地",
    }
)


class UnknownUseError(ValueError):
    """用地類別不在白名單內。硬錯，不得靜默略過。"""


@dataclass(frozen=True)
class Parcel:
    """配置中的一塊用地。use 必須是 VALID_USES 之一。"""

    use: str
    geom: Any
    area_m2: float

    def __post_init__(self) -> None:
        if self.use not in VALID_USES:
            raise UnknownUseError(
                f"未知的用地類別：{self.use!r}。"
                f"合法值：{sorted(VALID_USES)}。"
                "新增類別請同時更新 VALID_USES 與 metrics.py 的分類集合，"
                "否則該用地會從比例分子中消失。"
            )


@dataclass(frozen=True)
class Layout:
    """一個候選土地使用配置。"""

    layout_id: str
    parcels: tuple[Parcel, ...]
    params: dict = field(default_factory=dict)  # 產生它的掃描參數，供追溯與重現


@dataclass(frozen=True)
class LayoutMetrics:
    """**`evaluate()` 的唯一輸入資料**——全部是已解析的純量。

    這個型別存在的理由就是把 evaluate 隔離在幾何與 I/O 之外。新增判準若需要新的
    量測值，加在這裡，並在 metrics_from_layout() 補上如何算；不要讓 evaluate 自己
    去摸幾何。
    """

    total_area_m2: float  # 申請變更總面積（多數比例的分母）

    # ── 三十四點的三個法定成分。★ 是「公設＋公用設備用地＋代用地」三項，不是兩項。
    #    公用設備用地（變電所、加壓站、污水處理設施等）在都市計畫法上與公共設施
    #    用地並列，是獨立類別。初版漏列，會讓「38% 公設＋3% 污水處理用地」這種
    #    合規方案（合計 41%）被算成 38% 而假性不通過。
    public_facility_area_m2: float = 0.0  # 範圍內實設公共設施用地
    utility_facility_area_m2: float = 0.0  # 公用設備用地
    substitute_land_area_m2: float = 0.0  # 代用地（位於申請範圍外，計入分子不進分母）

    # 四十二之一：採自辦市地重劃者，公設用地比率不含以原公有道路、溝渠、河川及
    # 未登記地「抵充」之部分。ticket 07 會刻意把道路錨定在既有溝渠軸線上，
    # 因此生成器會系統性產出壓在溝渠上的道路——這個減項不是遙遠的假設。
    # 量測方式由 ticket 06/07 補；None ＝ 未量測（≠ 無抵充）。
    offset_public_land_m2: float | None = 0.0

    park_green_plaza_playground_m2: float = 0.0  # 公園＋綠地＋廣場＋兒童遊樂場
    commercial_area_m2: float = 0.0  # 社區性商業使用

    access_road_width_m: float | None = None  # 聯外道路寬度
    connection_width_m: float | None = None  # 形狀連接部分最小寬度
    setback_m: float | None = None  # 隔離綠地或退縮建築距離
    sidewalk_width_m: float | None = None  # 人行步道寬度

    building_coverage_pct: float | None = None  # 建蔽率
    floor_area_ratio_pct: float | None = None  # 平均容積率

    slope_pct: float | None = None  # 平均坡度；None ＝ 需人工確認
    target_zone: str = "住宅區"  # 變更為何種分區，決定部分門檻分支


# ---------------------------------------------------------------- 判準與結果


@dataclass(frozen=True)
class GateItem:
    id: str
    名稱: str
    條號: str
    類型: str
    provenance: str
    passed: bool | None  # None ＝ 資料不足，無法判定（≠ 不通過）
    actual: float | None
    threshold: float | None
    unit: str
    note: str = ""


@dataclass(frozen=True)
class GateResult:
    items: tuple[GateItem, ...]
    layer2_missing: bool = False
    layer2_plan_area: str | None = None

    @property
    def status(self) -> Literal["通過", "不通過", "未完成判定"]:
        """**結論欄位。所有對外顯示與下游閘門一律用這個，不要用 `passed`。**

        三態不可壓成二態。`passed=None` 既不等於 False，也不等於 True——
        初版的 `passed` property 用 `all(i.passed is not False)` 把「全項無法判定」
        判成通過，比較表首頁會印「通過」，而一個聯外道路只有 6 公尺的方案
        會因為該類型尚未實作而拿到綠燈。那正是本專案最高危害的錯誤型態。
        """
        if any(i.passed is False for i in self.items):
            return "不通過"
        if any(i.passed is None for i in self.items):
            return "未完成判定"
        return "通過"

    @property
    def passed(self) -> bool:
        """**僅表示「有無明確違規」，不等於合規結論。**

        要判斷方案是否可進入評分／輸出，用 `status == "通過"`。
        保留本 property 是為了「已知違規」的快速過濾，不是為了當結論。
        """
        return all(i.passed is not False for i in self.items)

    @property
    def undetermined(self) -> tuple[GateItem, ...]:
        return tuple(i for i in self.items if i.passed is None)


@dataclass(frozen=True)
class Scores:
    公設效益: float
    街廓方正度: float
    道路效率: float
    加權總分: float


@dataclass(frozen=True)
class Evaluation:
    gate: GateResult
    scores: Scores | None = None  # 未通過 Gate 者不計分（spec：Gate 與 Score 嚴格分離）


# ---------------------------------------------------------------- 接縫簽章
#
# read_site(source)                        -> Site
# build_context(site, paths)               -> Context
# generate(site, context, params)          -> Sequence[Layout]
# evaluate(metrics, ruleset)               -> Evaluation      ★純函數
#
# 實作分別在 site.py / context.py / generate.py / evaluate.py。

__all__ = [
    "Site",
    "Anchor",
    "Context",
    "Parcel",
    "Layout",
    "LayoutMetrics",
    "GateItem",
    "GateResult",
    "Scores",
    "Evaluation",
    "Sequence",
]
