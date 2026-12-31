"""骨架產生器：由鄰區既有街道接入，列出 3～5 種路網供規劃者挑選。

規則來源 `config/rules/形的規則.yaml`。只決定「路在哪裡」，不放用地。
輸入為基地外框與**基地外**道路面；兩者皆 EPSG:3826（或任一公尺座標）。

街口（mouth）與 `reading.find_street_ends` 的差別：後者只找「沒碰到基地的斷頭路」，
隔著邊界道路、正對基地的街道（最常見的情況）它看不到。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path

import yaml
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, unary_union

_RULES = Path(__file__).resolve().parents[2] / "config" / "rules" / "形的規則.yaml"

_PROBE_STEP = 2.0  # 向外掃描間距
_PROBE_MAX = 70.0  # 需大於邊界道路寬（最寬約 40 m）＋街道可辨識長度
_STREET_W = (3.5, 32.0)  # 掃描線切過街道的長度，超過者視為沿掃描線走的道路
_MIN_RUN = 8  # 至少連續 8 圈（16 m）才算一條街
_MAX_SKEW = 30.0  # 街道與格網夾角上限
_NEW_DIR = 5.0  # 街道方位相差在此內視為同一方位
_ROAD_MAX = 0.24  # 道路占比上緣（臺南 10 案實際值），超過才扣分，不當目標
_PERIM_COST = 1.0  # 每多開一側沿界道路的代價
_MAIN_W = 15.0  # 路寬達此值視為大路
_MAIN_GAP = 80.0  # 大路上相鄰路口的間距下限（善化高中：採用案 81～86 m，否決案 65 m）
_NEAR_R = 250.0  # 量鄰區街廓的範圍
_SERVED = 3.0  # 邊界距既有道路在此內視為已臨路
_ALIGN = 5.0  # 對側街口差距在此內視為同一條路
_OFFSET_WARN = 30.0  # 5～30 m 為錯位路口
_MISS_COST = 4.0  # 既有街口一個都沒接的扣分；接到半數即不扣。合成基地試出的最小有效值，待真實案校準
_MIN_SIDE = 25.0  # 路線離平行邊界不足此距離者，切出的地無法使用


@dataclass(frozen=True)
class Mouth:
    side: str  # 局部座標：W/E/N/S
    c: float  # 垂直於該街方向的局部座標
    width: float
    skew: float
    at: tuple[float, float]  # 街口對應到基地邊界的位置
    dir: tuple[float, float] = (0.0, 0.0)  # 街道指向基地的單位向量


@dataclass
class Line:
    axis: str  # "u"：u=c 的縱線；"v"：v=c 的橫線
    c: float
    mouths: tuple[Mouth, ...] = ()
    origin: str = "街口"  # 街口／凹角／補線


@dataclass
class Skeleton:
    lines: list[Line]
    roads: BaseGeometry
    blocks: list[Polygon]
    leftovers: list[Polygon]  # 畸零尖角，依 F2 留給公共設施
    road_ratio: float
    connected: int
    warnings: list[str] = field(default_factory=list)
    score: float = 0.0
    perimeter: tuple[str, ...] = ()  # 沿界內側新開道路的側別
    skew: float = 0.0  # 兩組路線偏離正交的角度


def load_rules(path: Path = _RULES) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _polys(g: BaseGeometry, min_area: float = 1.0) -> list[Polygon]:
    parts = [g] if g.geom_type == "Polygon" else list(getattr(g, "geoms", ()))
    return [p for p in parts if p.geom_type == "Polygon" and p.area > min_area]


def _lines(g: BaseGeometry) -> list[LineString]:
    if g.geom_type == "MultiLineString":
        g = linemerge(g)
    parts = [g] if g.geom_type == "LineString" else list(getattr(g, "geoms", ()))
    return [p for p in parts if p.geom_type == "LineString" and p.length > 0]


def grid_angle(site: Polygon) -> float:
    """邊界主導方向（mod 90，邊長加權）。先取最大箱，再在箱附近加權平均。"""
    xy = list(site.simplify(1.0).exterior.coords)
    seg = [(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 90, math.dist(a, b)) for a, b in zip(xy, xy[1:])]
    near = lambda t, k: (t - k + 45) % 90 - 45  # noqa: E731
    best = max((t for t, _ in seg), key=lambda k: sum(w for t, w in seg if abs(near(t, k)) <= 3))
    use = [(near(t, best), w) for t, w in seg if abs(near(t, best)) <= 3]
    a = best + sum(d * w for d, w in use) / sum(w for _, w in use)
    return (a + 45) % 90 - 45


def find_mouths(site: Polygon, roads: BaseGeometry) -> list[Mouth]:
    """局部座標（格網已轉正）下，找正對基地的既有街道。"""
    chains: list[list[tuple[float, Point, float]]] = []
    d = _PROBE_STEP
    while d <= _PROBE_MAX:
        ring = site.buffer(d).exterior
        cut = ring.intersection(roads)
        for part in _lines(cut):
            if not _STREET_W[0] <= part.length <= _STREET_W[1]:
                continue
            mid = part.interpolate(0.5, normalized=True)
            for ch in chains:
                if ch[-1][0] == d - _PROBE_STEP and ch[-1][1].distance(mid) <= _PROBE_STEP * 2:
                    ch.append((d, mid, part.length))
                    break
            else:
                chains.append([(d, mid, part.length)])
        d += _PROBE_STEP

    x0, y0, x1, y1 = site.bounds
    out: list[Mouth] = []
    for ch in chains:
        if len(ch) < _MIN_RUN:
            continue
        a, b = ch[0][1], ch[-1][1]
        dx, dy = a.x - b.x, a.y - b.y  # 指向基地
        vertical = abs(dy) >= abs(dx)
        skew = math.degrees(math.atan2(abs(dx), abs(dy)) if vertical else math.atan2(abs(dy), abs(dx)))
        n = math.hypot(dx, dy)
        ray = LineString([a, (a.x + dx / n * (_PROBE_MAX + 30), a.y + dy / n * (_PROBE_MAX + 30))])
        hit = ray.intersection(site)
        if hit.is_empty:
            continue
        p = Point(min(_lines(hit), key=a.distance).coords[0]) if _lines(hit) else a
        width = sorted(w for *_, w in ch)[len(ch) // 2]
        side = ("N" if dy < 0 else "S") if vertical else ("E" if dx < 0 else "W")
        c = p.x if vertical else p.y
        lo, hi = (x0, x1) if vertical else (y0, y1)
        if lo + _MIN_SIDE <= c <= hi - _MIN_SIDE:
            out.append(Mouth(side, c, round(width, 1), round(skew, 1), (p.x, p.y), (dx / n, dy / n)))
    # 同側相距 5 m 內者為同一街口（邊界轉折處會重複命中），保留較寬者
    keep: list[Mouth] = []
    for m in sorted(out, key=lambda m: -m.width):
        if all(m.side != k.side or abs(m.c - k.c) > _ALIGN for k in keep):
            keep.append(m)
    return keep


def _reflex_vertices(site: Polygon) -> list[tuple[float, float]]:
    xy = list(site.simplify(2.0).exterior.coords)[:-1]
    ccw = 1 if site.exterior.is_ccw else -1
    out = []
    for i, p in enumerate(xy):
        a, b = xy[i - 1], xy[(i + 1) % len(xy)]
        v, w = (p[0] - a[0], p[1] - a[1]), (b[0] - p[0], b[1] - p[1])
        turn = math.degrees(math.atan2(v[0] * w[1] - v[1] * w[0], v[0] * w[0] + v[1] * w[1])) * ccw
        if turn < -45 and min(math.hypot(*v), math.hypot(*w)) > 20:
            out.append(p)
    return out


def _candidates(site: Polygon, mouths: list[Mouth], axis: str) -> list[Line]:
    ms = sorted((m for m in mouths if m.side in ("NS" if axis == "u" else "EW")), key=lambda m: m.c)
    out: list[Line] = []
    used: set[int] = set()
    for i, m in enumerate(ms):
        if i in used:
            continue
        opp = [j for j in range(len(ms)) if j not in used and ms[j].side != m.side and abs(ms[j].c - m.c) <= _ALIGN]
        grp = (m,) + ((ms[opp[0]],) if opp else ())
        used.update({i, *opp[:1]})
        out.append(Line(axis, sum(g.c for g in grp) / len(grp), grp))
    x0, y0, x1, y1 = site.bounds
    lo, hi = (x0, x1) if axis == "u" else (y0, y1)
    for p in _reflex_vertices(site):
        c = p[0] if axis == "u" else p[1]
        if lo + _MIN_SIDE < c < hi - _MIN_SIDE and all(abs(c - k.c) > _ALIGN for k in out):
            out.append(Line(axis, c, (), "凹角"))
    return sorted(out, key=lambda k: k.c)


def _axis_options(cands: list[Line], lo: float, hi: float, axis: str, rng: tuple[float, float], width: float, top: int):
    """選哪些候選線、哪裡要補線。回傳 (分數, 線)；分數愈低愈好。"""
    dmin, dmax = rng
    target = (dmin + dmax) / 2
    pool = sorted(cands, key=lambda k: (-len(k.mouths), k.c))[:9]
    res = []
    for r in range(len(pool) + 1):
        for sub in combinations(pool, r):
            ls = sorted(sub, key=lambda k: k.c)
            full: list[Line] = []
            edge = lo - width / 2
            for nxt in [*ls, None]:
                end = nxt.c if nxt else hi + width / 2
                net = end - edge - width
                # 1.1：超出上限一成以內不值得為它多開一條路
                n = max(0, math.ceil((net + width) / (dmax * 1.1 + width)) - 1)
                full += [Line(axis, edge + (end - edge) * (i + 1) / (n + 1), (), "補線") for i in range(n)]
                if nxt:
                    full.append(nxt)
                edge = end
            cs = [lo - width / 2, *(k.c for k in full), hi + width / 2]
            gaps = [b - a - width for a, b in zip(cs, cs[1:])]
            s = sum((max(0, dmin - g) / dmin) ** 2 * 12 + ((g - target) / target) ** 2 for g in gaps) / len(gaps) * 3
            s += sum(1.0 for k in full if k.origin == "補線")
            # 街道與路線夾角愈大，接起來愈不順，得分愈低
            s -= sum(sum(1 - m.skew / 45 for m in k.mouths) + (0.5 if k.origin == "凹角" else 0) for k in full)
            res.append((s, full))
    res.sort(key=lambda t: t[0])
    return res[:top]


def _open_sides(site: Polygon, roads_out: BaseGeometry, width: float) -> dict[str, BaseGeometry]:
    """沒有既有道路的側別，以及沿該側界內側開路的路面。"""
    xy = list(site.simplify(1.0).exterior.coords)
    ccw = 1 if site.exterior.is_ccw else -1
    x0, y0, x1, y1 = site.bounds
    open_: dict[str, list[LineString]] = {}
    for a, b in zip(xy, xy[1:]):
        seg = LineString([a, b])
        if seg.length < 1:
            continue
        nx, ny = (b[1] - a[1]) * ccw, (a[0] - b[0]) * ccw  # 外法向
        side = ("E" if nx > 0 else "W") if abs(nx) >= abs(ny) else ("N" if ny > 0 else "S")
        if roads_out.distance(seg.interpolate(0.5, normalized=True)) > _SERVED:
            open_.setdefault(side, []).append(seg)
    out = {}
    for side, segs in open_.items():
        span = (y1 - y0) if side in "EW" else (x1 - x0)
        run = max(_lines(unary_union(segs)), key=lambda g: g.length)  # 最長的連續段
        chord = math.dist(run.coords[0], run.coords[-1])
        # 路要直（F6）：彎折的邊界不沿著開路
        if run.length >= max(50, 0.4 * span) and chord >= 0.97 * run.length:
            out[side] = run.buffer(width, cap_style="flat").intersection(site)
    return out


def _build(
    site: Polygon, roads_out: BaseGeometry, us: list[Line], vs: list[Line], width: float, rng: tuple[float, float], perim: dict | None = None
) -> Skeleton:
    x0, y0, x1, y1 = site.bounds
    warn: list[str] = []
    strips = list((perim or {}).values())
    served = unary_union([roads_out, *strips])
    far = 1000
    for ln, cross in [(k, vs) for k in us] + [(k, us) for k in vs]:
        full = LineString([(ln.c, y0 - far), (ln.c, y1 + far)] if ln.axis == "u" else [(x0 - far, ln.c), (x1 + far, ln.c)])
        i = 1 if ln.axis == "u" else 0
        spans = sorted(sorted(p[i] for p in (seg.coords[0], seg.coords[-1])) for seg in _lines(full.intersection(site)))
        for n, (a, b) in enumerate(spans):
            # 延伸最多到同一條線的下一段為止；凹口只切掉部分路寬時，兩段的路面仍相連，光看相連擋不住
            reach = (spans[n - 1][1] if n else a - far, spans[n + 1][0] if n + 1 < len(spans) else b + far)
            ends = [a, b]
            for e in (0, 1):
                pt = Point((ln.c, ends[e]) if ln.axis == "u" else (ends[e], ln.c))
                if served.distance(pt) <= _SERVED:
                    ends[e] = reach[e]  # 伸到界外再裁，確保接到邊界
                    continue
                inner = [k.c for k in cross if a < k.c < b]
                stop = (min(inner) if e == 0 else max(inner)) if inner else None
                # 收在最後一個橫交路口；收掉後剩下的地深過一個街廓，就不能收
                if stop is not None and abs(ends[e] - stop) - width / 2 <= rng[1] * 1.3:
                    ends[e] = stop - width / 2 if e == 0 else stop + width / 2
                else:
                    warn.append(f"{ln.axis}={ln.c:.0f} 有一端接不到道路（斷頭，須預留延伸或迴車）")
                    ends[e] = reach[e]
            if ends[0] < ends[1]:
                h = width / 2
                strip = box(ln.c - h, ends[0], ln.c + h, ends[1]) if ln.axis == "u" else box(ends[0], ln.c - h, ends[1], ln.c + h)
                # 只留這一段自己的路面：凹形基地上，延伸會越過凹口蓋到另一段，把已收掉的斷頭補回來
                core = LineString([(ln.c, a), (ln.c, b)] if ln.axis == "u" else [(a, ln.c), (b, ln.c)])
                strips += [p for p in _polys(strip.intersection(site)) if p.intersection(core).length > 0.5]
    roads = unary_union(strips).intersection(site) if strips else Polygon()
    if any(p.distance(roads_out) > _SERVED for p in _polys(roads)):
        warn.append("有道路未與區外道路相連")
    rest = site.difference(roads.buffer(1e-6)) if strips else site
    blocks, left = [], []
    for p in _polys(rest, 30):
        r = p.minimum_rotated_rectangle
        # 短邊不到最小深度七成、或填滿率不到七成（三角、斜角）者給公設
        (left if _short(p) < rng[0] * 0.7 or p.area / r.area < 0.7 else blocks).append(p)
    return Skeleton([*us, *vs], roads, blocks, left, roads.area / site.area, sum(len(k.mouths) for k in us + vs), warn, perimeter=tuple(perim or ()))


def neighbour_block_area(site: Polygon, roads: BaseGeometry) -> float | None:
    """鄰區街廓面積中位數；只計四周都由道路圍起來的街廓，不足 3 塊者回 None（不比）。"""
    zone = site.buffer(_NEAR_R)
    rest = zone.difference(unary_union([roads.buffer(0.5), site]))
    edge = zone.exterior.buffer(1)
    areas = sorted(p.area for p in _polys(rest, 1000) if p.area < 40000 and not p.intersects(edge) and p.distance(site) > 0.4)
    return areas[len(areas) // 2] if len(areas) >= 3 else None


def _dense_junctions(sk_roads: BaseGeometry, site: Polygon, roads_out: BaseGeometry, mouths: list[Mouth] = ()) -> list[str]:
    """新路開在大路上、彼此太近者列警示。以路面切過基地邊界的位置為路口；
    兩個都接既有街道的不算，那是延續現況。"""
    ring = site.exterior
    # 邊界轉折點會把同一路口切成兩段，先把相距 1 m 內的接回來再取中點
    hit = unary_union([c.buffer(0.5) for c in _lines(ring.intersection(sk_roads.buffer(0.05)))])  # 不外擴會因共用邊差 1e-10 而整批漏掉
    cuts = [p.centroid for p in _polys(hit) if 3 <= p.area <= 40]
    on_main = []
    for p in cuts:
        near = p.buffer(_MAIN_W + 5).intersection(roads_out).difference(site)
        # 路口外側的路面放得下直徑 15 m 的圓，才是大路
        if not near.is_empty and not near.buffer(-(_MAIN_W / 2 - 0.3)).is_empty:
            on_main.append(p)
    pos = sorted((ring.project(p), p) for p in on_main) if on_main else []
    out = []
    for (_, a), (_, b) in zip(pos, pos[1:] + pos[:1]):
        # 轉角兩側的路口在不同條路上，不比；同側才近似直線
        s0 = ring.project(a), ring.project(b)
        along = abs(s0[0] - s0[1])
        along = min(along, ring.length - along)
        d = a.distance(b)
        old = all(any(p.distance(Point(m.at)) <= 8 for m in mouths) for p in (a, b))
        if a is not b and not old and d < _MAIN_GAP and d > 0.98 * along:
            out.append(f"大路上兩個路口只隔 {d:.0f} m")
    return out[:1] if len(pos) == 2 else out


def _short(p: Polygon) -> float:
    e = list(p.minimum_rotated_rectangle.exterior.coords)
    return min(math.dist(e[0], e[1]), math.dist(e[1], e[2]))


def _layout_penalty(sk: Skeleton, site_area: float, dmax: float, near: float | None = None) -> float:
    """街廓不均、剩餘地過多、街廓過深的扣分。"""
    areas = [b.area for b in sk.blocks]
    if not areas:
        return 10.0
    mean = sum(areas) / len(areas)
    cv = math.sqrt(sum((a - mean) ** 2 for a in areas) / len(areas)) / mean
    waste = sum(p.area for p in sk.leftovers) / site_area
    deep = sum(b.area * max(0.0, _short(b) / (dmax * 1.3) - 1) for b in sk.blocks) / site_area
    # 剩餘地一成五以內可當公園綠地；超過就是沒把地排完
    # 臺南 10 案道路占比 11～24%；超過上緣代表路開太多
    over = max(0.0, sk.road_ratio - _ROAD_MAX)
    # 與鄰區街廓大小的差距（差一倍約 0.7），以面積加權
    fit = sum(a * abs(math.log(a / near)) for a in areas) / sum(areas) if near else 0.0
    return 2 * cv + 2 * fit + 3 * waste + 15 * max(0.0, waste - 0.15) + 5 * deep + 30 * over


def _miss_penalty(connected: int, total: int) -> float:
    """接不到半數既有街口才扣，差愈多扣愈多；周邊沒有街口時不扣。

    不從第一個漏接就扣：街口少的基地會因此犧牲「街廓尺度與鄰區相近」。
    """
    return _MISS_COST * max(0.0, 1 - 2 * connected / total) if total else 0.0


def _offset_warnings(sk: Skeleton, mouths: list[Mouth]) -> list[str]:
    out = []
    for ln in sk.lines:
        for m in mouths:
            if m in ln.mouths or (m.side in "NS") != (ln.axis == "u"):
                continue
            gap = abs(m.c - ln.c)
            if _ALIGN < gap <= _OFFSET_WARN and not any(m in k.mouths for k in sk.lines):
                out.append(f"{ln.axis}={ln.c:.0f} 與{m.side}側街口錯開 {gap:.0f} m")
    return out


def _mouth_turn(m: Mouth) -> float:
    """街道方向相對格網軸轉了幾度（逆時針為正，-45～45）。"""
    a = math.degrees(math.atan2(m.dir[1], m.dir[0])) - (90 if m.side in "NS" else 0)
    return (a + 90) % 180 - 90


def _directions(mouths: list[Mouth]) -> list[tuple[float, float]]:
    """要試的 (縱線轉角, 橫線轉角)：各軸取周邊**多數**街道的方位，不讓單一斜街帶動整個格網。

    同數才並列；該軸沒有街道，或只有一條斜街而另一向也沒有同方位的街道時，沿用基地邊界方向（0）。
    """
    turns = [_mouth_turn(m) for m in mouths]
    # 斜的方位至少要兩條街支持（含另一向的街道：周邊紋理整個轉向時，兩向轉角相同）
    backed = lambda a: abs(a) <= _NEW_DIR or sum(abs(t - a) <= _NEW_DIR for t in turns) >= 2  # noqa: E731
    axes = []
    for sides in ("NS", "EW"):
        groups: list[list[float]] = []
        for t in sorted(_mouth_turn(m) for m in mouths if m.side in sides):
            if groups and t - groups[-1][0] <= _NEW_DIR:
                groups[-1].append(t)
            else:
                groups.append([t])
        top = max(map(len, groups), default=0)
        mean = [sum(g) / len(g) for g in groups if len(g) == top and backed(sum(g) / len(g))]
        axes.append(list(dict.fromkeys(0.0 if abs(a) <= _NEW_DIR else float(round(a)) for a in mean if abs(a) <= _MAX_SKEW)) or [0.0])
    return [(u, v) for u in axes[0] for v in axes[1]]


def _mouths_in_frame(mouths: list[Mouth], m6: list[float], bounds: tuple[float, float, float, float]) -> list[Mouth]:
    x0, y0, x1, y1 = bounds
    out = []
    for m in mouths:
        x, y = m6[0] * m.at[0] + m6[1] * m.at[1] + m6[4], m6[2] * m.at[0] + m6[3] * m.at[1] + m6[5]
        dx, dy = m6[0] * m.dir[0] + m6[1] * m.dir[1], m6[2] * m.dir[0] + m6[3] * m.dir[1]
        ns = m.side in "NS"
        skew = math.degrees(math.atan2(abs(dx), abs(dy)) if ns else math.atan2(abs(dy), abs(dx)))
        c, lo, hi = (x, x0, x1) if ns else (y, y0, y1)
        if skew <= _MAX_SKEW and lo + _MIN_SIDE <= c <= hi - _MIN_SIDE:
            out.append(Mouth(m.side, c, m.width, round(skew, 1), (x, y), (dx, dy)))
    return out


def generate_skeletons(
    site: Polygon, roads: BaseGeometry, housing: str = "集合住宅", *, width: float = 10.0, n: int = 4, rules: dict | None = None
) -> tuple[list[Skeleton], list[Mouth], float]:
    """回傳 (骨架清單, 街口, 格網角度)。幾何皆已轉回原座標；`Line.c` 為局部座標。"""
    dims = (rules or load_rules())["街廓"]["深度與長度_公尺"]
    if housing not in dims:
        raise ValueError(f"住宅型態須為 {list(dims)}，收到 {housing!r}")
    depth, length = tuple(dims[housing]["深度"]), tuple(dims[housing]["長度"])
    ang, o = grid_angle(site), site.centroid
    # 只留多邊形：差集會混入零寬度線段，GEOS 後續運算會直接拋錯
    near_roads = unary_union(_polys(roads.intersection(site.buffer(_PROBE_MAX + 50)).difference(site), 0.01))
    s0, rd0 = (affinity.rotate(g, -ang, origin=o) for g in (site, near_roads))
    mouths0 = find_mouths(s0, rd0)
    near_area = neighbour_block_area(site, roads)
    pool: list[Skeleton] = []
    for tu, tv in _directions(mouths0):
        # 局部座標：縱線方向轉 tu、橫線方向轉 tv（度），轉換後兩組路線都平行座標軸
        ex, ey = (math.cos(math.radians(tv)), math.sin(math.radians(tv))), (-math.sin(math.radians(tu)), math.cos(math.radians(tu)))
        det = ex[0] * ey[1] - ex[1] * ey[0]  # ＝兩組路線夾角的正弦
        fwd = [ey[1] / det, -ey[0] / det, -ex[1] / det, ex[0] / det]
        fwd += [o.x - fwd[0] * o.x - fwd[1] * o.y, o.y - fwd[2] * o.x - fwd[3] * o.y]
        back = [ex[0], ey[0], ex[1], ey[1]]
        back += [o.x - back[0] * o.x - back[1] * o.y, o.y - back[2] * o.x - back[3] * o.y]
        s, rd = (affinity.affine_transform(g, fwd) for g in (s0, rd0))
        x0, y0, x1, y1 = s.bounds
        mouths = _mouths_in_frame(mouths0, fwd, s.bounds)
        w = width / det  # 斜座標會壓縮寬度，先放大以保持實際路寬
        cu, cv = _candidates(s, mouths, "u"), _candidates(s, mouths, "v")
        sides = _open_sides(s, rd, w)
        subsets = [c for r in (0, 1, 2, len(sides)) for c in combinations(sides, r)]
        cache: dict = {}

        def options(c, lo, hi, axis, rng):
            key = (lo, hi, axis, rng)
            if key not in cache:
                cache[key] = _axis_options(c, lo, hi, axis, rng, w, 5)
            return cache[key]

        found: list[Skeleton] = []
        for sub in dict.fromkeys(subsets):
            per = {k: sides[k] for k in sub}
            for ru, rv in ((length, depth), (depth, length)):
                for su, us in options(cu, x0 + w * ("W" in per), x1 - w * ("E" in per), "u", ru):
                    for sv, vs in options(cv, y0 + w * ("S" in per), y1 - w * ("N" in per), "v", rv):
                        sk = _build(s, rd, us, vs, w, depth, per)
                        sk.warnings = list(dict.fromkeys(sk.warnings + _offset_warnings(sk, mouths) + _dense_junctions(sk.roads, s, rd, mouths)))
                        sk.skew = round(abs(tu - tv), 1)
                        # 沿界開路與偏離正交都有代價，沒有好處就不採用
                        sk.score = su + sv + _layout_penalty(sk, s.area, depth[1], near_area * s.area / site.area if near_area else None) + 0.8 * len(sk.warnings) + _PERIM_COST * len(per) + sk.skew / 30 + _miss_penalty(sk.connected, len(mouths0))
                        found.append(sk)
        found.sort(key=lambda k: k.score)
        for sk in found[:60]:
            sk.roads = affinity.affine_transform(sk.roads, back)
            sk.blocks = [affinity.affine_transform(b, back) for b in sk.blocks]
            sk.leftovers = [affinity.affine_transform(b, back) for b in sk.leftovers]
            pool.append(sk)
    pool.sort(key=lambda k: k.score)
    picked: list[Skeleton] = []
    for sk in pool:
        # 兩案路面差異須達三成，避免端出幾乎相同的方案
        if all(sk.roads.symmetric_difference(k.roads).area > 0.3 * max(sk.roads.area, k.roads.area) for k in picked):
            picked.append(sk)
        if len(picked) == n:
            break
    rot = lambda g: affinity.rotate(g, ang, origin=o)  # noqa: E731
    for sk in picked:
        sk.roads, sk.blocks, sk.leftovers = rot(sk.roads), [rot(b) for b in sk.blocks], [rot(b) for b in sk.leftovers]
    out = []
    for m in mouths0:
        p = rot(Point(m.at))
        out.append(replace(m, at=(p.x, p.y)))
    return picked, out, ang
