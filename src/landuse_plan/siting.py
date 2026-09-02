# -*- coding: utf-8 -*-
"""配置作業順序與參數 — 載入 `config/rules/公設配置策略.yaml`。

## 這一層的地位

規則分三級 provenance（法條 > 使用者專業判斷 > 設計判斷），載入時強制每一步、
每一項參數都有 provenance，缺就硬錯——理由是這些規則長得跟判準很像（都是 YAML、
都有依據欄），一旦混為一談，使用者會以為「鄰里公園配鄰社區側」是法定要求。

**改這份 YAML 不會改變任何合規判定**：判定一律由 `evaluate()` 依 Layer 1／
Layer 2 執行。唯一的例外是 `隔離綠帶寬度_m`——它是二十六點的法定下限，
載入時小於 10 即硬錯，因為調小它會產出違法配置。

## ★ 2026-09-01（ticket 06R）：「補足比例」策略模型已退場

初版有三個策略（A_公園鄰社區／B_綠帶環繞／C_中央公園），各自帶一組
`補足比例` 向量，把「湊到 40% 公設」的缺口依比例瓜分給公園／綠地／滯洪，
並在某項份額小於最小街廓面積時把它重分配掉。

隔離綠帶量化之後這個前提不成立：善化案毗鄰農業區 904.8 m × 10 m ＝ 9,048 ㎡
＝ 基地 10.70%，**單獨即超過三十六點的 10% 下限**。綠地不是湊出來的，
是法定義務側先扣的。連帶「份額過小則重分配」也隨之退場——它解決的問題
（比例份額小於最小街廓面積）只在比例模型下存在。

作廢對象與理由記在 YAML 的 `已作廢` 節，不是只留在 commit 訊息裡。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import yaml
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from .seams import VALID_USES, Context, UnknownUseError

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STRATEGY_FILE = REPO_ROOT / "config" / "rules" / "公設配置策略.yaml"

# 二十六點的法定下限。YAML 給的隔離綠帶寬度低於此值即硬錯。
LEGAL_GREENBELT_MIN_WIDTH_M = 10.0

# 道路方位基準的合法值。★ `正向` 為使用者 2026-09-01 的專業判斷；
#   `順基地軸` 是 06R 的行為（主軸沿出入口的內向法向），保留以供切回與對照。
# ★ 2026-09-02 使用者定案：預設為**主導邊界**。`正向` 由 06R2 的預設降為選項
#   （善化的主導邊界偏離正向僅約 4.5~6°，「正東西南北向」是對同一件事的近似描述；
#   硬性正向在主導邊界偏離較大的基地上會全是楔形）。
ROAD_ORIENTATIONS: tuple[str, ...] = ("主導邊界", "正向", "順基地軸")

# 方位名 → 單位向量。「中」為特例：以離基地重心最近者為優先。
_COMPASS: dict[str, tuple[float, float]] = {
    "北": (0.0, 1.0),
    "南": (0.0, -1.0),
    "東": (1.0, 0.0),
    "西": (-1.0, 0.0),
    "中": (0.0, 0.0),
}

# 方位偏好 → 可用來實算方向的錨點種類。無對應者恆走退回值。
#
# ⚠ 06R 的方位一律優先由**判讀**（04b）決定（排水出口側、隔離綠帶義務側、
#   既有社區介面都是判讀量得的決定性事實）；本表只是判讀也沒有該項時的第二層。
#   「鄰既有排水路側」保留在表內是為了相容既有 YAML，但 06R **不使用它**
#   ——滯洪配置依 `基地判讀規則.yaml` `drainage_outlet`（使用者專業判斷級）
#   走臨計畫道路側，方向與「鄰既有排水路側」相反。
_PREF_ANCHOR: dict[str, str | None] = {
    "鄰既有社區側": "既有社區",
    "鄰既有排水路側": "排水渠道",
    "鄰主要道路側": "計畫道路",
    "鄰農業區側": None,  # 周邊分區目前只有屬性沒有幾何，無法實算
    "基地重心": None,
}


class StrategyError(ValueError):
    """配置規則 YAML 有問題。硬錯——靜默修補會讓使用者看不見自己改壞了什麼。"""


@dataclass(frozen=True)
class Step:
    """作業順序的一步。`依據` 會原樣寫進 `Layout.params["作業順序"]`。"""

    序: int
    項目: str
    規則: str
    provenance: str
    依據: str
    附註: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlacementParams:
    """配置參數（數值）。每一項在 YAML 都有獨立的 provenance 與依據欄。"""

    隔離綠帶寬度_m: float
    隔離綠帶最小可編定面積_m2: float
    道路層級寬度_m: dict[str, float]
    街廓目標面積_m2: tuple[float, ...]
    街廓深度下限_m: float
    街廓深度上限_m: float
    出入口位置檔位: tuple[float, ...]
    鄰里公園最小面積_m2: float
    滯洪設施最小佔基地比例: float
    滯洪偏離臨路段側門檻_m: float
    道路方位基準: str
    正向容差_度: float
    道路對位邊界容差_度: float
    道路層級寬度上限_m: float
    路口截角_m: float
    出入口處數: int
    出入口最小間距_m: float
    綠帶收邊排平行容差_度: float
    綠帶收邊排深度階梯: tuple[float, ...]
    綠帶收邊排最大佔可配置範圍比: float
    公設目標比例: dict[str, float]
    公園綠地目標比例: float
    餘裕: float
    道路率合理區間: tuple[float, float]
    provenance: dict[str, str]

    def public_target_ratio(self, target_zone: str) -> float:
        if target_zone not in self.公設目標比例:
            raise StrategyError(
                f"配置參數未定義變更後分區「{target_zone}」的公設目標比例。"
                f"已定義：{sorted(self.公設目標比例)}。"
                "不得以其他分區的值代用——三十四點的門檻依分區而異。"
            )
        return float(self.公設目標比例[target_zone]) + float(self.餘裕)


@dataclass(frozen=True)
class Hygiene:
    最小街廓寬度_m: float
    最小街廓面積_m2: float
    銳角門檻_度: float
    碎片歸屬用地: str
    provenance: str


@dataclass(frozen=True)
class PlacementRules:
    版本: str
    更新日期: str
    hygiene: Hygiene
    params: PlacementParams
    steps: tuple[Step, ...]
    方位預設: dict[str, str]
    方位預設_provenance: str
    source: str


def _require(d: dict, key: str, where: str) -> Any:
    if key not in d:
        raise StrategyError(f"{where} 缺必要欄位 `{key}`")
    return d[key]


def _require_provenance(d: dict, key: str, where: str) -> str:
    v = d.get(f"{key}_provenance")
    if not v:
        raise StrategyError(
            f"{where} 的 `{key}` 缺 `{key}_provenance`。"
            "本檔混有法條與設計判斷，缺 provenance 的數值無法判斷改動它是否違法。"
        )
    if not d.get(f"{key}_依據"):
        raise StrategyError(f"{where} 的 `{key}` 缺 `{key}_依據`")
    return str(v)


def load_placement_rules(path: Path | None = None) -> PlacementRules:
    p = Path(path) if path else DEFAULT_STRATEGY_FILE
    if not p.exists():
        raise StrategyError(f"找不到配置規則：{p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise StrategyError(f"{p} 內容不是對應表")

    # ── 畸零地處理
    h = _require(raw, "畸零地處理", str(p))
    if not h.get("provenance"):
        raise StrategyError("畸零地處理缺 provenance——設計判斷必須標明來源")
    frag_use = _require(h, "碎片歸屬用地", "畸零地處理")
    if frag_use not in VALID_USES:
        raise UnknownUseError(
            f"畸零地處理的 碎片歸屬用地 {frag_use!r} 不在 VALID_USES。"
            f"合法值：{sorted(VALID_USES)}"
        )
    hygiene = Hygiene(
        最小街廓寬度_m=float(_require(h, "最小街廓寬度_m", "畸零地處理")),
        最小街廓面積_m2=float(_require(h, "最小街廓面積_m2", "畸零地處理")),
        銳角門檻_度=float(_require(h, "銳角門檻_度", "畸零地處理")),
        碎片歸屬用地=frag_use,
        provenance=str(h["provenance"]),
    )

    # ── 作業順序
    prog = _require(raw, "作業順序", str(p))
    steps: list[Step] = []
    for s in _require(prog, "步驟", "作業順序"):
        where = f"作業順序第 {s.get('序')} 步（{s.get('項目')}）"
        for k in ("序", "項目", "規則", "provenance", "依據"):
            if not s.get(k):
                raise StrategyError(f"{where} 缺必要欄位 `{k}`")
        extra = tuple(
            f"{k}：{v}"
            for k, v in s.items()
            if k not in ("序", "項目", "規則", "provenance", "依據")
        )
        steps.append(
            Step(
                序=int(s["序"]), 項目=str(s["項目"]), 規則=str(s["規則"]),
                provenance=str(s["provenance"]), 依據=str(s["依據"]), 附註=extra,
            )
        )
    if not steps:
        raise StrategyError(f"{p} 的 `作業順序.步驟` 為空")
    if [s.序 for s in steps] != sorted(s.序 for s in steps):
        raise StrategyError(
            "作業順序的步驟未依 `序` 遞增排列。★ 這個順序**不可調換**"
            "（隔離綠帶先扣、出入口再定、路網才畫），排錯了生成器會照錯的順序做。"
        )

    # ── 配置參數
    q = _require(raw, "配置參數", str(p))
    prov: dict[str, str] = {}
    for key in (
        "隔離綠帶寬度_m", "隔離綠帶最小可編定面積_m2", "道路層級寬度_m",
        "街廓目標面積_m2", "街廓深度上下限_m", "出入口位置檔位",
        "鄰里公園最小面積_m2", "滯洪設施最小佔基地比例",
        "滯洪偏離臨路段側門檻_m", "道路方位基準", "正向容差_度",
        "道路對位邊界容差_度", "道路層級寬度上限_m", "路口截角_m",
        "出入口處數", "出入口最小間距_m",
        "綠帶收邊排平行容差_度", "綠帶收邊排深度階梯",
        "綠帶收邊排最大佔可配置範圍比", "公設目標比例",
        "公園綠地目標比例", "餘裕", "道路率合理區間",
    ):
        _require(q, key, "配置參數")
        prov[key] = _require_provenance(q, key, "配置參數")

    gb_w = float(q["隔離綠帶寬度_m"])
    if gb_w < LEGAL_GREENBELT_MIN_WIDTH_M:
        raise StrategyError(
            f"隔離綠帶寬度 {gb_w:g} m 小於審議規範二十六點的法定下限 "
            f"{LEGAL_GREENBELT_MIN_WIDTH_M:g} m。"
            "★ 本項不是設計判斷，是法條：調小它會讓生成器產出**違法**的配置，"
            "而三個比例（三十四／三十六）照樣算得出來、Gate 也不會指向這裡。"
        )

    tiers = {str(k): float(v) for k, v in q["道路層級寬度_m"].items()}
    from .subdivide import TIER_ORDER

    missing = [t for t in TIER_ORDER if t not in tiers]
    if missing:
        raise StrategyError(
            f"道路層級寬度_m 缺 {missing}；必須齊備 {list(TIER_ORDER)}。"
            "缺一層等於那個層級不存在，而「道路層級真的形成」是本票的驗收條件。"
        )
    上限 = float(q["道路層級寬度上限_m"])
    寬的 = {k: v for k, v in tiers.items() if v > 上限}
    if 寬的:
        raise StrategyError(
            f"道路層級寬度 {寬的} 超過上限 {上限:g} 公尺。"
            "★ 通過審議之實案侵蝕法實測 **≥20 公尺佔 0.0%** —— 那一級不存在於已通過"
            "審議的配置。調寬它會讓交付的配置偏離已核准的量級，"
            "而三個比例照樣算得出來、Gate 也不會紅（無聲錯誤）。"
        )
    if not (tiers["主要道路"] > tiers["次要道路"] >= tiers["服務道路"]):
        raise StrategyError(
            f"道路層級寬度必須遞減（主 > 次 ≥ 服），實得 {tiers}。"
            "層級寬度不遞減時，寬度分布無法用來驗證層級有沒有形成"
            "（初版的失效正是「層級按遞迴深度給，實際上沒有形成」）。"
        )

    depths = [float(x) for x in q["街廓深度上下限_m"]]
    if len(depths) != 2 or depths[0] >= depths[1]:
        raise StrategyError(f"街廓深度上下限_m 必須是 [下限, 上限] 且下限 < 上限，實得 {depths}")
    rr = [float(x) for x in q["道路率合理區間"]]
    if len(rr) != 2 or rr[0] >= rr[1]:
        raise StrategyError(f"道路率合理區間必須是 [下限, 上限] 且下限 < 上限，實得 {rr}")
    entries = tuple(float(x) for x in q["出入口位置檔位"])
    if not entries or any(not (0.0 < t < 1.0) for t in entries):
        raise StrategyError(
            f"出入口位置檔位必須落在 (0, 1) 開區間內，實得 {list(entries)}。"
            "0 與 1 是臨路段的端點，出入口會貼在介面轉角上。"
        )
    blocks = tuple(float(x) for x in q["街廓目標面積_m2"])
    if not blocks or any(b <= 0 for b in blocks):
        raise StrategyError(f"街廓目標面積_m2 必須為正，實得 {list(blocks)}")
    if str(q["道路方位基準"]) not in ROAD_ORIENTATIONS:
        raise StrategyError(
            f"道路方位基準 {q['道路方位基準']!r} 不是 {list(ROAD_ORIENTATIONS)} 之一。"
            "★ 本項為**使用者專業判斷**級（2026-09-01「道路希望為正東西南北向」），"
            "打錯字不得靜默退回預設——那會讓使用者已明確表達的配置意圖無聲消失。"
        )
    ladder = tuple(float(x) for x in q["綠帶收邊排深度階梯"])
    if not ladder or any(not (0.0 < x <= 1.0) for x in ladder) or list(ladder) != sorted(
        ladder, reverse=True
    ):
        raise StrategyError(
            f"綠帶收邊排深度階梯必須是 (0, 1] 內遞減的係數序列，實得 {list(ladder)}。"
            "遞減是**確定性**所需：取第一個可用者，順序變了結果就變了。"
        )

    params = PlacementParams(
        隔離綠帶寬度_m=gb_w,
        隔離綠帶最小可編定面積_m2=float(q["隔離綠帶最小可編定面積_m2"]),
        道路層級寬度_m=tiers,
        街廓目標面積_m2=blocks,
        街廓深度下限_m=depths[0],
        街廓深度上限_m=depths[1],
        出入口位置檔位=entries,
        鄰里公園最小面積_m2=float(q["鄰里公園最小面積_m2"]),
        滯洪設施最小佔基地比例=float(q["滯洪設施最小佔基地比例"]),
        滯洪偏離臨路段側門檻_m=float(q["滯洪偏離臨路段側門檻_m"]),
        道路方位基準=str(q["道路方位基準"]),
        正向容差_度=float(q["正向容差_度"]),
        道路對位邊界容差_度=float(q["道路對位邊界容差_度"]),
        道路層級寬度上限_m=float(q["道路層級寬度上限_m"]),
        路口截角_m=float(q["路口截角_m"]),
        出入口處數=int(q["出入口處數"]),
        出入口最小間距_m=float(q["出入口最小間距_m"]),
        綠帶收邊排平行容差_度=float(q["綠帶收邊排平行容差_度"]),
        綠帶收邊排深度階梯=tuple(float(x) for x in q["綠帶收邊排深度階梯"]),
        綠帶收邊排最大佔可配置範圍比=float(q["綠帶收邊排最大佔可配置範圍比"]),
        公設目標比例={str(k): float(v) for k, v in q["公設目標比例"].items()},
        公園綠地目標比例=float(q["公園綠地目標比例"]),
        餘裕=float(q["餘裕"]),
        道路率合理區間=(rr[0], rr[1]),
        provenance=prov,
    )

    # ── 方位預設
    az = _require(raw, "方位預設", str(p))
    if not az.get("provenance"):
        raise StrategyError("方位預設缺 provenance")
    az_map = dict(_require(az, "對應", "方位預設"))
    for k, v in az_map.items():
        if v not in _COMPASS:
            raise StrategyError(f"方位預設 {k} 的退回方位 {v!r} 不是 {sorted(_COMPASS)} 之一")

    return PlacementRules(
        版本=str(raw.get("版本", "")),
        更新日期=str(raw.get("更新日期", "")),
        hygiene=hygiene,
        params=params,
        steps=tuple(steps),
        方位預設=az_map,
        方位預設_provenance=str(az["provenance"]),
        source=str(p),
    )


# ---------------------------------------------------------------- 方向解析


@dataclass(frozen=True)
class Direction:
    """一個配置方向。`computed` 為假時，區位是**規則推定**不是計算結果。"""

    vector: tuple[float, float]
    basis: str  # 寫進方案 params 的一句話
    computed: bool


def direction_towards(
    site_geom: BaseGeometry, target: tuple[float, float], basis: str
) -> Direction:
    """自基地重心指向一個**判讀量得**的位置。`computed=True`。

    06R 的公設區位主要走這一條：排水出口側（＝主要臨路段中點）、
    既有社區側（＝既有社區介面中點或既有街道端頭）都是判讀的決定性事實，
    不是方位預設表的退回值。
    """
    c = site_geom.centroid
    dx, dy = target[0] - c.x, target[1] - c.y
    n = math.hypot(dx, dy)
    if n <= 1e-9:
        return Direction(vector=(0.0, 0.0), basis=basis + "（與基地重心重合，視為置中）", computed=True)
    return Direction(vector=(dx / n, dy / n), basis=basis, computed=True)


def resolve_direction(
    pref: str, site_geom: BaseGeometry, context: Context | None, rules: PlacementRules
) -> Direction:
    """把方位偏好化為單位向量（第二層：判讀沒有該項時才用）。

    有錨點就從基地重心指向最近的同類錨點（實算）；沒有就退回 YAML 的固定方位，
    並把 `computed=False` 一路帶到方案 params。
    """
    kind = _PREF_ANCHOR.get(pref)
    anchors = tuple(context.anchors) if context else ()
    if kind:
        same = [a for a in anchors if a.kind == kind and a.geom is not None]
        if same:
            c = site_geom.centroid
            # 距離相同時以名稱與座標排序取定，確保確定性
            best = sorted(
                same,
                key=lambda a: (
                    round(c.distance(a.geom), 6),
                    a.name,
                    round(a.geom.centroid.x, 6),
                    round(a.geom.centroid.y, 6),
                ),
            )[0]
            t = best.geom.centroid
            dx, dy = t.x - c.x, t.y - c.y
            n = math.hypot(dx, dy)
            if n > 1e-9:
                return Direction(
                    vector=(dx / n, dy / n),
                    basis=f"{pref}：依錨點「{best.kind}{('・' + best.name) if best.name else ''}」實算方向",
                    computed=True,
                )

    fallback = rules.方位預設.get(pref)
    if fallback is None:
        raise StrategyError(f"方位偏好 {pref!r} 既無錨點可實算，方位預設表也未定義退回值")
    return Direction(
        vector=_COMPASS[fallback],
        basis=f"{pref}：無判讀亦無錨點資料，依方位預設表退回「{fallback}」——★規則推定，非計算",
        computed=False,
    )


def rank_blocks(blocks: Sequence[Polygon], site_geom: BaseGeometry, d: Direction) -> list[Polygon]:
    """依方向排序街廓，最符合偏好者在前。

    排序鍵全部四捨五入後再比，並以座標為 tiebreak——浮點微差造成的順序翻轉
    會直接讓「同輸入同輸出」失守。
    """
    c = site_geom.centroid
    vx, vy = d.vector
    zero = abs(vx) < 1e-12 and abs(vy) < 1e-12

    def key(p: Polygon):
        pc = p.centroid
        if zero:  # 「基地重心」：離重心越近越優先
            score = -math.hypot(pc.x - c.x, pc.y - c.y)
        else:
            score = (pc.x - c.x) * vx + (pc.y - c.y) * vy
        return (-round(score, 6), round(pc.x, 6), round(pc.y, 6), round(p.area, 6))

    return sorted(blocks, key=key)


__all__ = [
    "Step",
    "PlacementParams",
    "Hygiene",
    "PlacementRules",
    "StrategyError",
    "Direction",
    "LEGAL_GREENBELT_MIN_WIDTH_M",
    "ROAD_ORIENTATIONS",
    "load_placement_rules",
    "direction_towards",
    "resolve_direction",
    "rank_blocks",
    "DEFAULT_STRATEGY_FILE",
]
