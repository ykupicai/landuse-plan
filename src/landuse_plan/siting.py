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
# ★ 素地配置的校準來源（臺南全市都計圖歸納，provenance＝實測歸納）。
#   策略檔中值寫成 `取自歸納檔` 的參數，一律由這份檔案的指定節**當場讀出**，
#   不在策略檔另抄一份數字——抄兩份就會有一份過期，而過期的那份不會報錯。
DEFAULT_INDUCED_FILE = REPO_ROOT / "config" / "rules" / "臺南規劃參數_歸納.yaml"
# 《臺南市建築管理自治條例》附表：道路交叉截角長度（法條級，地方自治條例）。
DEFAULT_CHAMFER_FILE = REPO_ROOT / "config" / "rules" / "截角附表.yaml"

# 策略檔中表示「本值由歸納檔讀出」的記號。
INDUCED_MARK = "取自歸納檔"


def _first(v) -> float:
    return float(v[0] if isinstance(v, (list, tuple)) else v)


# 策略鍵 → (歸納檔中的節路徑, 轉換)。★ 路徑寫在程式裡、也必須寫在策略檔的
#   `<鍵>_來源節`，兩者不一致即硬錯：任一邊被改，另一邊會立刻知道。
#   ★ 層級名對照：本產線基地內的「主要道路」（自出入口進入的主軸）對應歸納檔的
#     **次要道路**（15~20 m）；歸納檔的「主要道路」（25~40 m）是基地外既有幹道，
#     素地基地內不新設。名稱不同、對象相同，寫在這裡不是只寫在註解裡。
INDUCED_KEYS: dict[str, tuple[str, Any]] = {
    "街廓目標面積_m2": (
        "街廓尺度.生成目標.面積ha",
        lambda v: [float(v["典型"]) * 1e4, float(v["上限"]) * 1e4],
    ),
    "街廓深度上下限_m": (
        "街廓尺度.生成目標.深度m",
        lambda v: [float(v["下限"]), float(v["上限"])],
    ),
    "街廓深寬比區間": (
        "街廓尺度.生成目標.深寬比",
        lambda v: [float(v["下限"]), float(v["上限"])],
    ),
    "道路率合理區間": (
        "道路層級.生成規則.道路面積占比目標",
        lambda v: [float(v["下限"]), float(v["上限"])],
    ),
    "道路層級寬度_m": (
        "道路層級.生成規則.基地內部層級",
        lambda v: {
            "主要道路": _first(v["次要"]),
            "次要道路": _first(v["集散"]),
            "服務道路": _first(v["服務"]),
        },
    ),
    "路寬整數檔_m": (
        "道路層級.生成規則.路寬只能取整數檔",
        lambda v: [float(x) for x in v],
    ),
}


def _dig(d: dict, path: str):
    cur: Any = d
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            raise StrategyError(f"歸納檔缺節 `{path}`（斷在 `{k}`）")
        cur = cur[k]
    return cur


