# -*- coding: utf-8 -*-
"""公設配置策略 — 載入 `config/rules/公設配置策略.yaml` 並據以指派街廓用途。

## 這一層的地位

規則全部是**設計判斷**，不是法條。載入時強制每條都有 `provenance`，缺就硬錯——
理由是這些規則長得跟判準很像（都是 YAML、都有依據欄），一旦混為一談，
使用者會以為「公園配鄰社區側」是法定要求。`config/rules/公設配置策略.yaml`
的檔頭把兩者的地位差異寫死了。

## 無資料時的誠實

方位偏好（「鄰既有社區側」）要靠 `Context.anchors` 才能實算。ticket 04 之前
錨點恆為空，此時退回 YAML 的固定方位，並回傳 `computed=False`——呼叫端必須把
「此區位為規則而非計算」寫進方案 params。ticket 06 票面明列：
「無 DEM 時滯洪設施區位採鄰既有排水路側規則，並在輸出載明此為規則非計算」。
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

# 方位名 → 單位向量。「中」為特例：以離基地重心最近者為優先。
_COMPASS: dict[str, tuple[float, float]] = {
    "北": (0.0, 1.0),
    "南": (0.0, -1.0),
    "東": (1.0, 0.0),
    "西": (-1.0, 0.0),
    "中": (0.0, 0.0),
}

# 方位偏好 → 可用來實算方向的錨點種類。無對應者恆走退回值。
_PREF_ANCHOR: dict[str, str | None] = {
    "鄰既有社區側": "既有社區",
    "鄰既有排水路側": "溝渠",
    "鄰主要道路側": "既有計畫道路",
    "鄰農業區側": None,  # 周邊分區目前只有屬性沒有幾何，無法實算
    "基地重心": None,
}


class StrategyError(ValueError):
    """配置策略 YAML 有問題。硬錯——靜默修補會讓使用者看不見自己改壞了什麼。"""


@dataclass(frozen=True)
class Placement:
    """一條配置規則。"""

    use: str
    方位偏好: str
    補足比例: float
    依據: str
    規則非計算: bool = False
    警語: str = ""


@dataclass(frozen=True)
class Strategy:
    id: str
    名稱: str
    公設目標比例: dict[str, float]
    餘裕: float
    provenance: str
    依據: str
    placements: tuple[Placement, ...]

    def target_ratio(self, target_zone: str) -> float:
        if target_zone not in self.公設目標比例:
            raise StrategyError(
                f"策略 {self.id} 未定義變更後分區「{target_zone}」的公設目標比例。"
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
class SitingRules:
    版本: str
    更新日期: str
    hygiene: Hygiene
    方位預設: dict[str, str]
    方位預設_provenance: str
    strategies: tuple[Strategy, ...]
    source: str

    def strategy(self, sid: str) -> Strategy:
        for s in self.strategies:
            if s.id == sid:
                return s
        raise StrategyError(f"查無配置策略 {sid!r}；已載入：{[s.id for s in self.strategies]}")


def _require(d: dict, key: str, where: str) -> Any:
    if key not in d:
        raise StrategyError(f"{where} 缺必要欄位 `{key}`")
    return d[key]


def load_siting_rules(path: Path | None = None) -> SitingRules:
    p = Path(path) if path else DEFAULT_STRATEGY_FILE
    if not p.exists():
        raise StrategyError(f"找不到公設配置策略：{p}")
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise StrategyError(f"{p} 內容不是對應表")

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

    az = _require(raw, "方位預設", str(p))
    if not az.get("provenance"):
        raise StrategyError("方位預設缺 provenance")
    az_map = dict(_require(az, "對應", "方位預設"))
    for k, v in az_map.items():
        if v not in _COMPASS:
            raise StrategyError(f"方位預設 {k} 的退回方位 {v!r} 不是 {sorted(_COMPASS)} 之一")

    strategies: list[Strategy] = []
    for s in _require(raw, "配置策略", str(p)):
        sid = _require(s, "id", "配置策略")
        where = f"配置策略 {sid}"
        if not s.get("provenance"):
            raise StrategyError(f"{where} 缺 provenance——設計判斷必須標明來源，不得與法條混淆")
        placements: list[Placement] = []
        total = 0.0
        for item in _require(s, "配置", where):
            use = _require(item, "用地", where)
            if use not in VALID_USES:
                raise UnknownUseError(
                    f"{where} 的用地 {use!r} 不在 VALID_USES。合法值：{sorted(VALID_USES)}。"
                    "新增類別請同時更新 VALID_USES 與 metrics.py 的分類集合，"
                    "否則該用地會從比例分子中消失。"
                )
            pref = _require(item, "方位偏好", where)
            if pref not in _PREF_ANCHOR:
                raise StrategyError(
                    f"{where} 的方位偏好 {pref!r} 未定義；已支援：{sorted(_PREF_ANCHOR)}"
                )
            share = float(_require(item, "補足比例", where))
            total += share
            placements.append(
                Placement(
                    use=use,
                    方位偏好=pref,
                    補足比例=share,
                    依據=str(item.get("依據", "")),
                    規則非計算=bool(item.get("規則非計算", False)),
                    警語=str(item.get("⚠", "")),
                )
            )
        # 不自動正規化。和不為 1 通常是漏改了一條，靜默正規化會讓錯誤消失無蹤。
        if abs(total - 1.0) > 1e-9:
            raise StrategyError(
                f"{where} 的補足比例總和為 {total}，必須恰為 1.0。"
                "本產線不自動正規化：和不為 1 多半是漏改一條，"
                "自動修正會讓那個錯誤永遠不被發現。"
            )
        strategies.append(
            Strategy(
                id=sid,
                名稱=str(s.get("名稱", sid)),
                公設目標比例={str(k): float(v) for k, v in _require(s, "公設目標比例", where).items()},
                餘裕=float(s.get("餘裕", 0.0)),
                provenance=str(s["provenance"]),
                依據=str(s.get("依據", "")),
                placements=tuple(placements),
            )
        )

    if not strategies:
        raise StrategyError(f"{p} 未定義任何配置策略")

    return SitingRules(
        版本=str(raw.get("版本", "")),
        更新日期=str(raw.get("更新日期", "")),
        hygiene=hygiene,
        方位預設=az_map,
        方位預設_provenance=str(az["provenance"]),
        strategies=tuple(strategies),
        source=str(p),
    )


# ---------------------------------------------------------------- 方向解析


@dataclass(frozen=True)
class Direction:
    """一個配置方向。`computed` 為假時，區位是**規則推定**不是計算結果。"""

    vector: tuple[float, float]
    basis: str  # 寫進方案 params 的一句話
    computed: bool


def resolve_direction(
    pref: str, site_geom: BaseGeometry, context: Context | None, rules: SitingRules
) -> Direction:
    """把方位偏好化為單位向量。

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
        basis=f"{pref}：無錨點資料，依方位預設表退回「{fallback}」——★規則推定，非計算",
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
    "Placement",
    "Strategy",
    "Hygiene",
    "SitingRules",
    "StrategyError",
    "Direction",
    "load_siting_rules",
    "resolve_direction",
    "rank_blocks",
    "DEFAULT_STRATEGY_FILE",
]
