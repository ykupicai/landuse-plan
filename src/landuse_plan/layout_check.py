"""配置自動檢查：對一張已畫好的用地配置，量出六類容易漏看的事並判定。

規則與門檻來源 `config/rules/形的規則.yaml` 的「自動檢查」。
`measure()` 只管從圖形算數字，`judge()` 只管判定（純函數，不碰幾何），兩者不混。
資料不足一律回「不明」，不得當成通過。結果是給規劃者看的提醒，不是法定審查結論。
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from shapely.geometry import LineString, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .evaluate import _snap
from .skeleton import _polys, load_rules

PASS, WARN, UNKNOWN = "通過", "警示", "不明"

_SLIVER = 0.1  # 先侵蝕掉差集留下的細絲，再量相鄰（見 CLAUDE.md 已知陷阱 10）
_TOUCH = 0.3  # 相鄰探測距離
_TOUCH_MIN = 1.0  # 不足 1 m 視為只碰到角，不算相鄰
_EDGE_MIN = 15.0  # 短於此的路緣是截角或路口，不拿來量方向
_CLOSE = 0.001  # 用地加總與基地面積的容許相對差


@dataclass(frozen=True)
class CaseInputs:
    """圖上看不出來、要由計畫書或使用者提供的數字。沒給就是 None，不設預設值。"""

    population: float | None = None
    cars_per_person: float | None = None
    parks_before: float | None = None  # 變更前範圍內公園、綠地等用地面積
    shortages: tuple[str, ...] | None = None  # 通檢檢討表列為不足的公設
    reasons: Mapping[str, str] = field(default_factory=dict)  # 不劃某項公設的理由


@dataclass(frozen=True)
class LayoutFacts:
    site_area: float
    areas: dict[str, float]
    pieces: dict[str, tuple[float, ...]]  # 各用地每一塊的面積，由大到小
    nuisance_m: dict[str, float]  # 各嫌惡設施直接鄰住宅的長度
    road_skew: float | None  # 內部道路偏離垂直的最大角度；只有單向道路時為 None
    squareness: tuple[float, ...]  # 住宅各塊方正度，順序同 pieces["住宅"]


@dataclass(frozen=True)
class Check:
    item: str
    status: str
    detail: str


def _pieces(g: BaseGeometry) -> list[Polygon]:
    """拆成各自獨立的塊，由大到小。先侵蝕：差集留下的零寬細絲會把隔著道路的兩塊連成一塊。"""
    cores = _polys(unary_union([g]).buffer(-_SLIVER))
    out = [q for c in cores for q in _polys(g.intersection(c.buffer(2 * _SLIVER, join_style="mitre")))]
    return sorted(out, key=lambda p: -p.area)


def _touch_length(a: BaseGeometry, b: BaseGeometry) -> float:
    solid = b.buffer(-_SLIVER)
    if solid.is_empty:
        return 0.0
    length = a.boundary.intersection(solid.buffer(_SLIVER + _TOUCH)).length
    return length if length >= _TOUCH_MIN else 0.0


def _edges(road: Polygon, site: BaseGeometry) -> list[tuple[float, float]]:
    """路緣的（方向 mod 180, 長度），不含落在基地邊界上的邊。"""
    rim = site.boundary.buffer(0.5)
    out = []
    p = road.simplify(0.3)
    for ring in (p.exterior, *p.interiors):
        xy = [q[:2] for q in ring.coords]
        for a, b in zip(xy, xy[1:]):
            n = math.dist(a, b)
            if n < _EDGE_MIN or LineString([a, b]).intersection(rim).length > 0.5 * n:
                continue
            out.append((math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180, n))
    return out


def _skew(road: Polygon, site: BaseGeometry) -> float | None:
    """以最長的一組方向為準，另一組偏離 90 度多少（邊長加權平均）。"""
    edges = _edges(road, site)
    if not edges:
        return None
    gap = lambda t, k: (t - k + 90) % 180 - 90  # noqa: E731
    base = max((t for t, _ in edges), key=lambda k: sum(n for t, n in edges if abs(gap(t, k)) <= 5))
    cross = [(gap(t, base) % 180 - 90, n) for t, n in edges if abs(gap(t, base)) > 45]
    if not cross:
        return None
    return abs(sum(d * n for d, n in cross) / sum(n for _, n in cross))


def measure(site: BaseGeometry, uses: Mapping[str, BaseGeometry], nuisances: Mapping[str, BaseGeometry]) -> LayoutFacts:
    """量測。用地須互不重疊且鋪滿基地，否則後面的數字都不可信，直接報錯。"""
    total = sum(g.area for g in uses.values())
    union = unary_union(list(uses.values()))
    if abs(total - site.area) > _CLOSE * site.area or union.symmetric_difference(site).area > _CLOSE * site.area:
        raise ValueError(f"用地加總 {total:,.0f} ㎡ 與基地 {site.area:,.0f} ㎡ 不符，或有重疊、漏空")
    parts = {k: _pieces(g) for k, g in uses.items()}
    homes = uses.get("住宅", Polygon())
    skews = [s for p in parts.get("道路", ()) if (s := _skew(p, site)) is not None]
    return LayoutFacts(
        site_area=site.area,
        areas={k: g.area for k, g in uses.items()},
        pieces={k: tuple(p.area for p in v) for k, v in parts.items()},
        nuisance_m={k: _touch_length(g, homes) for k, g in nuisances.items()},
        road_skew=max(skews) if skews else None,
        squareness=tuple(p.area / p.minimum_rotated_rectangle.area for p in parts.get("住宅", ())),
    )


def _judge_public(f: LayoutFacts, c: CaseInputs, r: dict) -> list[Check]:
    out = []
    need = list(r["必備公設"]) + [x for x in c.shortages or () if x not in r["必備公設"]]
    for name in need:
        a = f.areas.get(name, 0.0)
        if a > 0:
            out.append(Check(f"公設_{name}", PASS, f"劃 {a:,.0f} ㎡（{a / f.site_area:.1%}）"))
        elif c.reasons.get(name):
            out.append(Check(f"公設_{name}", PASS, f"未劃，理由：{c.reasons[name]}"))
        else:
            out.append(Check(f"公設_{name}", WARN, "未劃，也沒有寫理由"))
    if c.shortages is None:
        out.append(Check("公設_計畫區缺額", UNKNOWN, "未提供通檢公設檢討表的不足項目"))
    return out


def _judge_parking(f: LayoutFacts, c: CaseInputs, r: dict) -> Check:
    if c.population is None or c.cars_per_person is None:
        return Check("停車需求", UNKNOWN, "缺容納人口或每人車輛數，無法推估")
    need = c.population * c.cars_per_person * r["停車_外停比例"] * r["停車_每輛面積"]
    have = f.areas.get("停車場", 0.0)
    return Check("停車需求", PASS if _snap(have, need) >= need else WARN, f"需 {need:,.0f} ㎡，劃 {have:,.0f} ㎡，{'餘' if have >= need else '缺'} {abs(have - need):,.0f} ㎡")


def _judge_parks(f: LayoutFacts, c: CaseInputs, r: dict) -> list[Check]:
    out = []
    for name, low in r["每處最小面積"].items():
        for i, a in enumerate(f.pieces.get(name, ()), 1):
            out.append(Check(f"{name}第{i}處", PASS if _snap(a, low) >= low else WARN, f"{a:,.0f} ㎡（原則每處 ≥ {low:,.0f} ㎡）"))
    green = sum(f.areas.get(k, 0.0) for k in r["公園類用地"])
    if f.site_area >= r["公園類占比_適用面積"]:
        low = r["公園類占比下限"]
        out.append(Check("公園類占比", PASS if _snap(green, low * f.site_area) >= low * f.site_area else WARN, f"{green / f.site_area:.1%}（下限 {low:.0%}）"))
    if c.parks_before is None:
        out.append(Check("公園類總量", UNKNOWN, "未提供變更前面積"))
    else:
        ok = green >= c.parks_before * (1 - _CLOSE)
        out.append(Check("公園類總量", PASS if ok else WARN, f"變更前 {c.parks_before:,.0f} ㎡，變更後 {green:,.0f} ㎡"))
    return out


def _judge_shape(f: LayoutFacts, r: dict, block_max: float) -> list[Check]:
    out = [
        Check(f"鄰嫌惡設施_{k}", PASS if m == 0 else WARN, f"住宅直接相鄰 {m:,.0f} m") for k, m in f.nuisance_m.items()
    ]
    if f.road_skew is None:
        out.append(Check("道路垂直", UNKNOWN, "沒有兩向內部道路可比較"))
    else:
        ok = f.road_skew <= r["道路偏離垂直上限_度"]
        out.append(Check("道路垂直", PASS if ok else WARN, f"偏離垂直 {f.road_skew:.1f} 度"))
    for i, (a, q) in enumerate(zip(f.pieces.get("住宅", ()), f.squareness), 1):
        out.append(Check(f"住宅街廓第{i}塊", PASS if _snap(a, block_max) <= block_max else WARN, f"{a:,.0f} ㎡（上限參考 {block_max:,.0f}），方正度 {q:.2f}"))
    return out


def judge(facts: LayoutFacts, case: CaseInputs, rules: dict, housing: str) -> list[Check]:
    """純函數：只看數字與規則。"""
    r = rules["自動檢查"]
    dims = rules["街廓"]["深度與長度_公尺"]
    if housing not in dims:
        raise ValueError(f"未知住宅型態：{housing}（可用：{'、'.join(dims)}）")
    block_max = dims[housing]["深度"][1] * dims[housing]["長度"][1]
    return [
        *_judge_public(facts, case, r),
        _judge_parking(facts, case, r),
        *_judge_parks(facts, case, r),
        *_judge_shape(facts, r, block_max),
    ]


def check_layout(
    site: BaseGeometry,
    uses: Mapping[str, BaseGeometry],
    nuisances: Mapping[str, BaseGeometry],
    case: CaseInputs,
    housing: str = "集合住宅",
    rules: dict | None = None,
) -> list[Check]:
    return judge(measure(site, uses, nuisances), case, rules or load_rules(), housing)


def to_text(checks: list[Check]) -> str:
    """先列警示與不明，再列通過。"""
    order = {WARN: 0, UNKNOWN: 1, PASS: 2}
    return "\n".join(f"[{c.status}] {c.item}：{c.detail}" for c in sorted(checks, key=lambda c: order[c.status]))