def load_induced(path: Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_INDUCED_FILE
    if not p.exists():
        raise StrategyError(f"找不到歸納參數檔：{p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("provenance") != "實測歸納":
        raise StrategyError(f"{p} 的 provenance 必須是「實測歸納」")
    return raw


@dataclass(frozen=True)
class ChamferTable:
    """《臺南市建築管理自治條例》附表：路寬 × 路寬 → 截角（等腰三角形腰長）。

    查表規則（附註原文）：二、路寬非整數者四捨五入；五、切角為等腰三角形；
    六、交叉角度超過 120° 者無須截角。

    ★ 路寬落在表列兩欄之間（例如 16、18 m；表列 15 之後直接是 20）：取**不大於**
      該路寬的最大表列欄。附表未寫明此情形，這是本產線的**讀法**，
      `lookup()` 回傳時一併回報 `讀法` 欄，交付物上看得見。
    """

    widths: tuple[int, ...]
    rows: dict[int, tuple[int, ...]]
    max_angle_deg: float
    source: str

    @staticmethod
    def _round_half_up(x: float) -> int:
        return int(math.floor(float(x) + 0.5))

    def _col(self, w: float) -> tuple[int | None, str]:
        r = self._round_half_up(w)
        if r < self.widths[0]:
            return None, f"路寬 {w:g} m 小於附表最小欄 {self.widths[0]} m，附表不適用"
        fit = max(x for x in self.widths if x <= r)
        how = "表列" if fit == r else f"⚠ {r} m 不在表列，取不大於它的最大表列欄 {fit} m"
        return fit, how

    def lookup(self, w1: float, w2: float, angle_deg: float = 90.0) -> tuple[float | None, str]:
        if angle_deg > self.max_angle_deg:
            return None, f"交叉角 {angle_deg:.1f}° > {self.max_angle_deg:g}°，依附註六無須截角"
        a, ha = self._col(w1)
        b, hb = self._col(w2)
        if a is None or b is None:
            return None, ha if a is None else hb
        v = self.rows[a][self.widths.index(b)]
        return float(v), f"{a}×{b}→{v} m（{ha}；{hb}）"


def load_chamfer_table(path: Path | None = None) -> ChamferTable:
    p = Path(path) if path else DEFAULT_CHAMFER_FILE
    if not p.exists():
        raise StrategyError(f"找不到截角附表：{p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    ws = tuple(int(x) for x in raw["路寬欄"])
    rows = {int(k): tuple(int(x) for x in v) for k, v in raw["截角長度"].items()}
    if list(ws) != sorted(ws) or sorted(rows) != list(ws):
        raise StrategyError("截角附表的列鍵必須與 `路寬欄` 相同且遞增")
    for k, v in rows.items():
        if len(v) != len(ws):
            raise StrategyError(f"截角附表第 {k} 列有 {len(v)} 欄，應為 {len(ws)}")
    # ★ 附表依其性質必須對稱（A 路 × B 路 ＝ B 路 × A 路）。不對稱代表轉錄錯誤，
    #   而查表結果會隨「哪條路先列」而變——硬錯，不得默默取其中一邊。
    asym = [
        (a, b) for a in ws for b in ws
        if rows[a][ws.index(b)] != rows[b][ws.index(a)]
    ]
    if asym:
        raise StrategyError(f"截角附表不對稱（轉錄錯誤？）：{asym[:6]}")
    note = str(raw.get("附註", {}).get("六", ""))
    if "一百二十" not in note:
        raise StrategyError("截角附表附註六（交叉角超過 120° 免截）缺漏")
    return ChamferTable(widths=ws, rows=rows, max_angle_deg=120.0, source=str(p.name))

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
    路寬整數檔_m: tuple[float, ...]
    街廓深寬比區間: tuple[float, float]
    截角表: "ChamferTable"
    歸納來源: dict[str, str]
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


def load_placement_rules(
    path: Path | None = None,
    *,
    induced_path: Path | None = None,
    chamfer_path: Path | None = None,
) -> PlacementRules:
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
        "道路對位邊界容差_度", "路寬整數檔_m", "街廓深寬比區間",
        "出入口處數", "出入口最小間距_m",
        "綠帶收邊排平行容差_度", "綠帶收邊排深度階梯",
        "綠帶收邊排最大佔可配置範圍比", "公設目標比例",
        "公園綠地目標比例", "餘裕", "道路率合理區間",
    ):
        _require(q, key, "配置參數")
        prov[key] = _require_provenance(q, key, "配置參數")

    # ── 取自歸納檔的參數：當場由 臺南規劃參數_歸納.yaml 讀出
    induced = None
    歸納來源: dict[str, str] = {}
    q = dict(q)
    for key, val in list(q.items()):
        if val != INDUCED_MARK:
            continue
        if key not in INDUCED_KEYS:
            raise StrategyError(
                f"`{key}` 標為 `{INDUCED_MARK}`，但載入器不知道它對應歸納檔哪一節。"
                f"可取自歸納檔的鍵：{sorted(INDUCED_KEYS)}"
            )
        節, conv = INDUCED_KEYS[key]
        宣告節 = q.get(f"{key}_來源節")
        if 宣告節 != 節:
            raise StrategyError(
                f"`{key}_來源節` 為 {宣告節!r}，與載入器的對應 {節!r} 不一致。"
                "兩邊都要改，不能只改一邊——只改一邊時讀到的是另一個數字，而不會報錯。"
            )
        if prov.get(key) != "實測歸納":
            raise StrategyError(f"`{key}` 取自歸納檔，provenance 必須是「實測歸納」")
        if induced is None:
            induced = load_induced(induced_path)
        try:
            q[key] = conv(_dig(induced, 節))
        except (KeyError, TypeError, ValueError, IndexError) as e:
            raise StrategyError(
                f"歸納檔 `{節}` 的內容不符 `{key}` 所需格式（缺 {e}）"
            ) from e
        歸納來源[key] = f"臺南規劃參數_歸納.yaml § {節}"
    for key in INDUCED_KEYS:
        if key in q and q[key] != INDUCED_MARK and prov.get(key) == "實測歸納" and key not in 歸納來源:
            raise StrategyError(
                f"`{key}` 標 provenance＝實測歸納，卻在策略檔寫死數值——"
                f"實測歸納的值必須寫 `{INDUCED_MARK}` 由歸納檔讀出"
            )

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
    # ★ 路寬只能取整數規劃檔（歸納檔六：臺南都計劃設路寬集中在 8／10／12／15／20／
    #   30／40 m，不是連續分布）。不在檔內者硬錯——9.3 m、16 m 這類零碎值
    #   照樣算得出道路率，但不是任何都市計畫會劃設的寬度。
    #   ★ 06R3 初版的「≥20 m 硬錯」上限是由**通過審議之實案**量得的，素地盲測不得
    #     以實案數字為生成輸入，故由本護欄取代（20 m 在臺南是常見的劃設寬度）。
    整數檔 = tuple(sorted(float(x) for x in q["路寬整數檔_m"]))
    零碎 = {k: v for k, v in tiers.items() if v not in 整數檔}
    if 零碎:
        raise StrategyError(
            f"道路層級寬度 {零碎} 不在路寬整數檔 {list(整數檔)} 內。"
            "都市計畫劃設路寬是整數規劃檔，不得產出零碎值"
            "（歸納檔「道路層級」節：生成器應只從這幾檔挑）。"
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
    asp = [float(x) for x in q["街廓深寬比區間"]]
    if len(asp) != 2 or not (0.0 < asp[0] < asp[1] <= 1.0):
        raise StrategyError(f"街廓深寬比區間必須是 0 < 下限 < 上限 ≤ 1，實得 {asp}")
    截角表 = load_chamfer_table(chamfer_path)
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
        路寬整數檔_m=整數檔,
        街廓深寬比區間=(asp[0], asp[1]),
        截角表=截角表,
        歸納來源=歸納來源,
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
    "DEFAULT_INDUCED_FILE",
    "DEFAULT_CHAMFER_FILE",
    "INDUCED_KEYS",
    "INDUCED_MARK",
    "ChamferTable",
    "load_chamfer_table",
    "load_induced",
]
