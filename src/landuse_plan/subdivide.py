# -*- coding: utf-8 -*-
"""路網幾何 — 由**軸線清單**構築道路網並切出街廓，以及臨路量測。

## ★ 2026-09-01（ticket 06R）：遞迴切分骨幹已移除

初版（ticket 06）的骨幹是「取基地最小外接矩形、沿較長邊自中點遞迴切一刀」。
使用者以真實基地（善化圳西段 8.4536 公頃）看過產出後否決，根因不是參數：

| 初版產出 | 值 | 問題 |
|---|---|---|
| 道路率 | 25.61% | 實務約 15~25% |
| 換算路長 | 2,706 m | 8.45 公頃內佈 2.7 公里道路 |
| 街廓數／平均面積 | 30 個／0.21 公頃 | 都市計畫住宅區街廓通常 0.5~1.5 公頃 |
| 寬 ≥20 m 之道路 | 佔道路面積 **0.1%** | 層級按遞迴深度給，第一刀最寬，而第一刀是橫貫基地的最長一刀——「主20次12服8」的層級**實際上沒有形成** |
| 出入口 | 無 | 生成時完全不知道基地只有西北 153.7 m 臨路 |

**遞迴切分是自上而下的幾何切分，不是由可及性驅動的。規劃者從出入口開始畫。**

因此 `plan_cuts` / `axis_options` / `mrr_long_axis_deg` / `Cut` / `Skeleton`
連同 `SWEEP_AXIS_NAMES` / `SWEEP_BLOCK_DEPTH_M` 兩個掃描維度一併退場——
它們是被否決的模型，不是可調參數。

## 現行模型：軸線 → 道路網 → 街廓

```
axes（每條含 line / width_m / tier）
  ↓ 各自 buffer(width/2) 後 union，與**可配置範圍**取交集
道路網（連通性逐零件檢查；層級面積依「主→次→服」逐層扣除已佔面積求得）
  ↓ 可配置範圍 − 道路網
街廓
```

層級由**角色**決定，不由遞迴深度決定：主要道路是自出入口進入的連續軸線（或環路），
次要道路自它分支，服務道路收尾。層級寬度分布因此可驗證——這正是初版做不到的。

`build_road_network` 不做任何淘汰判斷，只回報事實（連通塊數、各層級面積、
主要道路是否連續、是否接到出入口）；淘汰與診斷一律由 `generate` 決定，
因為只有它知道該把哪一種失效講成哪一句話（陷阱 11：診斷指錯方向會讓使用者
去改基地界線而不是調參數）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from shapely.affinity import rotate, translate
from shapely.geometry import LineString, MultiLineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .geom_hygiene import parts_of, sorted_parts_list

# 小於此面積的道路零件視為數值殘渣，不計入連通塊數。
# ★ 不用 epsilon buffer 判連通：〈幾何差集的隱形產物會翻轉法律判定〉的教訓是
#   拿趨近零的量做判定會出事。角點相觸的兩條路 union 後仍是兩個零件——
#   那本來就不是可用的連接。
_MIN_ROAD_PART_AREA_M2 = 1.0

# 軸線兩端外延量：確保子路與親路實際重疊（有面積），不是點接觸。
_AXIS_PAD_M = 30.0

TIER_ORDER: tuple[str, ...] = ("主要道路", "次要道路", "服務道路")


@dataclass(frozen=True)
class Axis:
    """一條道路軸線。`tier` 必須是 `TIER_ORDER` 之一。

    `role` 是給人看的一句話（「自出入口進入之主軸」「環路」「次要分支 3/5」），
    寫進方案 params 供追溯——層級是由角色決定的，角色說不出來就等於沒有層級。
    """

    line: LineString
    width_m: float
    tier: str
    role: str = ""

    def __post_init__(self) -> None:
        if self.tier not in TIER_ORDER:
            raise ValueError(f"未知的道路層級 {self.tier!r}；合法值：{TIER_ORDER}")


@dataclass(frozen=True)
class RoadNetwork:
    road: BaseGeometry
    blocks: tuple[Polygon, ...]
    parts: int  # 道路網連通塊數；>1 代表路網斷裂
    tier_area_m2: dict[str, float]  # 層級 → 面積（已逐層扣除重疊，總和 == road.area）
    tier_length_m: dict[str, float]  # 層級 → 軸線在可配置範圍內的長度
    primary_parts: int  # 主要道路自身的連通塊數；>1 代表主軸不連續
    primary_length_m: float

    @property
    def road_area_m2(self) -> float:
        return self.road.area


def build_road_network(
    core: BaseGeometry,
    axes: Sequence[Axis],
    *,
    min_part_area_m2: float = _MIN_ROAD_PART_AREA_M2,
) -> RoadNetwork:
    """把軸線清單化為道路網，並切出街廓。

    ★ 層級面積用「主→次→服逐層扣除已佔面積」求得，而不是各層 buffer 面積相加：
      相加會把交叉口重複計入，於是「寬 ≥15 m 者佔道路面積 X%」這個要驗證層級的
      數字會被灌水。逐層扣除之後三層面積之和**恆等於** `road.area`。
    """
    if not axes:
        return RoadNetwork(
            road=Polygon(), blocks=(), parts=0,
            tier_area_m2={t: 0.0 for t in TIER_ORDER},
            tier_length_m={t: 0.0 for t in TIER_ORDER},
            primary_parts=0, primary_length_m=0.0,
        )

    strips_by_tier: dict[str, list[BaseGeometry]] = {t: [] for t in TIER_ORDER}
    for a in axes:
        strips_by_tier[a.tier].append(a.line.buffer(a.width_m / 2.0, cap_style=2))

    road = unary_union([s for t in TIER_ORDER for s in strips_by_tier[t]]).intersection(core)

    tier_area: dict[str, float] = {}
    tier_len: dict[str, float] = {}
    claimed: BaseGeometry | None = None
    primary_geom: BaseGeometry = Polygon()
    for t in TIER_ORDER:
        if strips_by_tier[t]:
            g = unary_union(strips_by_tier[t]).intersection(core)
            if claimed is not None and not claimed.is_empty:
                g = g.difference(claimed)
            claimed = g if claimed is None or claimed.is_empty else unary_union([claimed, g])
            tier_area[t] = g.area
            if t == "主要道路":
                primary_geom = g
        else:
            tier_area[t] = 0.0
        tier_len[t] = sum(
            a.line.intersection(core).length for a in axes if a.tier == t
        )

    parts = [p for p in parts_of(road) if p.area > min_part_area_m2]
    blocks = tuple(sorted_parts_list(parts_of(core.difference(road))))
    p_parts = [p for p in parts_of(primary_geom) if p.area > min_part_area_m2]

    return RoadNetwork(
        road=road,
        blocks=blocks,
        parts=len(parts),
        tier_area_m2=tier_area,
        tier_length_m=tier_len,
        primary_parts=len(p_parts),
        primary_length_m=tier_len.get("主要道路", 0.0),
    )



# ---------------------------------------------------------------- 方位量測
#
# ★ 這一節的存在理由：使用者 2026-09-01 決定「道路希望為正東西南北向」。
#   那是一個**可驗證的幾何主張**，所以要有量法——而不是在 params 裡宣告一句
#   「本方案採正向」就算了（同 06R 的滯洪方位：宣告的意圖不是量測的結果）。


def bearings_of(geom: BaseGeometry) -> list[tuple[float, float]]:
    """把線幾何攤成 `(段長, 方位角)`；方位角取 `[0, 180)`（線沒有方向性）。

    ★ 逐段而非整條：一條折線的「方位」不是單一值。整條取端點連線的方位在
      L 形折線上會給出一個**兩段都不是**的角度。
    """
    out: list[tuple[float, float]] = []
    if geom is None or geom.is_empty:
        return out
    lines = []
    if geom.geom_type == "LineString":
        lines = [geom]
    elif geom.geom_type in ("MultiLineString", "GeometryCollection"):
        lines = [g for g in getattr(geom, "geoms", ()) if g.geom_type == "LineString"]
    elif geom.geom_type == "LinearRing":
        lines = [LineString(geom.coords)]
    elif geom.geom_type == "Polygon":
        lines = [LineString(geom.exterior.coords)] + [
            LineString(r.coords) for r in geom.interiors
        ]
    elif geom.geom_type == "MultiPolygon":
        for g in geom.geoms:
            out.extend(bearings_of(g))
        return out
    for ln in lines:
        cs = list(ln.coords)
        for (x0, y0), (x1, y1) in zip(cs, cs[1:]):
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L < 1e-9:
                continue
            out.append((L, math.degrees(math.atan2(dy, dx)) % 180.0))
    return out


def deviation_from_cardinal(bearing_deg: float) -> float:
    """方位角偏離最近的正向（0°／90°）多少度。值域 `[0, 45]`。

    ★ 刻意回「偏離量」而不是「是不是正向」：**斷言偏離量才有鑑別力**。
      斷言「方位落在 0~180 之間」是恆真的（`bearings_of` 的值域就是它），
      那是 CLAUDE.md 五之一節的第一種病態。
    """
    b = bearing_deg % 90.0
    return min(b, 90.0 - b)


def cardinal_share(geom: BaseGeometry, tol_deg: float) -> tuple[float, float]:
    """回 `(落在正向 ±tol 的長度, 總長度)`——**依長度加權**。

    不依段數加權：一條 300 公尺的斜路與一條 3 公尺的正向街角截線，
    段數各一，加權後才看得出實情。
    """
    segs = bearings_of(geom)
    total = sum(L for L, _b in segs)
    within = sum(L for L, b in segs if deviation_from_cardinal(b) <= tol_deg)
    return within, total


def weighted_cardinal_deviation(geom: BaseGeometry) -> float | None:
    """依長度加權的平均偏離正向角度。空幾何回 None（**不回 0**——0 的語意是
    「量過且完全正向」，那與「沒有東西可量」是兩件事）。"""
    segs = bearings_of(geom)
    total = sum(L for L, _b in segs)
    if total <= 0:
        return None
    return sum(L * deviation_from_cardinal(b) for L, b in segs) / total


def angle_between_deg(a_deg: float, b_deg: float) -> float:
    """兩個無向方位角的夾角，值域 `[0, 90]`。"""
    d = abs((a_deg - b_deg) % 180.0)
    return min(d, 180.0 - d)


def local_parallel_deviation(
    line: BaseGeometry, reference: BaseGeometry, *, samples: int = 40
) -> tuple[float, float] | None:
    """`line` 相對 `reference` 的**局部**平行偏差，回 `(平均, 最大)` 度。

    ★ 為什麼要局部量：綠帶繞著基地走（善化案義務側佔周長 63.2%），
      整條的「主要方位」對一個繞圈的幾何毫無意義。平行是**局部**性質：
      在每個抽樣點取兩者的局部切線比對。
      同型的錯誤在 ticket 04b 已踩過一次（方位用法向算術平均，跨 0/360 的扇形
      會算到扇形外，實測差 180°）。
    """
    if line is None or line.is_empty or reference is None or reference.is_empty:
        return None
    ref = reference
    if ref.geom_type in ("Polygon", "MultiPolygon"):
        ref = ref.boundary
    devs: list[float] = []
    n = max(4, samples)
    for i in range(n):
        t = (i + 0.5) / n
        p_here = line.interpolate(t, normalized=True)
        a = _local_bearing(line, line.project(p_here))
        s = ref.project(p_here)
        b = _local_bearing(ref, s)
        if a is None or b is None:
            continue
        devs.append(angle_between_deg(a, b))
    if not devs:
        return None
    return sum(devs) / len(devs), max(devs)


def _local_bearing(line: BaseGeometry, s: float, *, step_m: float = 2.0) -> float | None:
    """線在弧長位置 `s` 的局部方位角（`[0, 180)`）。"""
    try:
        total = line.length
    except Exception:  # noqa: BLE001 — MultiLineString 沒有單一參數化
        return None
    if total <= 1e-9:
        return None
    a = line.interpolate(max(0.0, s - step_m))
    b = line.interpolate(min(total, s + step_m))
    dx, dy = b.x - a.x, b.y - a.y
    if math.hypot(dx, dy) < 1e-9:
        return None
    return math.degrees(math.atan2(dy, dx)) % 180.0


def block_depth_and_width(poly: Polygon) -> tuple[float, float]:
    """街廓的 `(深度, 寬度)` ＝ **最小旋轉外接矩形的短邊與長邊**。

    ★ 量測定義要跟著數字走。另一個常見定義是「面積 ÷ 長邊」（等效均勻深度），
      在非矩形街廓上兩者差 10~15 公尺（善化案實測：外接矩形短邊 58.6 m 平均，
      面積÷長邊只有 41.7~52.3 m）。沒寫定義的數字會被當成同一件事比較——
      那與「拿道路接觸長度去填形狀條文」是同一類錯誤。
      本產線**兩個都報**，各自標明定義。
    """
    if poly is None or poly.is_empty:
        return 0.0, 0.0
    mrr = poly.minimum_rotated_rectangle
    if mrr.geom_type != "Polygon":
        return 0.0, 0.0
    cs = list(mrr.exterior.coords)[:-1]
    if len(cs) < 4:
        return 0.0, 0.0
    edges = sorted(
        math.hypot(cs[(i + 1) % len(cs)][0] - cs[i][0], cs[(i + 1) % len(cs)][1] - cs[i][1])
        for i in range(len(cs))
    )
    return edges[0], edges[-1]


def block_long_axis_bearing(poly: Polygon) -> float | None:
    """街廓最小旋轉外接矩形**長邊**的方位角（`[0, 180)`）。"""
    if poly is None or poly.is_empty:
        return None
    mrr = poly.minimum_rotated_rectangle
    if mrr.geom_type != "Polygon":
        return None
    cs = list(mrr.exterior.coords)[:-1]
    if len(cs) < 4:
        return None
    best = None
    for i in range(len(cs)):
        (x0, y0), (x1, y1) = cs[i], cs[(i + 1) % len(cs)]
        L = math.hypot(x1 - x0, y1 - y0)
        ang = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
        # 邊長相同時取角度較小者——**確定性**所需
        key = (-round(L, 6), round(ang, 6))
        if best is None or key < best[0]:
            best = (key, ang)
    return best[1] if best else None


# ---------------------------------------------------------------- 工作座標系


def work_frame(origin: Point, bearing_math_deg: float):
    """回傳 `(to_work, to_world)` 一對函式：把幾何搬到「origin 為原點、指定方向為 +X」。

    出入口的內向法向就是本產線的自然座標軸——主軸沿它進入，次要分支垂直於它。
    在旋轉後的座標系裡下刀，量長度、算間距、判深度全部退化成一維算術，
    比在世界座標裡解析幾何穩定得多。
    """
    ox, oy = origin.x, origin.y

    def to_work(g: BaseGeometry) -> BaseGeometry:
        return translate(rotate(g, -bearing_math_deg, origin=origin, use_radians=False), -ox, -oy)

    def to_world(g: BaseGeometry) -> BaseGeometry:
        return rotate(translate(g, ox, oy), bearing_math_deg, origin=origin, use_radians=False)

    return to_work, to_world


def inward_normal_math_deg(site_geom: BaseGeometry, at: Point, *, step_m: float = 1.0) -> float | None:
    """邊界上一點的**內**法向（數學角，度；+X 為 0、逆時針為正）。

    ★ 用「往哪邊走 0.5 公尺會落在基地內」判定，不用頂點順序（環的方向會因資料源
      而異，`box()` 是逆時針、部分 shp 是順時針），也不用 `acos` 夾角
      （凹頂點會回 360° 減內角，見 `geom_hygiene.interior_angles`）。
    """
    ring = None
    for poly in parts_of(site_geom):
        if poly.exterior.distance(at) < 1e-6:
            ring = poly.exterior
            break
    if ring is None:
        # 點不在任何外環上：不猜方向。
        return None
    s = ring.project(at)
    a = ring.interpolate(max(0.0, s - step_m))
    b = ring.interpolate(min(ring.length, s + step_m))
    tx, ty = b.x - a.x, b.y - a.y
    n = math.hypot(tx, ty)
    if n < 1e-9:
        return None
    tx, ty = tx / n, ty / n
    for nx, ny in ((-ty, tx), (ty, -tx)):
        probe = Point(at.x + nx * 0.5, at.y + ny * 0.5)
        if site_geom.contains(probe):
            return math.degrees(math.atan2(ny, nx))
    return None


def clip_line_component(line: LineString, poly: BaseGeometry, near: Point) -> LineString | None:
    """把軸線裁進多邊形，取**含（或最靠近）`near`** 的那一段連續截線。

    ★ 為什麼不能直接用 `line.intersection(poly)`：不規則基地上一條穿越的直線會被
      切成數段，`intersection` 回的是 MultiLineString。整條拿去 buffer 就會產出
      互不相接的平行路段（初版狹長基地的失效型態），而且**長度會是各段之和**——
      「主軸在基地內長 200 公尺」這種數字就會憑空多出基地外那幾段。
      同型錯誤在 `reading._local_road_width` 已踩過一次（射線穿過兩條路，
      `intersection.length` 把兩條相加，10 m 路量成 30 m）。
    """
    inter = line.intersection(poly)
    if inter.is_empty:
        return None
    cands: list[LineString] = []
    if isinstance(inter, LineString):
        cands = [inter]
    elif isinstance(inter, MultiLineString):
        cands = list(inter.geoms)
    else:  # GeometryCollection：可能夾著 Point（切線相觸），只取線
        cands = [g for g in getattr(inter, "geoms", ()) if isinstance(g, LineString)]
    cands = [c for c in cands if c.length > 1e-9]
    if not cands:
        return None
    return min(cands, key=lambda c: (round(c.distance(near), 6), -round(c.length, 6)))


def axis_pad() -> float:
    return _AXIS_PAD_M


# ── 臨路量測的兩個工程常數。★ 皆為量測容差，不是法定門檻（門檻是 8 公尺）。
#
# **偽陰性**（少了 _FRONTAGE_PROBE_M 會發生）：街廓與道路是互補的差集產物，
#   理論上共用邊座標完全相同；但道路面在配置前後是兩次獨立的 difference，
#   共用邊差到 1e-13，「線落在多邊形邊界上」的交集就回傳空集。
#   實測：一塊公園配置時通過臨路檢查，輸出後量到 0.00 公尺。
#
# **偽陽性**（少了 _TRACE_M 會發生）：對只有幾公分寬的帶狀幾何外脹 5 公分，
#   會讓一塊**離實體道路 30 公尺**的地塊量到 20 公尺臨路而過關——
#   臨路檢核會過，但那條路不存在。先侵蝕再量即可消除。
#
# ★★ 這個常數的作用域要說清楚，不要高估它 ★★
#   `_TRACE_M` 只擋得掉**寬度 < 2×_TRACE_M ＝ 0.2 公尺**的帶狀幾何
#   （實測斷點：寬 0.19 m 擋掉、0.21 m 擋不掉）。
#   - 對 1e-13 量級的差集浮點殘渣有約 12 個數量級的餘裕，綽綽有餘。
#   - 但**幾何上真實存在、寬度 ≥0.2 公尺的窄帶擋不住**——那種情形要靠上游的
#     畸零地處理（`geom_hygiene`）與逐零件寬度／面積檢查，不是靠這裡。
#   - 另註：真正讓本產線不再產出幻影臨路的，主要是「道路最後才推導」
#     （generate 的收尾段）；侵蝕是**縱深防禦**，不是唯一防線。
#
# 順序不可對調：先 buffer(-_TRACE_M) 消掉窄帶，再脹回來加探測距離。
# 道路寬度有法定下限 8 公尺，10 公分的侵蝕不會動到它。
_TRACE_M = 0.10
_FRONTAGE_PROBE_M = 0.05


def road_probe(
    road: BaseGeometry, *, trace_m: float = _TRACE_M, probe_m: float = _FRONTAGE_PROBE_M
) -> BaseGeometry:
    """把道路面整理成可安全量測臨路的探針：先消零寬度痕跡，再脹出探測距離。

    量很多塊街廓時請先算一次再用 `frontage_length(..., probe=)` 傳入，
    否則每次都要做兩次 buffer。
    """
    if road is None or road.is_empty:
        return road
    cleaned = road.buffer(-trace_m)
    if cleaned.is_empty:
        # 整條路都比 2×trace_m 窄——這已經不是道路了。不做痕跡消除，
        # 讓上層的寬度／連通性檢查去處理，這裡不擅自補救。
        return road.buffer(probe_m)
    return cleaned.buffer(trace_m + probe_m)


def frontage_length(
    block: BaseGeometry, road: BaseGeometry | None = None, *, probe: BaseGeometry | None = None
) -> float:
    """街廓與道路網共用邊界的長度（公尺）。

    量法見 `road_probe`。直接取邊界交集在數值上不可靠（偽陰性），
    直接對原始道路外脹則會被零寬度痕跡騙（偽陽性）。
    """
    if block is None or block.is_empty:
        return 0.0
    if probe is None:
        if road is None or road.is_empty:
            return 0.0
        probe = road_probe(road)
    if probe is None or probe.is_empty:
        return 0.0
    # 取塊後的用地可能是 MultiPolygon（凹形街廓被矩形切成兩塊），沒有 .exterior。
    # 逐零件加總，不要假設單一多邊形。
    total = 0.0
    for part in parts_of(block):
        inter = part.exterior.intersection(probe)
        if not inter.is_empty:
            total += float(getattr(inter, "length", 0.0))
    return total


__all__ = [
    "Axis",
    "RoadNetwork",
    "TIER_ORDER",
    "build_road_network",
    "work_frame",
    "inward_normal_math_deg",
    "clip_line_component",
    "axis_pad",
    "road_probe",
    "frontage_length",
    "bearings_of",
    "deviation_from_cardinal",
    "cardinal_share",
    "weighted_cardinal_deviation",
    "angle_between_deg",
    "local_parallel_deviation",
    "block_depth_and_width",
    "block_long_axis_bearing",
]
