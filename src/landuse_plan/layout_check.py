"""配置自動檢查：對一張已畫好的用地配置，量出十類容易漏看的事並判定。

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
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from .evaluate import _snap
from .skeleton import _polys, load_rules

PASS, WARN, UNKNOWN, NOTE = "通過", "警示", "不明", "提示"

_SLIVER = 0.1  # 先侵蝕掉差集留下的細絲，再量相鄰（見 CLAUDE.md 已知陷阱 10）
_TOUCH = 0.3  # 相鄰探測距離
_TOUCH_MIN = 1.0  # 不足 1 m 視為只碰到角，不算相鄰
_EDGE_MIN = 15.0  # 短於此的路緣是截角或路口，不拿來量方向
_STREET_R = 100.0  # 比對周邊街道方向的範圍
_STREET_MIN = 30.0  # 同方向的既有路緣合計達此長度才算有街道
_END_TURN = 150.0  # 路緣在路端回頭約 180 度；累積轉角達此值才算路端
_END_MAX = 40.0  # 路端（含截角、圓形迴車道的半圈）的路緣長度上限
_HIT_MIN = 1.0  # 壓到建物不足 1 ㎡ 視為數化誤差
_CLOSE = 0.001  # 用地加總與基地面積的容許相對差


@dataclass(frozen=True)
class CaseInputs:
    """圖上看不出來、要由計畫書或使用者提供的數字。沒給就是 None，不設預設值。"""

    population: float | None = None
    cars_per_person: float | None = None
    parks_before: float | None = None  # 變更前範圍內公園、綠地等用地面積
    shortages: tuple[str, ...] | None = None  # 通檢檢討表列為不足的公設
    reasons: Mapping[str, str] = field(default_factory=dict)  # 不劃某項公設的理由
    keep_buildings: bool | None = None  # 現有建物保留（True）或拆遷（False）；是使用者的決定，沒給不得假設


@dataclass(frozen=True)
class LayoutFacts:
    site_area: float
    areas: dict[str, float]
    pieces: dict[str, tuple[float, ...]]  # 各用地每一塊的面積，由大到小
    nuisance_m: dict[str, float]  # 各嫌惡設施直接鄰住宅的長度
    road_skew: float | None  # 內部道路偏離垂直的最大角度；只有單向道路時為 None
    squareness: tuple[float, ...]  # 住宅各塊方正度，順序同 pieces["住宅"]
    skew_matched: bool | None = None  # 最歪的那片道路，兩個方向在周邊都有平行的既有街道；沒給既有道路為 None
    # 以下沒給既有道路或建物圖資時為 None（無法判定），不是 0
    road_end_gaps: tuple[tuple[float, float, float], ...] | None = None  # 每個路端的 (x, y, 距既有道路公尺)
    frontage: dict[str, tuple[float, ...]] | None = None  # 各用地每一塊的臨路比，順序同 pieces
    far_home: float | None = None  # 離道路超過 reach 的住宅面積占比
    reach: float | None = None
    building_hits: dict[str, float] | None = None  # 各用地壓到的現有建物面積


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
    return _near_length(a, b.buffer(-_SLIVER))


def _near_length(a: BaseGeometry, solid: BaseGeometry) -> float:
    """a 的邊界貼著 solid（已侵蝕過的面）的長度。"""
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


def _skew(road: Polygon, site: BaseGeometry) -> tuple[float, float, float] | None:
    """（偏離垂直的角度, 主方向, 另一方向）。以最長的一組方向為準，另一組取邊長加權平均。"""
    edges = _edges(road, site)
    if not edges:
        return None
    gap = lambda t, k: (t - k + 90) % 180 - 90  # noqa: E731
    base = max((t for t, _ in edges), key=lambda k: sum(n for t, n in edges if abs(gap(t, k)) <= 5))
    cross = [(gap(t, base) % 180 - 90, n) for t, n in edges if abs(gap(t, base)) > 45]
    if not cross:
        return None
    off = sum(d * n for d, n in cross) / sum(n for _, n in cross)
    return abs(off), base, (base + 90 + off) % 180


def _streets_follow(dirs: tuple[float, ...], existing: BaseGeometry, site: BaseGeometry) -> bool:
    """每個方向在周邊都找得到平行的既有街道。"""
    zone = site.buffer(_STREET_R)
    # 以裁切範圍當作「基地」傳入，裁切線才不會被當成路緣
    edges = [e for p in _polys(existing.intersection(zone)) for e in _edges(p, zone)]
    return all(sum(n for t, n in edges if abs((t - d + 90) % 180 - 90) <= 5) >= _STREET_MIN for d in dirs)


def _road_ends(road: Polygon) -> list[LineString]:
    """路端的路緣。沿路面邊界走，短距離內回頭約 180 度、且往內還有夠長的路，就是一個路端。

    沿基地邊界的道路與 L 形轉角不會誤判：那裡轉 180 度要走完整條路，往內深度又只有路寬。
    """
    p = orient(road.simplify(0.3))  # 路面恆在行進方向左側，左轉為凸角
    out: list[LineString] = []
    for ring in (p.exterior, *p.interiors):
        xy = [q[:2] for q in ring.coords][:-1]
        n = len(xy)

        def step(i: int) -> tuple[float, float]:
            a, b = xy[i % n], xy[(i + 1) % n]
            d = math.dist(a, b)
            return (b[0] - a[0]) / d, (b[1] - a[1]) / d

        def turn(i: int) -> float:
            v, w = step(i - 1), step(i)
            return math.degrees(math.atan2(v[0] * w[1] - v[1] * w[0], v[0] * w[0] + v[1] * w[1]))

        for i in range(n):
            total, length, j = turn(i), 0.0, i
            while total < _END_TURN and turn(j) > 0 and j - i < n - 1:
                length += math.dist(xy[j % n], xy[(j + 1) % n])
                j += 1
                total += turn(j)
                if length > _END_MAX:
                    break
            if j == i or length > _END_MAX or total < _END_TURN or turn(j) <= 0:
                continue
            chain = LineString([xy[k % n] for k in range(i, j + 1)])
            back, fore = step(i - 1), step(j)  # 路端兩旁的路緣；往路內的方向為兩者合成
            ix, iy = fore[0] - back[0], fore[1] - back[1]
            size = math.hypot(ix, iy)
            if size < 0.1:
                continue
            m, chord = chain.interpolate(0.5, normalized=True), math.dist(chain.coords[0], chain.coords[-1])
            deep = LineString([(m.x + ix / size * t, m.y + iy / size * t) for t in (0.01, max(chord, 1.0))])
            if deep.difference(p.buffer(0.05)).length < 0.05:
                out.append(chain)
    # 圓形迴車道會在同一端找到好幾段，併成一處
    return [max((c for c in out if c.intersects(g)), key=lambda c: c.length) for g in _groups(out)]


def _groups(lines: list[LineString]) -> list[BaseGeometry]:
    g = unary_union([c.buffer(0.5) for c in lines]) if lines else Polygon()
    return _polys(g, 0.0)


def _end_gaps(road: BaseGeometry, existing: BaseGeometry) -> tuple[tuple[float, float, float], ...]:
    out = []
    for p in _pieces(road):
        for end in _road_ends(p):
            m = end.interpolate(0.5, normalized=True)
            out.append((m.x, m.y, math.inf if existing.is_empty else end.distance(existing)))
    return tuple(out)


def measure(
    site: BaseGeometry,
    uses: Mapping[str, BaseGeometry],
    nuisances: Mapping[str, BaseGeometry],
    *,
    existing_roads: BaseGeometry | None = None,
    buildings: BaseGeometry | None = None,
    reach: float = 25.0,
) -> LayoutFacts:
    """量測。用地須互不重疊且鋪滿基地，否則後面的數字都不可信，直接報錯。

    `existing_roads`、`buildings` 沒給是「不知道」；查過確定沒有時請給空的幾何。
    """
    total = sum(g.area for g in uses.values())
    union = unary_union(list(uses.values()))
    if abs(total - site.area) > _CLOSE * site.area or union.symmetric_difference(site).area > _CLOSE * site.area:
        raise ValueError(f"用地加總 {total:,.0f} ㎡ 與基地 {site.area:,.0f} ㎡ 不符，或有重疊、漏空")
    parts = {k: _pieces(g) for k, g in uses.items()}
    homes = uses.get("住宅", Polygon())
    skews = [s for p in parts.get("道路", ()) if (s := _skew(p, site)) is not None]
    worst = max(skews) if skews else None
    ends = frontage = far = hits = matched = None
    if existing_roads is not None:
        # 差集留下的零寬細絲會變成不存在的臨路，先侵蝕掉（CLAUDE.md 已知陷阱 10）
        inner = uses.get("道路", Polygon())
        outer = unary_union(_polys(unary_union([existing_roads]).difference(site), 0.01))
        solid = unary_union([g.buffer(-_SLIVER) for g in (inner, outer)])
        ends = _end_gaps(inner, outer.buffer(-_SLIVER).buffer(_SLIVER))
        frontage = {k: tuple(_near_length(p, solid) / p.length for p in v) for k, v in parts.items() if k != "道路"}
        matched = _streets_follow(worst[1:], outer, site) if worst else None
        far = homes.difference(solid.buffer(reach + _SLIVER)).area / homes.area if homes.area else None
    if buildings is not None:
        built = unary_union([buildings])
        hits = {k: a for k, g in uses.items() if (a := g.intersection(built).area) >= _HIT_MIN}
    return LayoutFacts(
        site_area=site.area,
        areas={k: g.area for k, g in uses.items()},
        pieces={k: tuple(p.area for p in v) for k, v in parts.items()},
        nuisance_m={k: _touch_length(g, homes) for k, g in nuisances.items()},
        road_skew=worst[0] if worst else None,
        skew_matched=matched,
        squareness=tuple(p.area / p.minimum_rotated_rectangle.area for p in parts.get("住宅", ())),
        road_end_gaps=ends,
        frontage=frontage,
        far_home=far,
        reach=reach,
        building_hits=hits,
    )


def _judge_public(f: LayoutFacts, c: CaseInputs, r: dict) -> list[Check]:
    out = []
    need = list(r["必備公設"]) + [x for x in c.shortages or () if x not in r["必備公設"]]
    for name in need:
        a = sum(f.areas.get(k, 0.0) for k in (name, *r["視同"].get(name, ())))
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
        text = f"偏離垂直 {f.road_skew:.1f} 度"
        if ok:
            out.append(Check("道路垂直", PASS, text))
        elif f.skew_matched:
            out.append(Check("道路垂直", NOTE, text + "，周邊有同方向的既有街道；請確認不是只遷就單一街口"))
        else:
            out.append(Check("道路垂直", WARN, text + ("，未提供既有道路，無法比對周邊" if f.skew_matched is None else "，周邊沒有同方向的既有街道")))
    for i, (a, q) in enumerate(zip(f.pieces.get("住宅", ()), f.squareness), 1):
        out.append(Check(f"住宅街廓第{i}塊", PASS if _snap(a, block_max) <= block_max else WARN, f"{a:,.0f} ㎡（上限參考 {block_max:,.0f}），方正度 {q:.2f}"))
    return out


def _judge_access(f: LayoutFacts, r: dict) -> list[Check]:
    if f.road_end_gaps is None or f.frontage is None:
        return [Check(k, UNKNOWN, "未提供既有道路，無法判定") for k in ("路端", "臨路比", "住宅離路距離")]
    out = []
    near = r["路端接路距離_公尺"]
    dead = [(x, y) for x, y, d in f.road_end_gaps if _snap(d, near) > near]
    if f.areas.get("道路", 0.0) <= 0:
        out.append(Check("路端", UNKNOWN, "沒有劃道路"))
    elif dead:
        out.append(Check("路端", WARN, f"{len(f.road_end_gaps)} 個路端中 {len(dead)} 個沒接到既有道路：" + "、".join(f"({x:.0f}, {y:.0f})" for x, y in dead)))
    else:
        out.append(Check("路端", PASS, f"{len(f.road_end_gaps)} 個路端都接到既有道路"))
    for name, low in r["臨路比下限"].items():
        for i, q in enumerate(f.frontage.get(name, ()), 1):
            out.append(Check(f"{name}臨路比第{i}處", PASS if _snap(q, low) >= low else WARN, f"{q:.0%}（參考下限 {low:.0%}）"))
    if f.far_home is None:
        out.append(Check("住宅離路距離", UNKNOWN, "沒有劃住宅"))
    else:
        top = r["住宅離路過遠占比上限"]
        out.append(Check("住宅離路距離", PASS if _snap(f.far_home, top) <= top else WARN, f"離道路超過 {f.reach:.0f} m 的住宅占 {f.far_home:.1%}（參考上限 {top:.0%}）"))
    return out


def _judge_buildings(f: LayoutFacts, c: CaseInputs, r: dict) -> Check:
    if f.building_hits is None:
        return Check("公設壓到建物", UNKNOWN, "未提供現有建物，無法判定")
    hit = {k: a for k, a in f.building_hits.items() if k not in r["非公設用地"]}
    if not hit:
        return Check("公設壓到建物", PASS, "公設沒有壓到現有建物")
    text = f"壓到 {sum(hit.values()):,.0f} ㎡（" + "、".join(f"{k} {a:,.0f}" for k, a in hit.items()) + "）"
    if c.keep_buildings is None:
        return Check("公設壓到建物", UNKNOWN, text + "，建物要保留或拆遷尚未決定")
    return Check("公設壓到建物", WARN if c.keep_buildings else PASS, text + ("，建物要保留" if c.keep_buildings else "，建物已決定拆遷"))


def _dims(rules: dict, housing: str) -> dict:
    dims = rules["街廓"]["深度與長度_公尺"]
    if housing not in dims:
        raise ValueError(f"未知住宅型態：{housing}（可用：{'、'.join(dims)}）")
    return dims[housing]


def judge(facts: LayoutFacts, case: CaseInputs, rules: dict, housing: str) -> list[Check]:
    """純函數：只看數字與規則。"""
    r = rules["自動檢查"]
    d = _dims(rules, housing)
    block_max = d["深度"][1] * d["長度"][1]
    return [
        *_judge_public(facts, case, r),
        _judge_parking(facts, case, r),
        *_judge_parks(facts, case, r),
        *_judge_shape(facts, r, block_max),
        *_judge_access(facts, r),
        _judge_buildings(facts, case, r),
    ]


def check_layout(
    site: BaseGeometry,
    uses: Mapping[str, BaseGeometry],
    nuisances: Mapping[str, BaseGeometry],
    case: CaseInputs,
    housing: str = "集合住宅",
    rules: dict | None = None,
    *,
    existing_roads: BaseGeometry | None = None,
    buildings: BaseGeometry | None = None,
) -> list[Check]:
    rules = rules or load_rules()
    reach = _dims(rules, housing)["深度"][1] / 2  # 兩側臨路的街廓，最遠點離路就是深度的一半
    return judge(measure(site, uses, nuisances, existing_roads=existing_roads, buildings=buildings, reach=reach), case, rules, housing)


def to_text(checks: list[Check]) -> str:
    """先列警示、不明、提示，再列通過。"""
    order = {WARN: 0, UNKNOWN: 1, NOTE: 2, PASS: 3}
    return "\n".join(f"[{c.status}] {c.item}：{c.detail}" for c in sorted(checks, key=lambda c: order[c.status]))
