# -*- coding: utf-8 -*-
"""generate 接縫 — **判讀驅動**的候選配置生成（ticket 06R）。

```
SiteReading（04b 的決定性事實：唯一臨路段在哪、多寬、哪一側是農業介面、排水往哪）
  ↓ ① 隔離綠帶先扣（法定 10 m 帶，編為綠地）
  ↓ ② 出入口開在臨路段上（位置為掃描維度）
  ↓ ③ 主要道路自出入口進入，不貫穿至農業介面側（單一脊線／環路）
  ↓ ④ 滯洪設施配臨計畫道路側（＝排水出口側）
  ↓ ⑤ 街廓依路網切分，目標面積 0.5~1.5 公頃
  ↓ ⑥ 一塊集中的鄰里公園（鄰既有社區／中央）
  ↓ ⑦ 剩餘為住宅區；**道路最後推導**（道路＝基地 − 全部已定用地）
Layout × N
```

作業順序與參數的權威在 `config/rules/公設配置策略.yaml`，每一步的 `依據` 原樣寫進
`Layout.params["作業順序"]`。

## 為什麼重寫而不是調參數

使用者以真實基地（善化圳西段 8.4536 公頃）看過初版產出後判定「這些配置都不像
規劃者會畫的」，根因診斷為「你沒有先去理解周邊的環境及都市計畫」。實測支持：
道路率 25.61%（換算路長 2,706 m）、30 個街廓平均 0.21 公頃、寬 ≥20 m 的道路只佔
道路面積 0.1%（層級實際上沒有形成）、**出入口為無**——生成時完全不知道基地只有
西北 153.7 m 臨路。

**遞迴切分是自上而下的幾何切分，不是由可及性驅動的。規劃者從出入口開始畫。**

初版的 `SWEEP_AXIS_NAMES`（切分方向）與 `SWEEP_BLOCK_DEPTH_M`（街廓目標深度）
是那個被否決的模型的參數，**不是可調參數**，已一併退場。

## 四個掃描維度（刻意收斂；約束比初版緊得多，方案數預期 5~10 個）

| 維度 | 檔位 | 來源 |
|---|---|---|
| 出入口位置 | 主要臨路段長度的 0.3／0.5／0.7 | YAML `出入口位置檔位` |
| 主要道路型式 | 單一脊線／環路 | 本模組 `ROAD_FORMS` |
| 街廓目標面積 | 0.7／1.1 公頃 | YAML `街廓目標面積_m2` |
| 鄰里公園位置 | 鄰既有社區／中央 | 本模組 `PARK_POSITIONS` |

## 無有效臨路段 → **硬錯**（與判讀層刻意不同）

判讀層（04b）於 2026-09-01 改為「大聲降級留痕、十四點不給量值」，因為本機 2019
粗版分區 shp 會判錯細長道路，以圖資缺漏觸發硬錯屬**假性硬錯**。

生成器不同：**它不能在不知道出入口在哪的情況下配置路網**——初版就是這樣產出
無出入口的配置。理由寫在 `基地判讀規則.yaml` 的「出入口」`⚠生成器` 欄。
合成基地測試請以 `params["assumed_access"]` 明白宣告假設出入口方位（會留痕），
不是靠生成器自己給預設。

## 確定性

全程**沒有任何隨機來源**——不用 random、不用時間、不用 set 迭代順序、不用未排序的
GEOS 零件順序。所有依序取用的幾何都先過 `geom_hygiene.sorted_parts_list`，
所有排序都以四捨五入後的座標為 tiebreak，二分取塊固定迭代次數（提前跳出會讓
結果取決於浮點路徑）。

## 不得靜默降級

生不出合格配置時**拋 `GenerationError` 並附淘汰統計**，不回一個湊數的結果。
淘汰統計是衍古〈幾何差集的隱形產物會翻轉法律判定〉的第二則通則：
「檢核條件否決全部候選時，先懷疑檢核本身——正確的幾何被錯誤的量法否決，
症狀與『無解』一模一樣。」
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Sequence

from shapely import make_valid
from shapely.affinity import rotate
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, substring, unary_union

from .geom_hygiene import clean_blocks, has_min_width, parts_of, sorted_parts_list
from .metrics import PARK_GREEN_USES, PUBLIC_FACILITY_USES, UTILITY_FACILITY_USES
from .seams import Context, Frontage, Layout, Parcel, Site, SiteReading
from .siting import (
    Direction,
    PlacementRules,
    direction_towards,
    load_placement_rules,
    rank_blocks,
    resolve_direction,
)
from .subdivide import (
    TIER_ORDER,
    Axis,
    axis_pad,
    build_road_network,
    clip_line_component,
    frontage_length,
    inward_normal_math_deg,
    road_probe,
    work_frame,
)

GENERATOR_VERSION = "ticket06R-v1"

# 三十四點：代用地 ≥5% 是 40% 之內的**強制下限**，不是選配。把 40% 全配在範圍內、
# 代用地掛零，反而會讓代用地那一項判不通過，而且多吃了 5% 的可建築土地。
DEFAULT_SUBSTITUTE_LAND_RATIO = 0.05

# ---------------------------------------------------------------- 掃描維度

# 主要道路型式。★ 兩者都是「自出入口進入、不貫穿至農業介面側」的實現方式：
#   單一脊線＝袋狀（本規範不要求二條獨立聯外道路，見判讀規則「聯外道路條數」），
#   環路＝主要道路自出入口進入後成環，外圈街廓臨環路、內圈容納集中公設。
ROAD_FORMS: tuple[str, ...] = ("單一脊線", "環路")

# 鄰里公園位置。
PARK_POSITIONS: tuple[str, ...] = ("鄰既有社區", "中央")

# 街廓最小臨路長度。低於此值視為「街廓未臨路」（spec 驗收三的退化型態）。
# ⚠ 工程門檻，非法定門檻。
MIN_FRONTAGE_M = 8.0

# 出入口與主要道路接觸臨路段的最小長度。取十四點的 8 公尺作為工程下限：
# 接觸不足 8 公尺的「出入口」連法定聯外道路寬度都塞不進去。
MIN_ENTRANCE_M = 8.0

# 主軸在可配置範圍內的最小長度。短於此值時該出入口位置拉不出主要道路
# （不規則基地上實測會整個落空），淘汰並在統計中指名是「出入口位置」的問題，
# 不是基地形狀的問題——診斷指錯方向會讓使用者去改基地界線。
MIN_SPINE_LEN_M = 60.0

# 一項公設在「所有街廓都比缺口大」時，最多試切幾塊才放棄改為整塊指派。
_MAX_CUT_ATTEMPTS = 6

# 二分取塊的迭代次數。固定次數（不依容差提前跳出）是**確定性**所需。
# 34 次可把 400 公尺的搜尋區間收斂到 2.3e-8 公尺，遠超任何工程意義。
_BISECT_ROUNDS = 34

_AREA_EPS = 1e-6

# 環路的環線化簡容差。化簡只為減少頂點數，容差遠小於任何法律意義的長度。
_LOOP_SIMPLIFY_M = 2.0

# 街廓深度 → 目標面積的形狀係數：深度 ≈ sqrt(面積 × 係數)。
# 1.4 使街廓略呈長方（臨街面 : 深度 ≈ 1 : 1.18），符合住宅街廓慣例。
# ⚠ 設計判斷；改它只會改變街廓長寬比，不改變任何合規判定。
_BLOCK_SHAPE_FACTOR = 1.4

# 綠帶內向寬度的逐段抽樣間距（公尺）。
_GREENBELT_SAMPLE_M = 12.0


class GenerationError(RuntimeError):
    """生不出任何合格候選。訊息內含淘汰統計，指出是哪個條件擋掉的。"""


class AccessRequiredError(GenerationError):
    """**無有效臨路段**——生成器硬錯，不配置無出入口的路網。

    與判讀層刻意不同：見模組 docstring 與 `基地判讀規則.yaml`「出入口」`⚠生成器`。
    """


@dataclass(frozen=True)
class GenerationReport:
    """生成過程的可稽核紀錄。`rejections` 即淘汰統計。"""

    combinations: int
    emitted: int
    rejections: dict[str, int] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def summary(self) -> str:
        lines = [f"參數組合 {self.combinations} 組，產出候選 {self.emitted} 個。"]
        if self.rejections:
            lines.append("淘汰統計（各條件否決次數）：")
            for k in sorted(self.rejections, key=lambda x: (-self.rejections[x], x)):
                lines.append(f"  - {k}：{self.rejections[k]}")
        for n in self.notes:
            lines.append(f"註：{n}")
        return "\n".join(lines)


# ---------------------------------------------------------------- 面積取塊


def _rot(geom: BaseGeometry, deg: float, origin) -> BaseGeometry:
    return rotate(geom, deg, origin=origin, use_radians=False)


def _polygonal(geom: BaseGeometry) -> BaseGeometry:
    """只保留面幾何，丟掉 1-D 殘渣。

    ★ GEOS 的交集／差集會回 `GeometryCollection`＝多邊形 ＋ 零長度或零寬度的
      `LineString`。那些 1-D 零件**面積是 0**，所以任何以面積為基礎的檢查
      （包括面積閉合不變式）都看不見它們，卻會原封不動被交付成一宗「用地」。
      實測踩過：斜置基地的「滯洪池」交付為 GeometryCollection，裡面夾著一條
      LineString。丟掉它們不影響面積，卻讓交付物是乾淨的面圖層。
    """
    if geom is None or geom.is_empty:
        return geom
    parts = parts_of(geom)
    if not parts:
        return geom.__class__()  # 空幾何
    return parts[0] if len(parts) == 1 else unary_union(parts)


def _bisect_take(work, take_box_at, target_area: float, lo: float, hi: float):
    """二分找出讓取出面積最接近 `target_area` 的**切割矩形**；面積對參數須遞減。

    固定迭代次數、不提前跳出——**確定性**所需。

    ★ 回傳的是矩形本身，不是交集結果。呼叫端一律用
      `piece = work ∩ 矩形`、`rest = work − 矩形`：對同一個簡單矩形做交集與差集，
      兩者面積和恆等於 work，且數值穩定。
      若改成 `rest = work − piece`（拿交集結果當差集的對象），GEOS 會在
      銳角修剪後的街廓上丟 `TopologyException: side location conflict`——實測踩過。
    """
    for _ in range(_BISECT_ROUNDS):
        mid = (lo + hi) / 2.0
        if work.intersection(take_box_at(mid)).area > target_area:
            lo = mid
        else:
            hi = mid
    return take_box_at((lo + hi) / 2.0)


def cut_piece(
    block: Polygon,
    direction: tuple[float, float],
    target_area: float,
    *,
    min_width_m: float,
    min_area_m2: float = 0.0,
    accept=None,
) -> tuple[BaseGeometry, BaseGeometry, str] | None:
    """自 `block` 沿 `direction` 的遠端取出面積約 `target_area` 的一塊。

    回傳 `(取出塊, 剩餘塊, 取法)`；兩者面積和恆等於 block（取塊不損失面積，
    因此不會破壞 `metrics.AREA_CLOSURE_TOLERANCE` 的不變式）。切不出合格者回 `None`。

    **取出塊與剩餘塊都要合格**，合格＝寬度足夠 ＋ 面積足夠 ＋ 通過 `accept`
    （呼叫端用它加臨路檢查）。只檢查取出塊會產生「公園切得漂亮、剩下的住宅區
    變成畸零地」，那只是把問題挪了個位置。

    三種取法，依序嘗試（皆偏向 `direction` 的遠端，符合策略的方位偏好）：

    1. **整寬條帶**（`條帶`）：垂直於偏好方向切一刀。
    2. **角隅取塊**（`角隅+`／`角隅-`）：等比例縮放的角落矩形，錨在偏好方向的
       兩個角。條帶不合格時改用；實務上鄰里公園佔街廓一角亦為常見作法。
       備兩個角是因為其中一角可能整個貼著基地邊界而完全不臨路。

    全部不合格就回 None，由呼叫端整塊指派——**寧可公設超額，也不產生
    細長公設或不臨路公設**。
    """
    if target_area <= _AREA_EPS or target_area >= block.area - _AREA_EPS:
        return None

    vx, vy = direction
    if abs(vx) < 1e-12 and abs(vy) < 1e-12:
        vx, vy = 0.0, 1.0  # 「基地重心」無方向；取 +Y 為切向，確定即可
    ang = math.degrees(math.atan2(vy, vx))
    origin = block.centroid
    work = make_valid(_rot(block, -ang, origin=origin))  # 偏好方向 → +X
    if work.is_empty:
        return None
    minx, miny, maxx, maxy = work.bounds
    W, H = maxx - minx, maxy - miny
    if W <= 0 or H <= 0:
        return None

    def qualified(g: BaseGeometry, *, single_part: bool) -> bool:
        """**逐零件**判定。

        ★ 這裡曾經是一個阻擋級缺陷：對整個 `g` 呼叫 `has_min_width`，多零件時
          只要**其中一個**夠寬就回 True；臨路則是**跨零件加總**。結果是一塊
          `GeometryCollection` 的「綠地」通過所有防線，裡面卻藏著一條零面積的
          `LineString`、和一塊 93 ㎡／寬度不足／臨路僅 5.84 m 的獨立碎塊——
          而那 93 ㎡ 百分之百計入三十六點分子。
        """
        if g is None or g.is_empty:
            return False
        parts = parts_of(g)  # 只取面幾何，1-D 零件在此自動消失
        if not parts:
            return False
        # 面積必須全部落在面幾何裡：有 1-D 零件代表切出了退化幾何，整個作廢
        if abs(sum(pp.area for pp in parts) - g.area) > _AREA_EPS:
            return False
        if single_part and (len(parts) != 1 or g.geom_type != "Polygon"):
            return False
        for pp in parts:
            if pp.area < min_area_m2 or not has_min_width(pp, min_width_m):
                return False
            if accept is not None and not accept(_rot(pp, ang, origin=origin)):
                return False
        return True

    modes = (
        ("條帶", lambda x: box(x, miny - 1.0, maxx + 1.0, maxy + 1.0), minx, maxx),
        (
            "角隅+",
            lambda t: box(maxx - (1.0 - t) * W, maxy - (1.0 - t) * H, maxx + 1.0, maxy + 1.0),
            0.0,
            1.0,
        ),
        (
            "角隅-",
            lambda t: box(maxx - (1.0 - t) * W, miny - 1.0, maxx + 1.0, miny + (1.0 - t) * H),
            0.0,
            1.0,
        ),
    )
    for name, box_at, lo, hi in modes:
        cutter = _bisect_take(work, box_at, target_area, lo, hi)
        # ★ 先正規化成純面幾何再判定：1-D 殘渣面積為 0，任何面積檢查都抓不到。
        piece = _polygonal(work.intersection(cutter))
        rest = _polygonal(work.difference(cutter))
        if qualified(piece, single_part=True) and qualified(rest, single_part=False):
            return _rot(piece, ang, origin=origin), _rot(rest, ang, origin=origin), name

    return None


# ---------------------------------------------------------------- 出入口解析


@dataclass(frozen=True)
class Access:
    """生成器實際採用的出入口面。"""

    line: LineString  # 該臨路段的邊界線
    frontage: Frontage | None
    road_width_m: float | None
    compass: str
    basis: str
    assumed: bool  # True ＝ 呼叫端宣告的假設，不是判讀量得


def _site_rings(site_geom: BaseGeometry) -> list[LineString]:
    return [p.exterior for p in sorted_parts_list(parts_of(site_geom))]


def ring_arc_of(site_geom: BaseGeometry, chord: BaseGeometry) -> BaseGeometry | None:
    """把判讀的**弦線**介面換成基地邊界上對應的**真實弧線**。

    ★ 為什麼一定要換：判讀（04b）刻意以**弦長**計介面長度（使用者已逐項確認的口徑
      就是它：西北 153.7 m、東側 904.8 m ＝ 周長 63.2%），所以 `Frontage.boundary`
      是每 ~12 m 一段的弦所連成的折線，**它的線段內部不在基地邊界上**：邊界外凸處
      弦落在基地內，內凹處弦落在基地外。

      實測後果（善化案，本票踩過）：`道路面 ∩ 弦線` 在弦落於基地外的那一段
      **回 0.0 公尺**，於是「出入口與主要道路連通至臨路段」這個驗收條件被判成
      未達成——而路網其實好端端地接在邊界上。同一個弦線也讓
      `inward_normal_math_deg` 因「該點不在外環上」而回 None。
      症狀是「生不出候選」，病灶卻在**量法**（衍古〈幾何差集的隱形產物會翻轉法律
      判定〉的第二則通則）。

    做法：把弦的各頂點投影回環（頂點本來就取自環，投影是精確的），逐段沿環取
    substring 再接起來；參數遞減處即為環的起點，跨過去接續（判讀的首尾合併會
    產生正好一次跨越）。
    """
    if chord is None or chord.is_empty:
        return None
    pieces: list[LineString] = []
    for ring in _site_rings(site_geom):
        for ln in [chord] if isinstance(chord, LineString) else [
            g for g in getattr(chord, "geoms", ()) if isinstance(g, LineString)
        ]:
            cs = list(ln.coords)
            if len(cs) < 2:
                continue
            if min(ring.distance(Point(c)) for c in cs) > 1.0:
                continue  # 這條弦不屬於這個環
            ss = [ring.project(Point(c)) for c in cs]
            for a, b in zip(ss, ss[1:]):
                if b >= a:
                    seg = substring(ring, a, b)
                    if seg.length > 1e-9:
                        pieces.append(seg)
                else:  # 跨過環的起點
                    for s0, s1 in ((a, ring.length), (0.0, b)):
                        seg = substring(ring, s0, s1)
                        if seg.length > 1e-9:
                            pieces.append(seg)
    if not pieces:
        return None
    return linemerge(pieces)


def _longest_line(geom: BaseGeometry) -> LineString | None:
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, LineString):
        return geom
    cands = [g for g in getattr(geom, "geoms", ()) if isinstance(g, LineString)]
    if not cands:
        return None
    return max(cands, key=lambda c: (round(c.length, 6), round(c.bounds[0], 6)))


def _synthetic_access(site_geom: BaseGeometry, compass: str) -> LineString | None:
    """依宣告的方位取出基地邊界上朝該方位的最長連續段。

    ★ 只在呼叫端**明白宣告** `assumed_access` 時使用（合成基地測試）。
      這不是生成器的預設值：沒有宣告就硬錯。
    """
    vec = {
        "北": (0.0, 1.0), "南": (0.0, -1.0), "東": (1.0, 0.0), "西": (-1.0, 0.0),
        "東北": (0.7071, 0.7071), "西北": (-0.7071, 0.7071),
        "東南": (0.7071, -0.7071), "西南": (-0.7071, -0.7071),
    }.get(compass)
    if vec is None:
        return None
    polys = sorted_parts_list(parts_of(site_geom))
    if not polys:
        return None
    ring = max(polys, key=lambda p: p.area).exterior
    n = max(8, int(ring.length // _GREENBELT_SAMPLE_M))
    runs: list[list[LineString]] = []
    cur: list[LineString] = []
    for i in range(n):
        a = ring.interpolate(i / n, normalized=True)
        b = ring.interpolate((i + 1) / n, normalized=True)
        seg = LineString([a, b])
        mid = seg.interpolate(0.5, normalized=True)
        ang = inward_normal_math_deg(site_geom, mid)
        ok = False
        if ang is not None:
            ox, oy = -math.cos(math.radians(ang)), -math.sin(math.radians(ang))
            ok = ox * vec[0] + oy * vec[1] > 0.7071  # ±45°
        if ok:
            cur.append(seg)
        elif cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    if not runs:
        return None
    best = max(runs, key=lambda r: sum(s.length for s in r))
    return _longest_line(linemerge(best))


def resolve_access(site: Site, context: Context | None, params: dict) -> Access:
    """決定出入口所在的臨路段。**無有效臨路段即硬錯。**"""
    reading: SiteReading | None = context.reading if context is not None else None
    assumed = params.get("assumed_access")

    if reading is not None and reading.primary_access is not None:
        f = reading.primary_access
        # ★ 換成基地邊界上的真實弧線（見 `ring_arc_of`）：判讀給的是弦線，
        #   線段內部不在邊界上，拿它量「出入口與路網的接觸長度」會回 0.0 m。
        arc = ring_arc_of(site.geom, f.boundary)
        line = _longest_line(arc if arc is not None else f.boundary)
        if line is not None and line.length >= MIN_ENTRANCE_M:
            note = ""
            if arc is not None and isinstance(arc, MultiLineString) and len(arc.geoms) > 1:
                note = (
                    f"（該介面的邊界弧線為 {len(arc.geoms)} 段不相接的線，"
                    f"取最長者 {line.length:,.1f} m 作為出入口所在段）"
                )
            return Access(
                line=line,
                frontage=f,
                road_width_m=f.road_width_m,
                compass=f.compass,
                basis=(
                    f"判讀（04b）量得主要臨計畫道路段：{f.compass}側 {f.length_m:,.1f} m"
                    f"（佔周長 {f.perimeter_share:.1%}）"
                    + (f"、該處劃設路寬 {f.road_width_m:,.1f} m" if f.road_width_m else "")
                    + "。依審議規範十四點，主要出入口只能開設於臨計畫道路之邊界段。"
                    + note
                ),
                assumed=False,
            )

    if assumed:
        line = _synthetic_access(site.geom, str(assumed))
        if line is not None and line.length >= MIN_ENTRANCE_M:
            return Access(
                line=line,
                frontage=None,
                road_width_m=None,
                compass=str(assumed),
                basis=(
                    f"★★ **呼叫端宣告之假設出入口**（方位 {assumed}，"
                    f"邊界段長 {line.length:,.1f} m）。本次**未**以判讀取得臨計畫道路段，"
                    "此配置的出入口與聯外條件皆為假設，"
                    "**輸出不得用於送審**；十四點的量值仍為「未完成判定」。"
                ),
                assumed=True,
            )
        raise AccessRequiredError(
            f"宣告的假設出入口方位「{assumed}」在基地邊界上找不到長度 ≥ "
            f"{MIN_ENTRANCE_M:g} m 的朝該方位段落。請改宣告其他方位。"
        )

    why = "本次未進行基地周邊條件判讀（`Context.reading is None`）"
    if reading is not None:
        why = "判讀已執行，但**查無臨計畫道路之邊界段**"
        if reading.degradations:
            why += f"（判讀降級紀錄：{'；'.join(reading.degradations)}）"
    raise AccessRequiredError(
        "生成器硬錯：無有效臨路段，無從配置路網。\n"
        f"  原因：{why}。\n"
        "  依據：`config/rules/基地判讀規則.yaml`「出入口」（法條級，審議規範十四點）"
        "——主要出入口只能開設於臨計畫道路之邊界段，且不得以「現況有路可通」替代"
        "（現況農路或社區巷弄不是計畫道路）。\n"
        "  ★ 本層與判讀層刻意不同：判讀層 2026-09-01 起改為大聲降級留痕（本機 2019 "
        "粗版分區 shp 會判錯細長道路，以圖資缺漏觸發硬錯屬假性硬錯），"
        "但**生成器不能在不知道出入口在哪的情況下配置路網**"
        "——初版就是這樣產出無出入口的配置。見該 YAML 的 `⚠生成器` 欄。\n"
        "  可以怎麼做：①改走縣市都發局 ArcGIS 圖台取得現行版分區"
        "（本機 shp 僅作 fallback，見 CLAUDE.md 陷阱 3）；"
        "②確認基地界線是否真的不臨任何計畫道路；"
        "③合成基地測試請傳 params={'assumed_access': '北'} 明白宣告假設方位"
        "（會在方案 params 與 run_state 留痕，且標明輸出不得送審）。"
    )


# ---------------------------------------------------------------- ① 隔離綠帶


@dataclass(frozen=True)
class Greenbelt:
    parts: tuple[Polygon, ...]
    area_m2: float
    obliged_length_m: float
    min_inward_width_m: float | None
    uncovered_samples: int
    total_samples: int
    basis: str
    notes: tuple[str, ...]


def build_greenbelt(
    site_geom: BaseGeometry, reading: SiteReading | None, rules: PlacementRules
) -> Greenbelt:
    """毗鄰農業區之邊界段向內 `寬度` 公尺，編為綠地用地。**最先劃設。**

    ★ 義務側由判讀逐段量得，**不是全周界**。衍古〈法定門檻要照條文的判定對象算〉
      的同型錯誤之二：初版把隔離綠帶畫成全周界，等於把義務擴大到臨道路、
      未登錄地那幾面。**算多了與算少了同樣是錯**——本產線的義務側是
      `reading.greenbelt_frontages`（毗鄰農業區者），公共綠地／水域只列但書候選。

    ★ 綠帶**不套用**最小街廓寬度 12 m。那是可建築街廓的工程門檻；對一條法定
      10 公尺寬的綠帶套用，會把合法綠帶整條判成細條剔掉——法定義務被工程門檻吃掉，
      而三十六點的比例照樣算得出來。
    """
    w = rules.params.隔離綠帶寬度_m
    min_area = rules.params.隔離綠帶最小可編定面積_m2
    notes: list[str] = []
    if reading is None or not reading.greenbelt_frontages:
        return Greenbelt(
            parts=(), area_m2=0.0, obliged_length_m=0.0, min_inward_width_m=None,
            uncovered_samples=0, total_samples=0,
            basis=(
                "本案無毗鄰農業區之邊界段（判讀 `greenbelt_frontages` 為空），"
                "二十六點隔離綠帶義務側為 0。"
                if reading is not None
                else "★ 未判讀，無法認定隔離綠帶義務側；本方案**未**劃設隔離綠帶。"
            ),
            notes=(
                ()
                if reading is not None
                else ("⚠ 未判讀即生成：隔離綠帶義務側不明，二十六點無從滿足。",)
            ),
        )

    # ★ 同 `resolve_access`：判讀給的是**弦線**，帶要沿基地邊界的**真實弧線**劃。
    #   用弦線劃出的帶會在邊界外凸處退進基地、內凹處凸出基地外（外凸的部分被
    #   `intersection(site)` 切掉），面積因此系統性偏小——善化案實測 8,841 ㎡ vs
    #   904.8 m × 10 m ＝ 9,048 ㎡，少 2.3%。少算的是**法定義務**的量。
    lines = []
    for f in reading.greenbelt_frontages:
        if f.boundary is None:
            continue
        arc = ring_arc_of(site_geom, f.boundary)
        src = arc if arc is not None else f.boundary
        lines.extend(
            [src] if isinstance(src, LineString) else
            [g for g in getattr(src, "geoms", ()) if isinstance(g, LineString)]
        )
    if not lines:
        return Greenbelt(
            parts=(), area_m2=0.0,
            obliged_length_m=sum(f.length_m for f in reading.greenbelt_frontages),
            min_inward_width_m=None, uncovered_samples=0, total_samples=0,
            basis=(
                "⚠ 判讀認定有隔離綠帶義務側，但該介面**缺邊界線幾何**"
                "（`Frontage.boundary` 為 None，可能來自舊版 checkpoint）："
                "本方案未劃設隔離綠帶，二十六點無從滿足。"
            ),
            notes=("⚠ 隔離綠帶義務側缺邊界線幾何，未劃設。請重跑判讀（勿沿用舊 checkpoint）。",),
        )

    band = unary_union([ln.buffer(w, cap_style=2, join_style=1) for ln in lines])
    gb = _polygonal(band.intersection(site_geom))
    keep, dropped = [], []
    for p in sorted_parts_list(parts_of(gb)):
        (keep if p.area >= min_area else dropped).append(p)
    if dropped:
        notes.append(
            f"隔離綠帶有 {len(dropped)} 個零件面積合計 {sum(p.area for p in dropped):,.1f} ㎡ "
            f"小於可編定門檻 {min_area:g} ㎡，未單獨編定（併入道路）。"
        )

    gb_union = unary_union(keep) if keep else Polygon()
    # ── 逐段驗證內向寬度（票的驗收條件：寬度 ≥10 公尺逐段可驗）
    widths: list[float] = []
    uncovered = 0
    total = 0
    for ln in lines:
        n = max(1, int(ln.length // _GREENBELT_SAMPLE_M))
        for i in range(n):
            s = ln.interpolate((i + 0.5) / n, normalized=True)
            total += 1
            ang = inward_normal_math_deg(site_geom, s)
            if ang is None:
                continue
            r = math.radians(ang)
            ray = LineString(
                [(s.x, s.y), (s.x + math.cos(r) * w * 2.0, s.y + math.sin(r) * w * 2.0)]
            )
            # ★ 空綠帶不另走一條分支：`clip_line_component` 對空幾何本來就回 None，
            #   讓「未被覆蓋」只有**一個**計數點。分兩條路徑計數的話，把其中一條改壞
            #   （不計數）在另一條的測資上量不到——那正是本票反轉測試第二輪抓到的。
            seg = clip_line_component(ray, gb_union, s)
            if seg is None or seg.length < 1e-6:
                uncovered += 1
            else:
                widths.append(seg.length)
    if uncovered:
        notes.append(
            f"⚠ 隔離綠帶義務側有 {uncovered}/{total} 個抽樣點未被綠帶覆蓋"
            "（多為上述未達可編定門檻的零件所在處）：該處二十六點須以退縮建築滿足，"
            "須人工覆核。"
        )

    obliged_len = sum(f.length_m for f in reading.greenbelt_frontages)
    compasses = "、".join(
        f"{f.compass}側 {f.length_m:,.1f} m" for f in reading.greenbelt_frontages
    )
    basis = (
        f"審議規範二十六點：毗鄰農業區之邊界段（{compasses}，合計 {obliged_len:,.1f} m）"
        f"向內 {w:g} m 編為「綠地」用地，面積 {gb_union.area:,.1f} ㎡。"
        "★ 義務側由判讀（04b）逐段量得，**不是全周界**——把住宅區也算進去，"
        "善化案會從 904.8 m 變 1,228.4 m、綠帶多算 3,236 ㎡（假性通過三十六點）。"
        "★ 編為綠地故計入三十六點分子（`基地判讀規則.yaml`「隔離綠帶」編定條，"
        "**使用者專業判斷**級，2026-08-31）；未編定者僅為退縮空間，"
        "三十六點須另尋面積。"
    )
    if reading.greenbelt_exempt_frontages:
        basis += (
            "（另有二十六點但書**候選**："
            + "、".join(
                f"{f.compass}側{f.zone} {f.length_m:,.1f} m"
                for f in reading.greenbelt_exempt_frontages
            )
            + "——但書之認定須人工確認，產線不得代為豁免。）"
        )
    return Greenbelt(
        parts=tuple(keep),
        area_m2=gb_union.area,
        obliged_length_m=obliged_len,
        min_inward_width_m=round(min(widths), 2) if widths else None,
        uncovered_samples=uncovered,
        total_samples=total,
        basis=basis,
        notes=tuple(notes),
    )


# ---------------------------------------------------------------- ③ 路網軸線


@dataclass(frozen=True)
class AxisPlan:
    axes: tuple[Axis, ...]
    orientations: int  # 實際成形的軸線方向數；1 ＝ 所有軸線同向（路網不可能有交叉）
    detail: dict


def _plan_axes_spine(
    core: BaseGeometry, entry: Point, inward_deg: float, block_area: float, rules: PlacementRules
) -> AxisPlan | str:
    """單一脊線：主軸自出入口沿內向法向進入，次要分支垂直於它，必要時加服務道路。

    ★ 層級由**角色**決定：主軸是「自出入口進入的那一條」，不是「切得最早的那一刀」。
      初版按遞迴深度給寬度，第一刀最寬而第一刀是橫貫基地的最長一刀，
      結果寬 ≥20 m 者只佔道路面積 0.1%——層級實際上沒有形成。
    """
    P = rules.params
    tiers = P.道路層級寬度_m
    pad = axis_pad()
    to_work, to_world = work_frame(entry, inward_deg)
    core_w = to_work(core)
    if core_w.is_empty:
        return "可配置範圍為空（隔離綠帶扣除後無剩餘）"
    minx, miny, maxx, maxy = core_w.bounds

    spine_full = LineString([(minx - pad, 0.0), (maxx + pad, 0.0)])
    spine = clip_line_component(spine_full, core_w, Point(0.0, 0.0))
    if spine is None or spine.length < MIN_SPINE_LEN_M:
        got = 0.0 if spine is None else spine.length
        return (
            f"出入口位置拉不出主要道路（自出入口沿內向法向的主軸在可配置範圍內只有 "
            f"{got:,.0f} m < {MIN_SPINE_LEN_M:g} m）：**該調的是出入口位置檔位，"
            "不是基地界線**"
        )
    xs = [c[0] for c in spine.coords]
    xa, xb = min(xs), max(xs)
    L = xb - xa

    # ★ 街廓網格要覆蓋**整個可配置範圍**，不是只覆蓋主軸的射程。
    #
    #   實測踩過（善化案）：主軸自西北出入口進來只有 261 m，而可配置範圍在主軸
    #   垂向延伸 358 m、沿主軸方向也超出主軸兩端。把分支只佈在主軸的 x 區間內，
    #   主軸射程外的那一大片就完全沒被切分——交付的「街廓」最大達 51,243 ㎡
    #   （5.1 公頃），而 params 的平均值 1.36 公頃看起來還在合理區間裡。
    #   **平均數會把一塊 5 公頃的未切分區藏起來**，所以 params 同時報
    #   `街廓面積區間_m2`。
    depth_pos, depth_neg = max(0.0, maxy), max(0.0, -miny)
    span_x = maxx - minx

    axes: list[Axis] = []
    axes.append(
        Axis(
            line=to_world(spine), width_m=tiers["主要道路"], tier="主要道路",
            role=f"自出入口進入之主軸（長 {L:,.0f} m，止於可配置範圍邊緣＝隔離綠帶內緣）",
        )
    )

    rows = 0
    for sign, depth in ((1.0, depth_pos), (-1.0, depth_neg)):
        if depth <= 1e-6:
            continue
        n = max(1, math.ceil(depth / P.街廓深度上限_m))
        rows += n
        for k in range(1, n):
            y = sign * depth * k / n
            ln = clip_line_component(
                LineString([(minx - pad, y), (maxx + pad, y)]), core_w,
                Point((minx + maxx) / 2.0, y),
            )
            if ln is None or ln.length < MIN_FRONTAGE_M:
                continue
            axes.append(
                Axis(
                    line=to_world(ln), width_m=tiers["服務道路"], tier="服務道路",
                    role=f"與主軸平行之服務道路（距主軸 {abs(y):,.0f} m）",
                )
            )
    b_ref = (depth_pos + depth_neg) / max(1, rows)
    # 次要道路（垂直於主軸）的條數：把「街廓目標面積 ÷ 街廓參考深度」當作沿主軸
    # 方向的目標街廓寬度，再看可配置範圍在該方向的跨距容得下幾格。
    #
    # ★ 實測過另一種算法並否決：`格數 = 可配置面積 ÷ 街廓目標面積`（自帶填充率
    #   修正）。街廓平均面積確實漂亮了（善化案 0.70~1.09 公頃，10/12 落在
    #   0.5~1.5），但**道路率同時掉到 4.6~14.6%（0/12 落在 15~25%）**，
    #   而且 11,000 ㎡ 檔位在該基地上只算得出 1 行格子 → 一條分支都沒有
    #   → 退化成「只有主軸的兩塊 3.58 公頃大地」。
    #   兩個門檻在本基地上互相拉扯（深度上限 110 m 逼出 5 列，交叉性逼出 ≥2 行，
    #   於是格數 ≥10、平均 ≤0.75 公頃——**這是幾何結論，不是 bug**）。
    #   取本式是因為它在兩個門檻之間的落點較均衡，且街廓目標面積相對實得值的
    #   落差在 params 兩個欄位（目標／實得＋區間）都看得見。
    a = min(max(block_area / max(b_ref, 1e-6), P.街廓深度下限_m), 400.0)
    m = max(1, round(span_x / a))
    n_rib = 0
    for i in range(1, m):
        x = minx + span_x * i / m
        ln = clip_line_component(
            LineString([(x, miny - pad), (x, maxy + pad)]), core_w, Point(x, 0.0)
        )
        if ln is None or ln.length < MIN_FRONTAGE_M:
            continue
        n_rib += 1
        axes.append(
            Axis(
                line=to_world(ln), width_m=tiers["次要道路"], tier="次要道路",
                role=f"自主軸分支之次要道路 {i}/{m - 1}",
            )
        )
    orientations = 1 + (1 if n_rib else 0)
    return AxisPlan(
        axes=tuple(axes),
        orientations=orientations,
        detail={
            "主軸長度_m": round(L, 1),
            "可配置範圍_沿主軸長度_m": round(span_x, 1),
            "主軸兩側深度_m": [round(depth_pos, 1), round(depth_neg, 1)],
            "街廓列數": rows,
            "街廓參考深度_m": round(b_ref, 1),
            "次要道路間距_m": round(a, 1),
            "次要道路條數": n_rib,
        },
    )


def _plan_axes_loop(
    core: BaseGeometry, entry: Point, inward_deg: float, block_area: float, rules: PlacementRules
) -> AxisPlan | str:
    """環路：主要道路自出入口進入後成環（沿可配置範圍內縮 `b` 的環線），
    外圈以放射次要道路切出街廓，內圈容納集中公設。"""
    P = rules.params
    tiers = P.道路層級寬度_m
    pad = axis_pad()
    b = min(max(math.sqrt(block_area * _BLOCK_SHAPE_FACTOR), P.街廓深度下限_m), P.街廓深度上限_m)

    inner = _polygonal(core.buffer(-b))
    parts = sorted_parts_list(parts_of(inner))
    if not parts:
        return (
            f"可配置範圍內縮 {b:,.0f} m 後為空，無法形成環路"
            "（基地尺度相對街廓目標面積過小；改用單一脊線或較小的街廓目標面積）"
        )
    inner_main = max(parts, key=lambda p: (round(p.area, 6), round(p.bounds[0], 6)))
    if inner_main.area < block_area * 0.25:
        return (
            f"環路內圈僅 {inner_main.area:,.0f} ㎡（< 街廓目標面積的 1/4），"
            "環路成形但內圈容不下集中公設"
        )
    ring = inner_main.exterior.simplify(_LOOP_SIMPLIFY_M, preserve_topology=True)
    if not ring.within(core.buffer(0.5)):
        ring = inner_main.exterior  # 化簡後外凸，退回未化簡的環

    # 連接線：自出入口沿內向法向進入，至首次與環線相交處為止。
    r = math.radians(inward_deg)
    diag = math.hypot(core.bounds[2] - core.bounds[0], core.bounds[3] - core.bounds[1])
    ray = LineString(
        [(entry.x, entry.y), (entry.x + math.cos(r) * diag, entry.y + math.sin(r) * diag)]
    )
    seg = clip_line_component(ray, core, entry)
    if seg is None or seg.length < MIN_ENTRANCE_M:
        return "出入口沿內向法向進不了可配置範圍，環路無法連接"
    hit = seg.intersection(ring)
    if hit.is_empty:
        return (
            f"出入口至環路的連接線未觸及環線（內向可用長度 {seg.length:,.0f} m，"
            f"環線內縮 {b:,.0f} m）：改用單一脊線或較小的街廓目標面積"
        )
    pts = [g for g in ([hit] if isinstance(hit, Point) else getattr(hit, "geoms", ())) if isinstance(g, Point)]
    if not pts:
        pts = [Point(hit.centroid)]
    d_hit = min(seg.project(p) for p in pts)
    conn = substring(seg, 0.0, max(d_hit, MIN_ENTRANCE_M))

    axes: list[Axis] = [
        Axis(line=conn, width_m=tiers["主要道路"], tier="主要道路",
             role=f"自出入口進入之連接段（長 {conn.length:,.0f} m）"),
        Axis(line=LineString(ring.coords), width_m=tiers["主要道路"], tier="主要道路",
             role=f"環路主線（環長 {ring.length:,.0f} m，內縮 {b:,.0f} m）"),
    ]

    # 放射道路間距。★ 間距要按**外圈街廓的平均寬度**算，不是按環線長度算：
    #   外圈街廓是梯形，內邊長在環線上、外邊長在基地邊界上，而基地周長遠大於
    #   環線周長（合成實測 1,160 m vs 370 m）。只用環線長度會少算三倍條數，
    #   街廓平均面積因此從 1.05 公頃暴增到 2.71 公頃——**數字漂亮、街廓不可用**。
    core_outer = max(sorted_parts_list(parts_of(core)), key=lambda p: round(p.area, 6))
    band_mid_len = (ring.length + core_outer.exterior.length) / 2.0
    a = min(max(block_area / max(b, 1e-6), P.街廓深度下限_m), 400.0)
    m = max(2, round(band_mid_len / a))
    n_rad = 0
    for i in range(m):
        s = ring.interpolate(i / m, normalized=True)
        ang = inward_normal_math_deg(inner_main, s)
        if ang is None:
            continue
        out = math.radians(ang + 180.0)
        ln = clip_line_component(
            LineString(
                [
                    (s.x - math.cos(out) * 2.0, s.y - math.sin(out) * 2.0),
                    (s.x + math.cos(out) * (b + pad), s.y + math.sin(out) * (b + pad)),
                ]
            ),
            core,
            s,
        )
        if ln is None or ln.length < MIN_FRONTAGE_M:
            continue
        n_rad += 1
        axes.append(
            Axis(line=ln, width_m=tiers["次要道路"], tier="次要道路",
                 role=f"外圈放射次要道路 {i + 1}/{m}")
        )

    if inner_main.area > 2.0 * block_area:
        mrr = inner_main.minimum_rotated_rectangle
        cs = list(mrr.exterior.coords)[:-1] if mrr.geom_type == "Polygon" else []
        if len(cs) >= 4:
            e = max(
                ((cs[i], cs[(i + 1) % len(cs)]) for i in range(len(cs))),
                key=lambda pr: round(math.hypot(pr[1][0] - pr[0][0], pr[1][1] - pr[0][1]), 6),
            )
            dx, dy = e[1][0] - e[0][0], e[1][1] - e[0][1]
            n = math.hypot(dx, dy)
            c = inner_main.centroid
            ln = clip_line_component(
                LineString(
                    [
                        (c.x - dx / n * diag, c.y - dy / n * diag),
                        (c.x + dx / n * diag, c.y + dy / n * diag),
                    ]
                ),
                core,
                c,
            )
            if ln is not None and ln.length >= MIN_FRONTAGE_M:
                axes.append(
                    Axis(line=ln, width_m=tiers["服務道路"], tier="服務道路",
                         role="內圈服務道路（內圈面積大於 2 倍街廓目標面積時加設）")
                )

    return AxisPlan(
        axes=tuple(axes),
        orientations=1 + (1 if n_rad else 0),
        detail={
            "環線長度_m": round(ring.length, 1),
            "環線內縮_m": round(b, 1),
            "內圈面積_m2": round(inner_main.area, 1),
            "連接段長度_m": round(conn.length, 1),
            "放射次要道路條數": n_rad,
            "放射間距_m": round(a, 1),
            "外圈中線長度_m": round(band_mid_len, 1),
        },
    )


# ---------------------------------------------------------------- 單一候選


def _is_public(use: str) -> bool:
    return use in PUBLIC_FACILITY_USES or use in UTILITY_FACILITY_USES


def _prune_disconnected(core: BaseGeometry, axes: Sequence[Axis], entry: Point):
    """反覆剪掉與「含出入口的那一塊路網」不相接的軸線，回傳 `(軸線, 路網, 被剪掉的)`。

    ★ 主要道路（含出入口那條）永不被剪：它是連通性的基準，剪掉它整個配置就沒有
      出入口了。若主軸自己就與其餘軸線分離，`net.parts > 1` 會在呼叫端淘汰。
    """
    keep = list(axes)
    dropped: list[Axis] = []
    for _ in range(len(axes) + 1):
        net = build_road_network(core, keep)
        parts = [p for p in parts_of(net.road) if p.area > 1.0]
        if len(parts) <= 1:
            return tuple(keep), net, tuple(dropped)
        main = min(parts, key=lambda p: (round(p.distance(entry), 6), -round(p.area, 6)))
        nxt, cut = [], []
        for a in keep:
            if a.tier == "主要道路" or a.line.buffer(a.width_m / 2.0).intersection(main).area > 1.0:
                nxt.append(a)
            else:
                cut.append(a)
        if not cut:
            return tuple(keep), net, tuple(dropped)
        keep, dropped = nxt, dropped + cut
    return tuple(keep), build_road_network(core, keep), tuple(dropped)


def _park_direction(
    site_geom: BaseGeometry, reading: SiteReading | None, context: Context | None,
    rules: PlacementRules, position: str,
) -> Direction:
    """鄰里公園的方位。`鄰既有社區` 優先取判讀的既有社區介面，其次既有街道端頭。"""
    if position == "中央":
        return Direction(
            vector=(0.0, 0.0),
            basis="鄰里公園置中：使基地內各街廓步行距離均等（鄰里單元傳統作法）。設計判斷。",
            computed=True,
        )
    if reading is not None:
        comm = [f for f in reading.frontages if f.kind == "既有社區" and f.length_m > 0]
        if comm:
            f = max(comm, key=lambda x: (round(x.length_m, 3), x.compass))
            return direction_towards(
                site_geom, f.mid,
                basis=(
                    f"鄰既有社區側：判讀量得{f.compass}側既有社區介面（{f.zone}）"
                    f"{f.length_m:,.1f} m，公園配於該側使基地外既有社區一併落入 500 m "
                    "服務圈（審議規範二十七點都市設計；spec 評分維度「公設效益」）。"
                ),
            )
        if reading.street_ends:
            e = min(reading.street_ends, key=lambda x: (round(x.distance_m, 3), x.compass))
            return direction_towards(
                site_geom, e.at,
                basis=(
                    f"鄰既有社區側：判讀無既有社區介面，改取最近之既有街道端頭"
                    f"（{e.compass}側 {e.distance_m:,.1f} m，{e.source}）為代理位置。"
                ),
            )
    return resolve_direction("鄰既有社區側", site_geom, context, rules)


def _build_one(
    site: Site,
    context: Context | None,
    rules: PlacementRules,
    access: Access,
    *,
    entry_t: float,
    form: str,
    block_area: float,
    park_position: str,
    target_zone: str,
    substitute_land_ratio: float,
    building_coverage_pct: float | None,
    floor_area_ratio_pct: float | None,
) -> tuple[list[Parcel], dict] | str:
    """建一個候選。成功回 `(parcels, params)`；失敗回**淘汰原因字串**（不是 None，
    也不是湊數的結果）。"""
    site_geom = site.geom
    site_area = site.area_m2
    reading = context.reading if context is not None else None
    hy = rules.hygiene
    P = rules.params
    min_area, min_width = hy.最小街廓面積_m2, hy.最小街廓寬度_m

    # ── ① 隔離綠帶先扣
    gb = build_greenbelt(site_geom, reading, rules)
    gb_union = unary_union(list(gb.parts)) if gb.parts else Polygon()
    core = _polygonal(site_geom.difference(gb_union)) if gb.parts else site_geom
    if core.is_empty:
        return "隔離綠帶扣除後可配置範圍為空（基地過窄，綠帶橫貫）"
    core_parts = sorted_parts_list(parts_of(core))
    severed_note = ""
    if len(core_parts) > 1:
        # 綠帶帶狀幾何在介面轉角處會掐出零星小塊（善化案實測：一塊 2 ㎡ 的角落）。
        #
        # ★ 這裡曾經直接淘汰「切成 >1 塊」，結果**善化案 24 組候選全滅**，訊息說
        #   「基地在該處寬度不足 2×10 m」——而真正的情形是一塊 2 ㎡ 的數值產物。
        #   這正是衍古〈幾何差集的隱形產物會翻轉法律判定〉的第二則通則：
        #   **檢核條件否決全部候選時，先懷疑檢核本身。**
        #
        # 分界：小於「最小街廓面積」的零星塊本來就不可能單獨編定，**不視為切斷**，
        # 不從 core 移除也不加以開發——收尾時它自然落進 `道路用地`（道路最後推導，
        # 面積閉合恆成立，且不進三十六點分子，是保守方向）。
        # 有任何一塊大於該門檻才是**真的**被切斷：那要人來判斷，產線不代為決定。
        main = max(core_parts, key=lambda p: (round(p.area, 6), round(p.bounds[0], 6)))
        minor = [p for p in core_parts if p is not main]
        big = [p for p in minor if p.area > min_area]
        if big:
            return (
                f"隔離綠帶把可配置範圍切成 {len(core_parts)} 塊互不相連"
                f"（最大 {main.area:,.0f} ㎡，另有 {len(big)} 塊各大於最小街廓面積 "
                f"{min_area:g} ㎡）：基地在該處寬度不足 2×{P.隔離綠帶寬度_m:g} m"
            )
        core = main
        severed_note = (
            f"隔離綠帶在介面轉角處掐出 {len(minor)} 塊零星地塊，合計 "
            f"{sum(p.area for p in minor):,.1f} ㎡（各小於最小街廓面積 {min_area:g} ㎡）："
            "不視為基地被切斷，該面積收尾時落進道路用地（不進三十六點分子）。"
        )

    # ── ② 出入口
    entry = access.line.interpolate(entry_t, normalized=True)
    if core.distance(entry) > 0.5:
        return (
            f"出入口（臨路段 {entry_t:.0%} 位置）落在隔離綠帶內，"
            "無法自該處進入可配置範圍"
        )
    inward = inward_normal_math_deg(site_geom, entry)
    if inward is None:
        return f"出入口（臨路段 {entry_t:.0%} 位置）取不到內向法向（該點不在基地外環上）"

    # ── ③ 主要道路
    if form == "單一脊線":
        plan = _plan_axes_spine(core, entry, inward, block_area, rules)
    elif form == "環路":
        plan = _plan_axes_loop(core, entry, inward, block_area, rules)
    else:
        raise ValueError(f"未知的主要道路型式 {form!r}；合法值：{ROAD_FORMS}")
    if isinstance(plan, str):
        return plan

    # ★ 剪掉接不到出入口的軸線，再重建路網。
    #
    #   不規則基地上，一條與主軸平行的服務道路可能被基地形狀切成幾段，其中某段
    #   離所有分支都很遠——那不是一條路，是一塊被畫成路的地。規劃者不會畫它。
    #   剪掉之後那塊面積回到街廓（道路最後推導，閉合恆成立），不是憑空消失。
    #   ⚠ 剪掉幾條**必須留痕**（`捨棄不連通軸線數`）：靜默剪掉會讓「街廓平均面積
    #     突然變大」找不到原因。剪完仍不連通者才淘汰。
    axes, net, dropped_axes = _prune_disconnected(core, plan.axes, entry)
    if net.road.is_empty:
        return "道路網與可配置範圍無交集"
    if net.parts > 1:
        # ★ 兩種失效原因必須分開報（CLAUDE.md 陷阱 11）。使用者看到「凹形基地」
        #   會去改基地界線，但「所有軸線同向」的真正病灶是參數（街廓目標面積
        #   太大導致排不出分支）。診斷指錯方向跟沒有診斷一樣糟。
        # 剪枝後可能連分支都不剩，orientations 要照**剪枝後**的軸線重算，
        # 否則會拿「原本有分支」去否定「路網無交叉」這個正確的診斷。
        orientations = 1 + (1 if any(a.tier == "次要道路" for a in axes) else 0)
        if orientations <= 1:
            return (
                f"路網無交叉（{net.parts} 條同向道路互不相接）：可配置範圍在主軸垂向的"
                "深度不足以佈設分支，所有軸線同向。**該調的是街廓目標面積檔位**"
                "（改小可排出分支），不是基地界線"
            )
        return (
            f"道路網不連通（{net.parts} 塊；凹形／不規則可配置範圍使部分軸線落空）："
            "**該調的是出入口位置或主要道路型式**"
        )
    if net.primary_parts > 1:
        return f"主要道路不連續（自身分成 {net.primary_parts} 塊）：主軸被可配置範圍切斷"
    if not any(a.tier == "次要道路" for a in axes):
        # ★ 這一條是實測抓到的**無聲退化**：連通性檢查（`net.parts == 1`）對「只剩
        #   一條主軸」完全成立——一條路當然只有一塊。於是一個只有主軸、把 7.5 公頃
        #   切成兩塊各 3.58 公頃「街廓」的配置**通過了所有防線**，道路率 4.61%、
        #   層級分布 [主 100%, 次 0%, 服 0%]。
        #   路網之所以叫網，是因為有交叉。沒有任何分支就不是路網。
        return (
            "路網無交叉（剪枝後只剩主軸，沒有任何次要道路分支）："
            "可配置範圍在主軸方向的跨距容不下分支，或分支全部與主軸不相接。"
            "**該調的是街廓目標面積檔位（改小可排出分支）或出入口位置**，不是基地界線"
        )

    # 出入口與臨路段的接觸長度。
    #
    # ★ 不可直接用 `net.road.intersection(access.line)`：臨路段的弧線**正好落在
    #   道路面的邊界上**，而「線落在多邊形邊界上」的交集在數值上不可靠——實測回
    #   **0.0 公尺**（善化案 4 組候選因此全滅，訊息說「出入口未連通」，
    #   而路網明明接在邊界上）。這與 `subdivide.frontage_length` 要防的偽陰性
    #   同一個機制（兩次獨立 difference 的共用邊差 1e-13）。
    #   一律走探針：先侵蝕消痕跡、再脹出探測距離，然後量線與探針的交集。
    entrance = access.line.intersection(road_probe(net.road))
    entrance_len = float(getattr(entrance, "length", 0.0))
    if entrance_len < MIN_ENTRANCE_M:
        return (
            f"出入口與主要道路未連通至臨路段（實際接觸 {entrance_len:,.1f} m < "
            f"{MIN_ENTRANCE_M:g} m）"
        )

    # ── ⑤ 街廓（畸零地處理）
    res = clean_blocks(
        net.blocks, min_width_m=min_width, min_area_m2=min_area, min_angle_deg=hy.銳角門檻_度
    )
    if not res.kept:
        return "畸零地處理後無可用街廓（切出來的全是細條或銳角碎片）"
    kept = sorted_parts_list(list(res.kept))

    road_pre = _polygonal(core.difference(unary_union(kept)))
    if road_pre.is_empty:
        return "畸零地處理後道路用地為空"
    probe_pre = road_probe(road_pre)

    def road_frontage_ok(g: BaseGeometry) -> bool:
        return frontage_length(g, probe=probe_pre) >= MIN_FRONTAGE_M

    no_frontage = [b for b in kept if not road_frontage_ok(b)]
    if no_frontage:
        return f"街廓未臨路（{len(no_frontage)} 塊臨路長度 < {MIN_FRONTAGE_M:g} m）"

    def eligible(b: BaseGeometry) -> bool:
        """這塊地能不能單獨編定為一宗**可建築**用地（逐零件判定）。"""
        if b is None or b.is_empty:
            return False
        parts = parts_of(b)
        if not parts or abs(sum(pp.area for pp in parts) - b.area) > _AREA_EPS:
            return False
        return all(
            pp.area >= min_area and has_min_width(pp, min_width) and road_frontage_ok(pp)
            for pp in parts
        )

    # ── ④／⑥ 公設量體：隔離綠帶已扣，剩下要補的只有滯洪與鄰里公園
    inrange_ratio = max(0.0, P.public_target_ratio(target_zone) - substitute_land_ratio)
    public_now = gb.area_m2 + road_pre.area
    need_parkgreen = (P.公園綠地目標比例 + P.餘裕) * site_area
    park_need = max(0.0, need_parkgreen - gb.area_m2)
    park_area = max(park_need, P.鄰里公園最小面積_m2)
    det_residual = inrange_ratio * site_area - public_now - park_area
    det_min = P.滯洪設施最小佔基地比例 * site_area
    det_area = max(det_residual, det_min)

    d_det = direction_towards(
        site_geom, access.frontage.mid if access.frontage is not None else (entry.x, entry.y),
        basis=(
            f"排水出口側（{access.compass}，臨計畫道路側）。依 `基地判讀規則.yaml` "
            "`drainage_outlet`（**使用者專業判斷**級，優先於設計判斷）：開發後排水"
            "**不得排入農業灌溉渠道**，須排往道路側溝。"
            "★ 初版規則「滯洪設施配鄰既有排水路側」**方向相反，已作廢**"
            "（善化案圖資顯示排水渠道在東側 24.6 m，純依圖資會推出「滯洪往東」）。"
        ),
    )
    d_park = _park_direction(site_geom, reading, context, rules, park_position)

    pool = sum(b.area for b in kept)
    if park_area + det_area > pool + _AREA_EPS:
        return (
            f"街廓面積不足以配置公設（需滯洪 {det_area:,.0f} ㎡ ＋ 鄰里公園 "
            f"{park_area:,.0f} ㎡，可用街廓僅 {pool:,.0f} ㎡）"
        )

    assigned: list[tuple[str, BaseGeometry]] = []
    available: list[Polygon] = list(kept)
    區位依據: list[str] = []
    含規則推定 = False
    超額 = 0.0

    # ── ⑥ 鄰里公園：**一塊集中**，因此只指派一次
    #
    # ★ 實測踩過：沿用「累加到達標為止」的迴圈，公園會被配成兩塊
    #   （3,996 ㎡ ＋ 294 ㎡）。票要的是「**一塊**集中的鄰里公園，不是三塊散開的
    #   公設」——而 294 ㎡ 那一塊在 500 公尺服務圈上毫無意義，卻照樣計入
    #   三十六點分子。「配得出面積」不等於「配得出公園」。
    #
    # ★ 面積結算順序刻意是「公園先、滯洪後」，與 YAML `作業順序`（滯洪第 4 步、
    #   公園第 6 步）不同。那份順序講的是**規劃邏輯**（各配在哪一側，這決定方位）；
    #   這裡是**面積結算順序**：公園受單塊約束，實得面積不一定等於目標，
    #   滯洪的殘額必須用公園的**實得**面積算，否則三十四點會短少。
    #   差異寫進 params 的 `面積結算順序`，不能只有實作知道。
    d = d_park
    區位依據.append(f"公園｜{d.basis}")
    if not d.computed:
        含規則推定 = True
    ranked = [b for b in rank_blocks(available, site_geom, d) if eligible(b)]
    park_geom: BaseGeometry | None = None
    for blk in ranked[:_MAX_CUT_ATTEMPTS]:
        if blk.area <= park_area + _AREA_EPS:
            continue
        cut = cut_piece(
            blk, d.vector, park_area,
            min_width_m=min_width, min_area_m2=min_area, accept=road_frontage_ok,
        )
        if cut is None:
            continue
        piece, rest, _mode = cut
        park_geom = piece
        available.remove(blk)
        available = sorted_parts_list(available + parts_of(rest))
        break
    if park_geom is None:
        # 切不出來就整塊指派：寧可超額，也不產生兩塊散開的公設。
        whole = next((b for b in ranked if b.area >= P.鄰里公園最小面積_m2), None)
        if whole is None:
            return (
                "配不出達最小量體的集中鄰里公園"
                f"（需 ≥{P.鄰里公園最小面積_m2:,.0f} ㎡ 的**單一**街廓或可切塊）"
            )
        park_geom = whole
        available.remove(whole)
        超額 += max(0.0, whole.area - park_area)
    assigned.append(("公園", park_geom))
    park_actual = park_geom.area

    # ── ④ 滯洪：面積為殘額，依公園的**實得**面積重算
    det_residual = inrange_ratio * site_area - public_now - park_actual
    det_area = max(det_residual, det_min)

    for use, want, d in (("滯洪池", det_area, d_det),):
        if want <= _AREA_EPS:
            continue
        區位依據.append(f"{use}｜{d.basis}")
        if not d.computed:
            含規則推定 = True
        got = 0.0
        while got < want - _AREA_EPS:
            ranked = [b for b in rank_blocks(available, site_geom, d) if eligible(b)]
            if not ranked:
                break
            remain = want - got
            whole = next(
                (
                    b
                    for b in ranked
                    if b.area <= remain + _AREA_EPS
                    and (remain - b.area <= _AREA_EPS or remain - b.area >= min_area)
                ),
                None,
            )
            # ★ **先試切最靠排水側的街廓，切不動才整塊指派。**
            #
            #   原本的順序是「先找整塊塞得下的」——`ranked` 雖然依排水方向排序，
            #   但「塞得下」這個條件會跳過靠排水側的大塊、挑到遠處的小塊；
            #   而且下一輪還會再挑一塊，滯洪因此被配成 2~3 塊散在基地各處。
            #   善化案實測：**8/12 個候選有滯洪面積落在離臨路段 100 公尺以外，
            #   L0008 是整個滯洪設施都不在它宣稱的那一側**，而 params 的方位欄
            #   照樣寫「西北」、聲明照樣寫「臨計畫道路側」——報表上看不出異常。
            #   改為先切之後：滯洪在 12 個候選中全部收斂成**單一塊**，
            #   偏離降為 1/12（那一個是先天限制，已在 params 標明，不淘汰）。
            done = False
            for blk in ranked[:_MAX_CUT_ATTEMPTS]:
                cut = cut_piece(
                    blk, d.vector, remain,
                    min_width_m=min_width, min_area_m2=min_area, accept=road_frontage_ok,
                )
                if cut is None:
                    continue
                piece, rest, _mode = cut
                assigned.append((use, piece))
                available.remove(blk)
                # ★ 不丟棄任何零件。不合格的小塊留在 available，收尾時併入道路
                #   ——丟掉會讓分區面積總和短少。
                available = sorted_parts_list(available + parts_of(rest))
                got += piece.area
                done = True
                break
            if done:
                break
            if whole is not None:
                assigned.append((use, whole))
                available.remove(whole)
                got += whole.area
                continue
            if not done:
                blk = ranked[0]
                assigned.append((use, blk))
                available.remove(blk)
                超額 += blk.area - remain
                got += blk.area
            break

    if not any(u == "公園" for u, _g in assigned):
        return "配不出鄰里公園（所有街廓都切不出合格的公園用地）"
    if not any(u == "滯洪池" for u, _g in assigned):
        return "配不出滯洪設施（所有街廓都切不出合格的滯洪用地）"

    # ── ⑦ 收尾：道路**最後**才推導
    buildable: list[Polygon] = []
    absorbed: list[Polygon] = []
    for b in available:
        (buildable if eligible(b) else absorbed).append(b)
    if not buildable:
        return f"無任何可建築{target_zone}（公設吃掉全部街廓）"

    frag_use = hy.碎片歸屬用地
    used = unary_union([g for _u, g in assigned] + buildable + list(gb.parts))
    non_block = _polygonal(site_geom.difference(used))
    if frag_use == "道路用地":
        road_final, frag_parts = non_block, []
    else:
        # ★ 碎片若要另立用地（YAML 明文允許），它就是一宗要編定的用地，
        #   必須通過與其他用地**完全相同**的檢查。不合格者留在道路裡。
        frag_all = unary_union(list(res.offcuts) + absorbed).intersection(non_block)
        frag_parts = [g for g in sorted_parts_list(parts_of(frag_all)) if eligible(g)]
        road_final = non_block.difference(unary_union(frag_parts)) if frag_parts else non_block
    if road_final.is_empty:
        return "收尾後道路用地為空"
    # 交付值以**最終道路**重量一次：淘汰檢查必須在收尾前做（用 `net.road`），
    # 但 params 要描述的是交付出去的那個配置。兩者都走探針，理由同上。
    entrance_final = float(
        getattr(access.line.intersection(road_probe(road_final)), "length", 0.0)
    )

    # ── 組裝 parcels
    parcels: list[Parcel] = []
    for g in gb.parts:
        parcels.append(Parcel(use="綠地", geom=g, area_m2=g.area))
    for use, g in assigned:
        g = _polygonal(g)
        if not g.is_empty and g.area > _AREA_EPS:
            parcels.append(Parcel(use=use, geom=g, area_m2=g.area))
    for blk in buildable:
        parcels.append(Parcel(use=target_zone, geom=blk, area_m2=blk.area))
    for g in frag_parts:
        parcels.append(Parcel(use=frag_use, geom=g, area_m2=g.area))
    parcels.append(Parcel(use="道路用地", geom=road_final, area_m2=road_final.area))

    # ── ④ 驗算：滯洪**實際**落在哪，不是只宣告。
    #
    # ★ 方位是宣告的意圖，不是量測的結果，中間原本沒有人核對——`滯洪池_方位` 是
    #   寫死的 `access.compass`，而滯洪會被切成數塊散在基地各處。這是本產線最忌
    #   的失效型態：報表上看不出任何異常，Gate 也沒有一項會紅。
    det_parts = [
        pp for p in parcels if p.use == "滯洪池" for pp in parts_of(p.geom)
    ]
    det_dists = sorted(
        (round(pp.distance(access.line), 1), round(pp.area, 1)) for pp in det_parts
    )
    det_far_thr = P.滯洪偏離臨路段側門檻_m
    det_far = [(dd, aa) for dd, aa in det_dists if dd > det_far_thr]
    det_area_total = sum(aa for _dd, aa in det_dists) or 1.0

    公設面積 = sum(p.area_m2 for p in parcels if _is_public(p.use))
    公園綠地面積 = sum(p.area_m2 for p in parcels if p.use in PARK_GREEN_USES)
    road_area = road_final.area
    road_ratio = road_area / site_area if site_area else 0.0
    lo, hi = P.道路率合理區間
    tier_area = {t: net.tier_area_m2.get(t, 0.0) for t in TIER_ORDER}
    tier_share = {
        t: (round(tier_area[t] / net.road_area_m2, 4) if net.road_area_m2 else None)
        for t in TIER_ORDER
    }
    # 街廓＝路網切出來的塊（含後來編為公園／滯洪者）。★ 兩個口徑都要報：
    #   只報「可建築街廓」會漏掉被編為公設的那幾塊，只報「路網街廓」則看不出
    #   住宅街廓的實際尺度。票的門檻（0.5~1.5 公頃）講的是路網切出來的街廓。
    grid_areas = sorted(round(b.area, 1) for b in kept)
    block_areas = sorted(round(b.area, 1) for b in buildable)

    params: dict = {
        "生成器版本": GENERATOR_VERSION,
        "判讀來源": (
            "ticket 04b `SiteReading`（決定性事實）"
            if reading is not None
            else "★ 無判讀（`Context.reading is None`）"
        ),
        "作業順序": [
            {"序": s.序, "項目": s.項目, "規則": s.規則, "provenance": s.provenance, "依據": s.依據}
            for s in rules.steps
        ],
        "規則來源檔": rules.source,
        "規則版本": rules.版本,
        # ── ② 出入口
        "出入口_位置比例": round(entry_t, 4),
        "出入口_座標": [round(entry.x, 2), round(entry.y, 2)],
        "出入口_方位": access.compass,
        "出入口_內向方位角_度": round(inward, 2),
        "出入口_接觸臨路段長度_m": round(entrance_final, 1),
        "出入口_該處劃設路寬_m": access.road_width_m,
        "出入口_依據": access.basis,
        "出入口_為宣告假設": access.assumed,
        # ── ③ 路網
        "主要道路型式": form,
        "道路層級寬度_m": dict(P.道路層級寬度_m),
        "道路層級面積_m2": {t: round(tier_area[t], 1) for t in TIER_ORDER},
        "道路層級佔道路面積比": tier_share,
        "道路層級軸線長度_m": {t: round(net.tier_length_m.get(t, 0.0), 1) for t in TIER_ORDER},
        "主要道路長度_m": round(net.primary_length_m, 1),
        "主要道路連續": net.primary_parts == 1,
        "道路網連通塊數": net.parts,
        "道路軸線": [
            {"層級": a.tier, "寬度_m": a.width_m, "角色": a.role, "長度_m": round(a.line.length, 1)}
            for a in axes
        ],
        "捨棄不連通軸線數": len(dropped_axes),
        "捨棄不連通軸線": [a.role for a in dropped_axes],
        "路網幾何細節": plan.detail,
        "道路面積_m2": round(road_area, 1),
        "道路率": round(road_ratio, 4),
        "道路率合理區間": [lo, hi],
        "換算道路長度_m": (
            round(road_area / (sum(P.道路層級寬度_m.values()) / len(P.道路層級寬度_m)), 0)
        ),
        # ── ① 隔離綠帶
        "隔離綠帶_義務側長度_m": round(gb.obliged_length_m, 1),
        "隔離綠帶_寬度_m": P.隔離綠帶寬度_m,
        "隔離綠帶_面積_m2": round(gb.area_m2, 1),
        "隔離綠帶_佔基地": round(gb.area_m2 / site_area, 4) if site_area else None,
        "隔離綠帶_零件數": len(gb.parts),
        "隔離綠帶_最小實測內向寬度_m": gb.min_inward_width_m,
        "隔離綠帶_未覆蓋抽樣點": f"{gb.uncovered_samples}/{gb.total_samples}",
        "隔離綠帶_依據": gb.basis,
        # ── ④ 滯洪
        "滯洪池_面積_m2": round(sum(g.area for u, g in assigned if u == "滯洪池"), 1),
        # ★ 欄名刻意是「規則指定」不是「方位」：它是規則要求配過去的**目標**側，
        #   不是量出來的實際位置。原本叫 `滯洪池_方位` 會被當成事實讀，而實際位置
        #   由下面三個量值回報。
        "滯洪池_規則指定方位": access.compass,
        "滯洪池_塊數": len(det_parts),
        "滯洪池_各塊距臨路段_m": [
            {"距臨路段_m": dd, "面積_m2": aa} for dd, aa in det_dists
        ],
        "滯洪池_最遠距臨路段_m": det_dists[-1][0] if det_dists else None,
        "滯洪池_偏離臨路段側門檻_m": det_far_thr,
        "滯洪池_偏離臨路段側面積_m2": round(sum(aa for _dd, aa in det_far), 1),
        "滯洪池_偏離臨路段側佔滯洪面積": round(
            sum(aa for _dd, aa in det_far) / det_area_total, 4
        ),
        "滯洪區位聲明": (
            "【滯洪設施：**區位與面積都不是計算結果**】"
            f"區位＝臨計畫道路側（{access.compass}，＝判讀的排水出口側）。"
            "★ 這裡有**兩個軸**，不要混讀："
            "①**方位本身**由判讀（04b）實算而得，不是方位預設表的退回值"
            f"（見 `公設方位_是否退回方位預設表`＝{含規則推定}）；"
            "②但**「滯洪應配於臨計畫道路側」這條規則**是 `基地判讀規則.yaml` "
            "`drainage_outlet`（使用者專業判斷級）的推定，**非高程或水理分析**"
            "（本次無 DEM 亦未做逕流計算）。"
            f"★ 實際落點另見 `滯洪池_各塊距臨路段_m`（最遠 "
            f"{det_dists[-1][0] if det_dists else 0:,.1f} m）——"
            "宣告的意圖與量出來的位置是兩件事；"
            f"面積 {max(det_residual, det_min):,.0f} ㎡ 是「公設目標扣除隔離綠帶、道路、"
            f"鄰里公園後的**殘額**」"
            + (
                f"（殘額 {det_residual:,.0f} ㎡ 低於最小量體，已提高到基地的 "
                f"{P.滯洪設施最小佔基地比例:.0%}）"
                if det_residual < det_min
                else ""
            )
            + "，**與 100 年重現期逕流量無關，不得視為已檢核審議規範二十二之一**。"
            "用地類別為「滯洪池」＝**地面式**，不計入三十六點公園綠地廣場兒童遊樂場分子；"
            "若實際採地下式滯洪，改標「公園兼滯洪池」方可計入，但須另證開挖 ≤50%、"
            "覆土 ≥2 m 且經計畫書敘明（《都市計畫公共設施用地多目標使用辦法》§3③）。"
        ),
        # ── ⑥ 鄰里公園
        "鄰里公園_位置檔位": park_position,
        "鄰里公園_面積_m2": round(sum(g.area for u, g in assigned if u == "公園"), 1),
        "鄰里公園_目標面積_m2": round(park_area, 1),
        "鄰里公園_塊數": sum(1 for u, _g in assigned if u == "公園"),
        "面積結算順序": (
            "公園（單塊約束，先結算實得面積）→ 滯洪（殘額 ＝ 範圍內公設目標 − 隔離綠帶 "
            "− 道路 − 公園**實得**面積）。★ 與 `作業順序` 的第 4／6 步順序不同是刻意的："
            "那份順序講的是規劃邏輯（各配在哪一側，決定方位），這裡是面積結算順序。"
        ),
        # ── ⑤／⑦ 街廓與比例
        "街廓數": len(kept),
        "街廓目標面積_m2": block_area,
        # 路網切出來的街廓（含後來編為公園／滯洪者）——票的 0.5~1.5 公頃門檻對這個
        # 總面積一併回報：平均 x 塊數 必須等於它。三者不自洽就代表平均或區間
        # 算的是另一個集合（例如只算可建築街廓，把被編為公設的那幾塊藏起來）。
        "街廓總面積_m2": round(sum(grid_areas), 1),
        "街廓平均面積_m2": round(sum(grid_areas) / len(grid_areas), 1),
        "街廓平均面積_ha": round(sum(grid_areas) / len(grid_areas) / 10000.0, 3),
        "街廓面積區間_m2": [grid_areas[0], grid_areas[-1]],
        "可建築街廓數": len(buildable),
        "可建築街廓平均面積_ha": round(sum(block_areas) / len(block_areas) / 10000.0, 3),
        "可建築街廓面積區間_m2": [block_areas[0], block_areas[-1]],
        "目標分區": target_zone,
        "代用地比例_假設": round(substitute_land_ratio, 6),
        "公設目標比例_含代用地": round(P.public_target_ratio(target_zone), 6),
        "公設目標比例_範圍內": round(inrange_ratio, 6),
        "公設實際比例_範圍內": round(公設面積 / site_area, 6) if site_area else None,
        "公設超出範圍內目標_m2": round(公設面積 - inrange_ratio * site_area, 2),
        "公園綠地廣場兒童遊樂場比例": round(公園綠地面積 / site_area, 6) if site_area else None,
        "公園綠地目標比例": round(P.公園綠地目標比例 + P.餘裕, 6),
        "整塊指派超額_m2": round(max(0.0, 超額), 2),
        "建蔽率_pct": building_coverage_pct,
        "容積率_pct": floor_area_ratio_pct,
        "建蔽容積來源": (
            "申請人擬訂之土地使用分區管制要點值，**非由配置幾何推算**"
            if building_coverage_pct is not None or floor_area_ratio_pct is not None
            else "未提供（案件層級參數，非生成器可導出；缺值會使三十九點無法判定）"
        ),
        "畸零地_處數": len(res.offcuts) + len(absorbed),
        "畸零地_面積_m2": round(res.offcut_area_m2 + sum(a.area for a in absorbed), 2),
        "畸零地歸屬用地": frag_use,
        "畸零地門檻": {
            "最小街廓寬度_m": min_width,
            "最小街廓面積_m2": min_area,
            "銳角門檻_度": hy.銳角門檻_度,
            "provenance": hy.provenance,
        },
        "公設區位依據": 區位依據,
        # ★ 欄名刻意寫全：它問的是「**方位**有沒有退回方位預設表」這一個軸，
        #   與「滯洪應配於道路側**這條規則**本身是推定」是另一個軸。
        #   原本叫 `區位含規則推定`，與滯洪聲明裡的「依規則推定」讀起來互相抵銷，
        #   而看報表的人只會記住 False。
        "公設方位_是否退回方位預設表": 含規則推定,
        # ── 明確未做的事（不得靜默）
        "人行步道": (
            "★ 本版**未模擬人行步道**：三十七點（主要道路人行步道 ≥1.5 m）因此無量值，"
            "回「未完成判定」。人行道要進生成器的道路模型（PROJECT_STATUS 已列，待指派）。"
        ),
        "既有街道端頭串聯狀態": (
            f"判讀取得 {len(reading.street_ends)} 個既有街道端頭，"
            "本版**未**以其為路網硬約束（二十七點道路系統串聯既有社區 → ticket 07）"
            if reading is not None and reading.street_ends
            else "判讀未取得既有街道端頭"
        ),
        "袋狀端點迴車空間": (
            "★ 二十五點消防救災路線：袋狀路網端點須留迴車空間，**產線量不到**，"
            "列待人工確認。本規範不要求二條獨立聯外道路（那是非都市總編§26，不可互引）。"
        ),
    }
    if det_far:
        params["滯洪池_偏離臨路段側"] = (
            f"滯洪設施有 {len(det_far)} 塊、合計 {sum(aa for _dd, aa in det_far):,.0f} ㎡"
            f"（佔滯洪面積 {sum(aa for _dd, aa in det_far) / det_area_total:.1%}）"
            f"離臨路段超過 {det_far_thr:g} m，最遠 {det_dists[-1][0]:,.1f} m。"
            "★ 這一塊的出流必須**穿越整個開發區**才到得了道路側溝，"
            "而『不得排入農業灌溉渠道、須往道路側溝排』正是 `drainage_outlet`"
            "（使用者專業判斷級）要避免的情形——**須人工覆核排水路徑是否可行**。"
            "成因：靠排水側的街廓已被鄰里公園取用或尺寸切不動，配置程式退而取較遠者。"
            "可照做的調整：改 `--park-positions 鄰既有社區`（把公園讓開排水側）、"
            "或改小 `--block-areas`（讓靠排水側切得出合格的塊）。"
            "★ 本項只標明**不淘汰**——淘汰會把「殘額配置的先天限制」偽裝成「無解」，"
            "那是本產線最忌的失效型態（同 `道路率超出合理區間`）。"
        )
    if not (lo <= road_ratio <= hi):
        params["道路率超出合理區間"] = (
            f"道路率 {road_ratio:.2%} 落在合理區間 {lo:.0%}~{hi:.0%} 之外。"
            f"成因：街廓目標面積 {block_area:,.0f} ㎡ 搭配本基地的可配置範圍形狀，"
            f"使 {form}的軸線總長 "
            f"{sum(net.tier_length_m.values()):,.0f} m、平均路寬 "
            f"{road_area / max(sum(net.tier_length_m.values()), 1e-9):,.1f} m。"
            + (
                "偏高時改大街廓目標面積（--block-areas）可減少分支條數；"
                if road_ratio > hi
                else "偏低時改小街廓目標面積可增加分支條數；"
            )
            + "★ 本項只標明不淘汰——把「參數或量法不對」偽裝成「無解」是本產線最忌的失效型態。"
        )
    if gb.notes or severed_note:
        params["隔離綠帶註記"] = list(gb.notes) + ([severed_note] if severed_note else [])
    if res.notes:
        params["畸零地處理註記"] = list(dict.fromkeys(res.notes))
    if access.assumed:
        params["⚠輸出不得送審"] = (
            "本方案的出入口是呼叫端宣告的假設（`assumed_access`），非判讀量得。"
        )
    return parcels, params


# ---------------------------------------------------------------- 接縫


def _bump(d: dict[str, int], key: str) -> None:
    d[key] = d.get(key, 0) + 1


def generate_with_report(
    site: Site, context: Context | None = None, params: dict | None = None
) -> tuple[list[Layout], GenerationReport]:
    """參數掃描產生候選集，並回傳可稽核的生成報告（含淘汰統計）。

    `params` 可覆寫掃描維度（供測試與規劃人員縮小掃描範圍）：
    `entry_positions` / `road_forms` / `block_areas_m2` / `park_positions`
    / `target_zone` / `substitute_land_ratio` / `siting_rules_path`
    / `assumed_access`（合成基地宣告假設出入口方位，會留痕）。
    """
    p = dict(params or {})
    target_zone = str(p.get("target_zone", "住宅區"))
    rules = load_placement_rules(p.get("siting_rules_path"))
    P = rules.params
    substitute_land_ratio = float(p.get("substitute_land_ratio", DEFAULT_SUBSTITUTE_LAND_RATIO))
    building_coverage_pct = p.get("building_coverage_pct")
    floor_area_ratio_pct = p.get("floor_area_ratio_pct")

    # ★ 無有效臨路段 → 硬錯（在掃描之前）。這不是「所有候選都被淘汰」，
    #   而是「連配置的前提都不成立」，兩者不可混為一句話。
    access = resolve_access(site, context, p)

    entries = tuple(float(x) for x in p.get("entry_positions", P.出入口位置檔位))
    forms = tuple(p.get("road_forms", ROAD_FORMS))
    block_areas = tuple(float(x) for x in p.get("block_areas_m2", P.街廓目標面積_m2))
    park_positions = tuple(p.get("park_positions", PARK_POSITIONS))

    notes: list[str] = []
    if access.assumed:
        notes.append(
            "★★ 本次以**宣告的假設出入口**生成（非判讀量得）：輸出不得用於送審。"
        )
    if context is not None and context.anchors:
        notes.append(
            f"Context 提供 {len(context.anchors)} 個既有紋理錨點，"
            "本版**未**以其為路網硬約束（既有街道端頭串聯見 ticket 07）"
        )

    rejections: dict[str, int] = {}
    layouts: list[Layout] = []
    seen_layout: dict[tuple, str] = {}
    duplicate_of: dict[str, list[str]] = {}
    combos = 0

    for entry_t, form, block_area, park_position in itertools.product(
        entries, forms, block_areas, park_positions
    ):
        combos += 1
        out = _build_one(
            site, context, rules, access,
            entry_t=entry_t,
            form=form,
            block_area=block_area,
            park_position=park_position,
            target_zone=target_zone,
            substitute_land_ratio=substitute_land_ratio,
            building_coverage_pct=building_coverage_pct,
            floor_area_ratio_pct=floor_area_ratio_pct,
        )
        if isinstance(out, str):
            _bump(rejections, out)
            continue
        parcels, prm = out
        sig = tuple(sorted((pp.use, pp.geom.wkt) for pp in parcels))
        tag = f"出入口{entry_t:g}/{form}/{block_area:g}㎡/公園{park_position}"
        if sig in seen_layout:
            # ★ 訊息必須是**固定字串**，不可把「首見於哪組參數」串進去——
            #   那會讓每次淘汰各自成為一個 key，統計碎成一堆 1。
            _bump(rejections, "配置與先前候選完全相同（參數不同但幾何一致）")
            duplicate_of.setdefault(seen_layout[sig], []).append(tag)
            continue
        seen_layout[sig] = tag
        prm["掃描組合"] = tag
        layouts.append(
            Layout(layout_id=f"L{len(layouts) + 1:04d}", parcels=tuple(parcels), params=prm)
        )

    if duplicate_of:
        notes.append(
            f"有 {sum(len(v) for v in duplicate_of.values())} 組參數產出與其他組**完全相同**的"
            "配置，已去重；候選集的實際規模小於參數組合數"
        )
    report = GenerationReport(
        combinations=combos,
        emitted=len(layouts),
        rejections=dict(sorted(rejections.items())),
        notes=tuple(notes),
    )
    if not layouts:
        raise GenerationError(
            "本次參數掃描未產出任何候選配置。\n"
            + report.summary()
            + "\n★ 全部候選被否決時，先懷疑檢核本身：正確的幾何被錯誤的量法否決，"
            "症狀與『無解』一模一樣（衍古〈幾何差集的隱形產物會翻轉法律判定〉）。\n"
            + _suggest_params(site, block_areas, rules)
        )
    return layouts, report


def _suggest_params(site: Site, block_areas, rules: PlacementRules) -> str:
    """落空時給**可以直接照做的數字**，不是「請調整參數」這種廢話。"""
    P = rules.params
    b_min = min(
        min(max(math.sqrt(a * _BLOCK_SHAPE_FACTOR), P.街廓深度下限_m), P.街廓深度上限_m)
        for a in block_areas
    )
    mrr = site.geom.minimum_rotated_rectangle
    cs = list(mrr.exterior.coords)[:-1] if mrr.geom_type == "Polygon" else []
    if len(cs) >= 4:
        short = min(
            math.hypot(cs[(i + 1) % len(cs)][0] - cs[i][0], cs[(i + 1) % len(cs)][1] - cs[i][1])
            for i in range(len(cs))
        )
    else:
        bb = site.geom.bounds
        short = min(bb[2] - bb[0], bb[3] - bb[1])
    sug = max(1000.0, round((short / 3.0) ** 2 / 100.0) * 100.0)
    return (
        f"本基地最小外接矩形短邊 {short:.1f} m；扣除兩側隔離綠帶 "
        f"{2 * P.隔離綠帶寬度_m:g} m 後可配置深度約 {short - 2 * P.隔離綠帶寬度_m:.1f} m。"
        f"現有街廓目標面積檔位 {[round(a) for a in sorted(block_areas)]} 反推的街廓深度"
        f"最小為 {b_min:.0f} m。\n"
        f"    直接照做：CLI 加 --block-areas {sug:.0f}（較小的街廓可排出更多分支），"
        f"或 --entry-positions 0.2,0.5,0.8 換出入口位置，"
        f"或 --road-forms 單一脊線 只跑袋狀路網。"
    )


def generate(site: Site, context: Context, params: dict | None = None) -> Sequence[Layout]:
    """接縫簽章（ticket 01 定死）。要拿生成報告請改用 `generate_with_report()`。"""
    layouts, _ = generate_with_report(site, context, params)
    return layouts


__all__ = [
    "generate",
    "generate_with_report",
    "GenerationReport",
    "GenerationError",
    "AccessRequiredError",
    "Access",
    "Greenbelt",
    "GENERATOR_VERSION",
    "ROAD_FORMS",
    "PARK_POSITIONS",
    "MIN_FRONTAGE_M",
    "MIN_ENTRANCE_M",
    "MIN_SPINE_LEN_M",
    "DEFAULT_SUBSTITUTE_LAND_RATIO",
    "build_greenbelt",
    "resolve_access",
    "cut_piece",
]
