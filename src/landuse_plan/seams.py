# -*- coding: utf-8 -*-
"""四個接縫的型別與簽章（ticket 01 定死，下游 11 張票全部繼承）。

接縫設計的核心決定：**`evaluate()` 是純函數**。

它吃 `LayoutMetrics`——一組已經解析成數值的量測結果——而不是幾何、不是檔案路徑、
不是圖層。所有外部資料（坡度百分比、周邊分區清單、聯外道路寬度）在進入 evaluate
之前就已經化為值。

這樣做的代價是多一層轉換；換到的是判準測試不依賴 33GB 圖資、不依賴線上圖台、
不依賴 DEM，可以純資料驅動、跑得飛快、不會因為圖台掛掉而變紅。規範 52 點的邊界值
測試全部落在這一層，那是本產線測試量最大的地方，不能讓它慢也不能讓它脆。
（本規範全 5 章 **52** 點，依 71 層筆記 verified 2026-07-29；初版文件誤寫 62 點，
ticket 02 更正——條文總數寫錯會讓接手者去找 10 個不存在的點次。）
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
    # 都市計畫「種類」：直轄市計畫／省轄市計畫／縣轄市計畫／鄉街計畫／鎮計畫／特定區計畫。
    # 十二Ⅰ 的最小面積門檻（3 或 5 公頃）由它決定，與 plan_area（計畫區名）不同一件事。
    # ticket 04 由計畫書名稱／圖台屬性判定；未判定時十二點回「未完成判定」。
    plan_category: str | None = None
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
        # 公園用地兼作**地下**滯洪設施。依《都市計畫公共設施用地多目標使用辦法》
        # §3③「地下作自來水、再生水、下水道系統相關設施或滯洪設施」不受附表限制，
        # 地面仍為可用之公園，故計入三十六點分子。
        # ⚠ 仍受附表跨表通用門檻拘束：開挖面積／公園面積 ≤50%、覆土深度 ≥2 公尺。
        "公園兼滯洪池",
        # **地面式**滯洪池（獨立滯洪設施用地）。★ 不計入三十六點分子。
        # 多目標使用辦法§3③ 的免附表限制只及於「**地下**」滯洪設施；地面式滯洪池
        # 既不在公園之平面多目標使用附表項目內，其水面也不是可供公眾使用之公園、
        # 綠地、廣場或兒童遊樂場。
        # ticket 02 新增本類別，是為了讓「不計入」**表達得出來**：沒有這個類別，
        # 生成器想標也只能標成公園兼滯洪池，8% 的滯洪水面會直接灌進三十六點的 10%。
        "滯洪池",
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
    # ★ 預設是 None 不是 0.0：0.0 的語意是「已量測，抵充為零」，而在 ticket 07
    #   接上之前根本沒有人量過。預設 0.0 等於替使用者宣稱「本案沒有抵充地」，
    #   那正是本檔其他欄位一致避免的靜默預設。
    offset_public_land_m2: float | None = None

    park_green_plaza_playground_m2: float = 0.0  # 公園＋綠地＋廣場＋兒童遊樂場
    # 其中屬「公園兼滯洪池」者。★ 已包含在上一欄之內，不是另一筆——單獨開欄是為了
    # 讓三十六點的診斷印得出多目標使用辦法的附表條件（開挖 ≤50%、覆土 ≥2m），
    # 以及讓「2% 真公園＋8% 滯洪」這種組成在報表上看得見。
    park_detention_area_m2: float = 0.0
    commercial_area_m2: float = 0.0  # 社區性商業使用

    # 二十、二十一：可建築用地面積（住宅區＋商業區＋工業區）。
    # 平均坡度 ≥30% 時「以開放性公共設施使用為限，不得建築」，此值必須為 0。
    buildable_area_m2: float | None = None

    access_road_width_m: float | None = None  # 聯外道路寬度
    connection_width_m: float | None = None  # 形狀連接部分最小寬度
    setback_m: float | None = None  # 隔離綠地或退縮建築距離
    sidewalk_width_m: float | None = None  # 人行步道寬度

    building_coverage_pct: float | None = None  # 建蔽率
    floor_area_ratio_pct: float | None = None  # 平均容積率

    slope_pct: float | None = None  # 平均坡度；None ＝ 需人工確認
    target_zone: str = "住宅區"  # 變更為何種分區，決定部分門檻分支

    # ── ticket 02 新增。**全部預設 None ＝ 未量測**，不是「條件不成立」。
    #    這幾個值都不是從 Layout 幾何算得出來的（它們描述基地本身或計畫屬性），
    #    由 ticket 04 的 build_context 與 ticket 06 的生成參數注入。

    # 十二Ⅰ：最小面積門檻依「都市計畫種類」分 3 公頃／5 公頃兩支。
    # ★ 不可預設任一支——預設 3 公頃會讓特定區計畫的案子在 3~5 公頃間被誤判通過。
    plan_category: str | None = None  # 直轄市計畫／省轄市計畫／縣轄市計畫／鄉街計畫／鎮計畫／特定區計畫

    # 十二Ⅱ：面積門檻的四款例外（及二之一之排除條款）。填入主張之款次描述。
    # ★ 例外之「認定」屬都委會裁量，產線不得因申請人主張而自行判為通過；
    #   有主張時本項回「未完成判定」並在 note 載明，交人工確認。
    area_exemption: str | None = None

    # 十三後段：「為既成道路或都市計畫道路分隔者，視同完整連接」。
    # True ＝ 已確認屬該情形（視同完整連接）／False ＝ 已確認不屬／None ＝ 未判定。
    connection_severed_by_road: bool | None = None

    # 二十六：**須設置**隔離綠地或退縮建築之毗鄰邊界「數量」。
    #
    # ★ 刻意用計數而不是 bool。初版是 `setback_exempt: bool`，約定為「全部毗鄰邊界
    #   皆屬但書豁免才為 True」——但那是一個只寫在註解裡的約定。ticket 04 若照
    #   直覺實作成「任一側臨河即 True」，一個三面臨農業區、完全沒有退縮的方案
    #   就會通過二十六點，而且不會有任何徵兆。
    #   改成計數之後，語意由型別本身承擔：0 ＝ 全部邊界皆屬但書豁免（免設）；
    #   >0 ＝ 有 N 段邊界須設置，`setback_m` 是這 N 段的最小值；None ＝ 尚未判定。
    setback_required_boundary_count: int | None = None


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
    # 本條是否適用於本案。False ＝ 條文本身不規範此種案件（例：三十點只規範
    # 「變更為住宅社區」，變更為工業區時它不適用）。
    # ★「不適用」與「無法判定」是兩件事：前者永遠不會有答案，後者是還沒量到。
    #   若把不適用寫成無法判定，每一件工業區案都會永遠停在「未完成判定」。
    適用: bool = True
    # 判準檔的條文備註與查證，原樣帶到輸出。
    # ★ 這兩欄不是裝飾。備註裡裝的是防誤讀警語——十四點「寬度過關不等於本點過關」、
    #   三十四點代用地 5% 及於工業區屬逐字解讀、二十六點 setback_m 的取值語意。
    #   若只到 evaluate 為止，規劃人員在 xlsx 上只看得到「三十四 代用地 0.04 ≥0.05
    #   不通過」，看不出這是一個有爭議的解讀，也就無從在答詢時提出。
    條文備註: str = ""
    查證: str = ""


@dataclass(frozen=True)
class ManualItem:
    """待人工確認項目——**不可計算的條文**。

    ★ 它刻意**不是** GateItem：GateItem 進 Gate 逐項表，會被讀成「檢核過了」。
      程序要件（協議書、捐地、目的事業主管機關同意）與論述要求（都市設計、
      防災計畫）沒有可比較的量值，把它們塞進 Gate 只能永遠回「無法判定」，
      使用者會學會忽略那個顏色，真正未量測的可計算條文就跟著被忽略。
    """

    id: str
    名稱: str
    條號: str
    理由: str  # 為什麼不可計算
    provenance: str
    級別: str = "應辦"
    查證: str = ""


@dataclass(frozen=True)
class GateResult:
    items: tuple[GateItem, ...]
    layer2_missing: bool = False
    layer2_plan_area: str | None = None
    manual_items: tuple[ManualItem, ...] = ()

    @property
    def applicable(self) -> tuple[GateItem, ...]:
        return tuple(i for i in self.items if i.適用)

    @property
    def status(self) -> Literal["通過", "不通過", "未完成判定"]:
        """**結論欄位。所有對外顯示與下游閘門一律用這個，不要用 `passed`。**

        三態不可壓成二態。`passed=None` 既不等於 False，也不等於 True——
        初版的 `passed` property 用 `all(i.passed is not False)` 把「全項無法判定」
        判成通過，比較表首頁會印「通過」，而一個聯外道路只有 6 公尺的方案
        會因為該類型尚未實作而拿到綠燈。那正是本專案最高危害的錯誤型態。

        ★ 不適用的條文不參與結論——否則工業區案會被三十點（住宅社區專屬）
          永遠卡在「未完成判定」。

        ★★ 空清單必須回「未完成判定」。這是 ticket 01 review 的 S-1 那個洞換一個
           入口：`any()` 對空序列回 False，兩個 any 都不成立就掉到 return "通過"。
           可達路徑真實存在——判準 YAML 的頂層鍵打錯字時，
           `doc.get("檢核項目") or []` 不會報錯，只會回空清單，於是**每一個方案都
           印「通過」**。沒有檢核過任何一條，不叫通過。
        """
        items = self.applicable
        if not items:
            return "未完成判定"
        if any(i.passed is False for i in items):
            return "不通過"
        if any(i.passed is None for i in items):
            return "未完成判定"
        return "通過"

    @property
    def passed(self) -> bool:
        """**僅表示「有無明確違規」，不等於合規結論。**

        要判斷方案是否可進入評分／輸出，用 `status == "通過"`。
        保留本 property 是為了「已知違規」的快速過濾，不是為了當結論。

        ★ 空清單回 False：`all()` 對空序列回 True，會讓「一條都沒檢核」被當成
          「沒有已知違規」而放進下游快速過濾。同 status 的理由。
        """
        items = self.applicable
        if not items:
            return False
        return all(i.passed is not False for i in items)

    @property
    def undetermined(self) -> tuple[GateItem, ...]:
        return tuple(i for i in self.applicable if i.passed is None)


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
    "ManualItem",
    "Scores",
    "Evaluation",
    "Sequence",
]
