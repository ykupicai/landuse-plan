# -*- coding: utf-8 -*-
"""generate 接縫 — 遞迴切分 ＋ 參數掃描產生候選配置（ticket 06）。

```
基地 ─ 遞迴切分（subdivide）──→ 道路網 ＋ 街廓
                                   │
                     畸零地處理（geom_hygiene）：銳角弦切除、細條剔除
                                   │  ★ 碎片不丟棄，併入相鄰用地
                                   ↓
                     公設配置（siting，YAML 規則、設計判斷）
                                   ↓
                              Layout × N
```

## 四個掃描維度（笛卡兒積）

| 維度 | 檔位 |
|---|---|
| 切分方向 | 長軸／短軸／正南北 |
| 街廓目標深度 | 30／45／60 公尺 |
| 道路層級寬度 | 主20次12服8／主15次10服8／主12次10服8 |
| 公設配置策略 | `config/rules/公設配置策略.yaml` 的三個策略 |

## 確定性

全程**沒有任何隨機來源**——不用 random、不用時間、不用 set 迭代順序、不用未排序的
GEOS 零件順序。所有依序取用的幾何都先過 `geom_hygiene.sorted_parts_list`，
所有排序都以四捨五入後的座標為 tiebreak，二分取塊固定迭代次數（提前跳出會讓
結果取決於浮點路徑）。

## 不得靜默降級

生不出合格配置時**拋 `GenerationError` 並附淘汰統計**，不回一個湊數的結果。
淘汰統計是衍古〈幾何差集的隱形產物會翻轉法律判定〉的第二則通則：
「檢核條件否決全部候選時，先懷疑檢核本身——正確的幾何被錯誤的量法否決，
症狀與『無解』一模一樣。」統計直接指出是哪個條件擋掉的。

## 給 ticket 07 的介面

`Context.anchors` 目前**不影響**切分。ticket 07 要把錨點變成硬約束時：

1. 由錨點導出必經道路軸線，傳入 `subdivide.plan_cuts(forced_axes=...)`
   （該參數已存在，本版收到非空即硬錯，不會靜默忽略）。
2. `siting.resolve_direction()` 已會在錨點存在時改走實算並回 `computed=True`，
   不需改動。

本版偵測到 `context.anchors` 非空時，會在每個方案的 params 寫入 `錨點狀態`，
明白告訴使用者這批候選**沒有**以既有紋理為約束。
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from typing import Sequence

from shapely import make_valid
from shapely.affinity import rotate
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .geom_hygiene import clean_blocks, has_min_width, parts_of, sorted_parts_list
from .metrics import PARK_GREEN_USES, PUBLIC_FACILITY_USES, UTILITY_FACILITY_USES
from .seams import Context, Layout, Parcel, Site
from .siting import (
    Direction,
    SitingRules,
    Strategy,
    load_siting_rules,
    rank_blocks,
    resolve_direction,
)
from .subdivide import axis_options, frontage_length, plan_cuts, road_probe

GENERATOR_VERSION = "ticket06-v1"

# ---------------------------------------------------------------- 掃描維度

SWEEP_AXIS_NAMES: tuple[str, ...] = ("長軸", "短軸", "正南北")

SWEEP_BLOCK_DEPTH_M: tuple[float, ...] = (30.0, 45.0, 60.0)

# (檔位名, 各層級路寬)。level 0 為第一刀，之後逐層取下一個值，超出即用最後一個。
# ★ 刻意不提供「全部壓在法定下限（8 公尺）」的檔位——spec 驗收三把「道路寬度
#   全部壓在法定下限的貧弱路網」列為退化型態，生成器不該主動供應退化解。
SWEEP_ROAD_TIERS: tuple[tuple[str, tuple[float, ...]], ...] = (
    ("主20次12服8", (20.0, 12.0, 8.0)),
    ("主15次10服8", (15.0, 10.0, 8.0)),
    ("主12次10服8", (12.0, 10.0, 8.0)),
)

# 街廓最小臨路長度。低於此值視為「街廓未臨路」（spec 驗收三的退化型態）。
# ⚠ 工程門檻，非法定門檻。
MIN_FRONTAGE_M = 8.0

# 三十四點：公設＋公用設備＋代用地合計下限（住宅區 0.40／工業區 0.30），
# **其中代用地 ≥5% 是 40% 之內的強制下限，不是選配**。
# 因此「範圍內」的公設只需要 (下限 − 代用地比例)；把 40% 全配在範圍內、
# 代用地掛零，反而會讓代用地那一項判不通過，而且多吃了 5% 的可建築土地。
# 善化案的結構（範圍內 32.70% ＋ 代用地補足到 40%）是常態。
DEFAULT_SUBSTITUTE_LAND_RATIO = 0.05

# 三十六點：公園、綠地、廣場、兒童遊樂場合計下限（占申請變更總面積）。
# ★ 道路不計入，滯洪池（地面式）也不計入——所以它不會被道路面積「順便滿足」，
#   必須獨立瞄準，否則會生出一批三十四點過、三十六點必敗的候選。
PARK_GREEN_MIN_RATIO = 0.10

# 一項公設在「所有街廓都比缺口大」時，最多試切幾塊才放棄改為整塊指派。
# 排序在前的就是最符合方位偏好的，試到第 7 塊之後取到的位置已偏離策略本意，
# 而每次試切要做 2×_BISECT_ROUNDS 次 GEOS 交集——不設上限時 81 組候選要跑 32 秒，
# 設 6 之後降到 4 秒，配置結果不變。
_MAX_CUT_ATTEMPTS = 6

# 二分取塊的迭代次數。固定次數（不依容差提前跳出）是**確定性**所需。
# 34 次可把 400 公尺的搜尋區間收斂到 2.3e-8 公尺，遠超任何工程意義。
_BISECT_ROUNDS = 34

_AREA_EPS = 1e-6


class GenerationError(RuntimeError):
    """生不出任何合格候選。訊息內含淘汰統計，指出是哪個條件擋掉的。"""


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

    1. **整寬條帶**（`條帶`）：垂直於偏好方向切一刀。最自然，但小面積時條帶會
       變成細長帶——那正是 spec 驗收三列為退化型態的「公設被切成細長條」。
    2. **角隅取塊**（`角隅+`／`角隅-`）：等比例縮放的角落矩形，錨在偏好方向的
       兩個角。條帶不合格時改用；實務上鄰里公園佔街廓一角亦為常見作法。
       備兩個角是因為其中一角可能整個貼著基地邊界而完全不臨路。

    全部不合格就回 None，由呼叫端整塊指派——**寧可公設超額，也不產生
    細長公設或不臨路公設**。超額量記在方案 params 的 `公設超額_m2`。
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
          這正是〈幾何差集的隱形產物會翻轉法律判定〉的核心型態，
          而本模組存在的理由就是擋它。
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

    # 每個取法：(名稱, 依參數產生切割矩形的函式, 參數下界, 上界)。
    # 三者的面積對參數都必須是**遞減**的（_bisect_take 的前提）。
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
        # 取出塊必須是**單一**多邊形：一宗用地被切成互不相連的兩塊，
        # 其中一塊往往就是不臨路的畸零地。剩餘塊可多零件，但每個零件都要合格。
        if qualified(piece, single_part=True) and qualified(rest, single_part=False):
            return _rot(piece, ang, origin=origin), _rot(rest, ang, origin=origin), name

    return None


# ---------------------------------------------------------------- 單一候選


def _is_public(use: str) -> bool:
    return use in PUBLIC_FACILITY_USES or use in UTILITY_FACILITY_USES


def _placement_targets(strategy: Strategy, need: float, min_area_m2: float) -> dict[int, float]:
    """把策略的補足比例換成各項的目標面積，並把**過小的份額重分配**掉。

    回傳 `{id(placement): 目標面積}`；被剔除者不出現在字典裡。

    為什麼要重分配：策略寫的是比例，但基地小的時候某一項的比例份額會小於
    最小街廓面積，硬配就會生出一塊自己都不承認的畸零地（實測：1 公頃方形基地、
    策略 C 的兒童遊樂場份額 163.5 ㎡，而本產線的最小街廓面積是 200 ㎡）。
    重分配是**依剩餘項的原比例**等比放大，維持策略的相對意圖。

    ⚠ 這會改變策略的實際組成，因此呼叫端必須把被剔除的項寫進 `策略未配置項`，
      讓使用者看得到「你要的兒童遊樂場因為基地太小沒有配」。
    """
    pls = list(strategy.placements)
    targets = {id(p): need * p.補足比例 for p in pls}
    alive = [p for p in pls]
    while True:
        small = [p for p in alive if targets[id(p)] < min_area_m2]
        if not small or len(small) == len(alive):
            break
        freed = sum(targets[id(p)] for p in small)
        for p in small:
            alive.remove(p)
            targets[id(p)] = 0.0
        denom = sum(p.補足比例 for p in alive)
        if denom <= 0:
            break
        for p in alive:
            targets[id(p)] += freed * p.補足比例 / denom
    # 連最大的一項都小於最小街廓面積（need 本身就很小）：
    # 全部併給比例最大者，並提高到最小街廓面積。超額 < 一塊街廓，可接受；
    # 若反過來讓公設短少，會直接害三十四點不通過。
    if alive and all(targets[id(p)] < min_area_m2 for p in alive):
        keep = max(alive, key=lambda p: (p.補足比例, -pls.index(p)))
        for p in alive:
            if p is not keep:
                targets[id(p)] = 0.0
        targets[id(keep)] = max(need, min_area_m2)
    return {k: v for k, v in targets.items() if v > 0.0}


def _build_one(
    site: Site,
    context: Context | None,
    rules: SitingRules,
    *,
    axis_name: str,
    axis_deg: float,
    block_depth_m: float,
    tier_name: str,
    road_widths: tuple[float, ...],
    strategy: Strategy,
    target_zone: str,
    substitute_land_ratio: float,
    building_coverage_pct: float | None,
    floor_area_ratio_pct: float | None,
) -> tuple[list[Parcel], dict] | str:
    """建一個候選。成功回 `(parcels, params)`；失敗回**淘汰原因字串**（不是 None，
    也不是湊數的結果）。"""
    site_geom = site.geom
    hy = rules.hygiene

    sk = plan_cuts(
        site_geom,
        axis_deg=axis_deg,
        block_depth_m=block_depth_m,
        road_widths=road_widths,
    )
    if not sk.cuts:
        return "基地尺度不足：以此街廓目標深度與路寬切不出任何道路"
    if sk.road.is_empty:
        return "道路網與基地無交集"
    if sk.road_network_parts > 1:
        # 兩種失效原因必須分開報。使用者看到「凹形基地」會去改基地界線，
        # 但狹長基地的真正病灶是「所有刀同向」，該調的是街廓目標深度檔位。
        # 診斷指錯方向跟沒有診斷一樣糟。
        if sk.orientations <= 1:
            return (
                f"路網無交叉（{sk.road_network_parts} 條平行道路互不相接）："
                "基地短邊小於「2×街廓目標深度＋路寬」，遞迴永遠只切得動長邊，"
                "所有切分同向。狹長基地的典型失效"
            )
        return f"道路網不連通（{sk.road_network_parts} 塊；凹形基地使部分切分落空）"

    res = clean_blocks(
        sk.blocks,
        min_width_m=hy.最小街廓寬度_m,
        min_area_m2=hy.最小街廓面積_m2,
        min_angle_deg=hy.銳角門檻_度,
    )
    if not res.kept:
        return "畸零地處理後無可用街廓（切出來的全是細條或銳角碎片）"

    kept = sorted_parts_list(list(res.kept))
    frag_use = hy.碎片歸屬用地
    min_area = hy.最小街廓面積_m2
    min_width = hy.最小街廓寬度_m

    # 切分階段的道路。公設配置完成後會**重算**（見下方「收尾」），
    # 因為配置過程還會再產生碎片，而那些碎片同樣不得憑空消失。
    road_pre = site_geom.difference(unary_union(kept))
    if road_pre.is_empty:
        return "畸零地處理後道路用地為空"

    # ── 退化偵測：街廓未臨路（spec 驗收三）
    # 探針算一次重複用：每塊街廓都要量臨路，而每次量都要做兩次 buffer。
    probe_pre = road_probe(road_pre)
    no_frontage = [b for b in kept if frontage_length(b, probe=probe_pre) < MIN_FRONTAGE_M]
    if no_frontage:
        return f"街廓未臨路（{len(no_frontage)} 塊臨路長度 < {MIN_FRONTAGE_M:g} m）"

    # ── 公設配置
    site_area = site.area_m2
    # road_pre ＝ 道路 ＋ 畸零碎片，兩者依 YAML 規則都歸公設類用地。
    # 用它估算是保守的：最終道路只會比 road_pre 大（配置階段還會再生碎片），
    # 因此公設實際比例只會高於目標、不會低於——方向安全，不會假性違反三十四點。
    # 碎片幾乎都會落回道路（見收尾），因此一律以 road_pre 估算；
    # 只有在碎片另立為**非公設**用地時才扣掉，那是低估公設的保守方向。
    public_now = road_pre.area - (0.0 if _is_public(frag_use) else res.offcut_area_m2)
    # ── 生成目標：三十四點與三十六點**兩條都要滿足，取嚴**
    #
    # 初版只瞄準三十四點，於是道路吃掉多少、公園綠地就少多少：實測 231 個候選
    # 有 42 個（18%）三十六點必敗。方向雖然安全（假性不通過），但「生成 N 案
    # 給使用者挑」等於打了對折。
    total_ratio = strategy.target_ratio(target_zone)  # 已含餘裕
    inrange_ratio = max(0.0, total_ratio - substitute_land_ratio)
    need_total = inrange_ratio * site_area - public_now

    # 三十六點：公園綠地廣場兒童遊樂場的量體。策略裡只有部分項計入分子
    #（滯洪池不計入），因此要把目標除以「計入分子的份額」才會真的達標。
    pg_share = sum(pl.補足比例 for pl in strategy.placements if pl.use in PARK_GREEN_USES)
    need_parkgreen = (PARK_GREEN_MIN_RATIO + strategy.餘裕) * site_area
    need_for_pg = need_parkgreen / pg_share if pg_share > 0 else 0.0

    need = max(need_total, need_for_pg)
    target_ratio = total_ratio
    # **規劃**的公設比例＝已有的（道路）＋打算再配的。這是「本方案想配多少」，
    # 與「法定下限」是兩回事：三十六點吃緊時 need 會大於三十四點的缺口。
    # 上界斷言要對照這個值，才量得到真正的浪費（見 tests 的超額上界測試）。
    planned_public_ratio = (public_now + max(0.0, need)) / site_area if site_area else 0.0

    def road_frontage_ok(g: BaseGeometry) -> bool:
        return frontage_length(g, probe=probe_pre) >= MIN_FRONTAGE_M

    def eligible(b: BaseGeometry) -> bool:
        """這塊地能不能單獨編定為一宗用地。

        取塊的剩餘零件會被放回候選池，其中可能有細小或細長的碎塊。
        不擋掉的話，下一項公設會把 92 ㎡ 的碎塊當成「整塊放得下」而直接指派成公園
        ——那就是自己產出畸零地（實測踩過）。
        不合格的碎塊留在池子裡不指派，收尾時自動併入道路，面積不會消失。
        """
        if b is None or b.is_empty:
            return False
        parts = parts_of(b)
        if not parts or abs(sum(pp.area for pp in parts) - b.area) > _AREA_EPS:
            return False
        return all(
            pp.area >= min_area and has_min_width(pp, min_width) and road_frontage_ok(pp)
            for pp in parts
        )

    assigned: list[tuple[str, BaseGeometry]] = []
    available: list[Polygon] = list(kept)
    區位依據: list[str] = []
    未配置項: list[str] = []
    含規則推定 = False
    滯洪聲明 = ""
    超額 = 0.0

    if need > _AREA_EPS:
        pool = sum(b.area for b in available)
        if need > pool + _AREA_EPS:
            return (
                f"街廓面積不足以達成公設目標比例 {target_ratio:.3f}"
                f"（尚缺 {need:,.0f} ㎡，可用街廓僅 {pool:,.0f} ㎡）"
            )
        # 每項的目標面積。低於最小街廓面積者不單獨編定，其份額重分配給其餘項——
        # 否則會產出 163 ㎡ 的「兒童遊樂場」，那依本檔自訂的畸零地門檻就是畸零地
        # （實測：1 公頃方形基地、策略 C 的兒童遊樂場份額只有 163.5 ㎡）。
        targets = _placement_targets(strategy, need, min_area)
        累計目標 = 0.0
        已配 = 0.0
        for pl in strategy.placements:
            share_area = targets.get(id(pl), 0.0)
            if share_area <= _AREA_EPS:
                未配置項.append(f"{pl.use}（份額 {need * pl.補足比例:,.0f} ㎡ 低於最小街廓面積，改配於其餘項）")
                continue
            累計目標 += share_area
            want = 累計目標 - 已配
            d: Direction = resolve_direction(pl.方位偏好, site_geom, context, rules)
            if want <= _AREA_EPS:
                未配置項.append(f"{pl.use}（前項整塊指派已超額，本項配置面積歸零）")
                continue
            區位依據.append(f"{pl.use}｜{d.basis}")
            if not d.computed:
                含規則推定 = True
            if pl.規則非計算 and pl.use in ("滯洪池", "公園兼滯洪池"):
                滯洪聲明 = (
                    "【滯洪設施：區位與面積都不是計算結果】"
                    "區位採「鄰既有排水路側」**規則**推定，非高程／水理分析（本次無 DEM）；"
                    "面積為「公設目標扣除道路後的**殘額**」，"
                    "與 100 年重現期逕流量無關，**不得視為已檢核審議規範二十二之一**。"
                    f"用地類別為「{pl.use}」"
                    + (
                        "＝地面式，不計入三十六點公園綠地廣場兒童遊樂場分子；"
                        "若實際採地下式滯洪，改標「公園兼滯洪池」方可計入，"
                        "但須另證開挖 ≤50%、覆土 ≥2 m 且經計畫書敘明。"
                        if pl.use == "滯洪池"
                        else "＝地下式，公園全額計入三十六點分子，須另證開挖 ≤50%、覆土 ≥2 m。"
                    )
                )
            got = 0.0
            while got < want - _AREA_EPS:
                ranked = [b for b in rank_blocks(available, site_geom, d) if eligible(b)]
                if not ranked:
                    break
                remain = want - got
                # 1) 整塊放得下者：取排序最前（最符合方位偏好）的那一塊。
                #    但不接受「拿完之後剩餘缺口小於最小街廓面積」的塊——那會逼下一輪
                #    去切一小片畸零地出來。缺口要嘛剛好歸零，要嘛還夠切一塊像樣的。
                whole = next(
                    (
                        b
                        for b in ranked
                        if b.area <= remain + _AREA_EPS
                        and (remain - b.area <= _AREA_EPS or remain - b.area >= min_area)
                    ),
                    None,
                )
                if whole is not None:
                    assigned.append((pl.use, whole))
                    available.remove(whole)
                    got += whole.area
                    continue
                # 2) 找排序最前、切得動的那一塊（取出塊與剩餘塊都要合格且臨路）
                done = False
                for blk in ranked[:_MAX_CUT_ATTEMPTS]:
                    cut = cut_piece(
                        blk,
                        d.vector,
                        remain,
                        min_width_m=min_width,
                        min_area_m2=min_area,
                        accept=road_frontage_ok,
                    )
                    if cut is None:
                        continue
                    piece, rest, _mode = cut
                    assigned.append((pl.use, piece))
                    available.remove(blk)
                    # ★ 不丟棄任何零件。不合格的小塊留在 available，收尾時會被
                    #   歸為畸零碎片併入道路——丟掉會讓分區面積總和短少。
                    available = sorted_parts_list(available + parts_of(rest))
                    got += piece.area
                    done = True
                    break
                if not done:
                    # 3) 每一塊都切不出合格者 → 整塊指派。
                    #    寧可超額，也不產生細長／不臨路的公設（spec 驗收三的退化型態）。
                    blk = ranked[0]
                    assigned.append((pl.use, blk))
                    available.remove(blk)
                    超額 += blk.area - remain
                    got += blk.area
                break
            已配 += got

    # ── 收尾：道路**最後**才推導
    #
    # 配置階段的取塊會再生出零星小塊。若沿用配置前算好的道路，那些小塊既不在
    # 任何用地裡、也不在道路裡，面積就憑空消失了——`AreaClosureError` 抓得到，
    # 但正確的修法是不要弄丟，不是放寬容差。
    # 因此：先定出所有「可建築街廓」，道路＝基地 − 全部已定用地，
    # 剩下的一切（原始道路帶、銳角碎片、取塊殘渣）自動落進道路，閉合恆成立。
    buildable: list[Polygon] = []
    absorbed: list[Polygon] = []
    for b in available:
        (buildable if eligible(b) else absorbed).append(b)

    used = unary_union([g for _use, g in assigned] + buildable)
    non_block = site_geom.difference(used)
    if frag_use == "道路用地":
        # 碎片就是路權的一部分，不另立宗地。
        road_final, frag_parts = non_block, []
    else:
        # ★ 碎片若要另立用地（YAML 明文允許 `碎片歸屬用地: 綠地`），
        #   它就是一宗要編定的用地，必須通過與其他用地**完全相同**的檢查。
        #   初版直接把 union 後的碎片整塊發出去，於是會產出 2 ㎡ 的「綠地」——
        #   而預設值是「道路用地」，讓每條退化測試都因為
        #   `if p.use == "道路用地": continue` 而跳過它，缺陷從未曝光。
        #   不合格的碎片留在道路裡（碎片本來多半就不合格，這是預期結果）。
        frag_all = unary_union(list(res.offcuts) + absorbed).intersection(non_block)
        frag_parts = [g for g in sorted_parts_list(parts_of(frag_all)) if eligible(g)]
        road_final = non_block.difference(unary_union(frag_parts)) if frag_parts else non_block

    if road_final.is_empty:
        return "收尾後道路用地為空"

    # ── 組裝 parcels
    parcels: list[Parcel] = []
    for use, g in assigned:
        g = _polygonal(g)  # 交付前再保一道：宗地圖層不得含 1-D 幾何
        if not g.is_empty and g.area > _AREA_EPS:
            parcels.append(Parcel(use=use, geom=g, area_m2=g.area))
    for blk in buildable:
        parcels.append(Parcel(use=target_zone, geom=blk, area_m2=blk.area))
    for g in frag_parts:
        parcels.append(Parcel(use=frag_use, geom=g, area_m2=g.area))
    parcels.append(Parcel(use="道路用地", geom=road_final, area_m2=road_final.area))

    if not any(p.use == target_zone for p in parcels):
        return f"無任何可建築{target_zone}（公設吃掉全部街廓）"

    公設面積 = sum(p.area_m2 for p in parcels if _is_public(p.use))
    公園綠地面積 = sum(p.area_m2 for p in parcels if p.use in PARK_GREEN_USES)
    params: dict = {
        "生成器版本": GENERATOR_VERSION,
        "切分方向": axis_name,
        "切分方位角_度": round(axis_deg, 4),
        "街廓目標深度_m": block_depth_m,
        "道路層級": tier_name,
        "道路層級寬度_m": list(road_widths),
        "公設配置策略": strategy.id,
        "策略名稱": strategy.名稱,
        "策略provenance": strategy.provenance,
        "策略來源檔": rules.source,
        "目標分區": target_zone,
        "代用地比例_假設": round(substitute_land_ratio, 6),
        "公設目標比例_含代用地": round(target_ratio, 6),
        "公設目標比例_範圍內": round(inrange_ratio, 6),
        "公設規劃比例": round(planned_public_ratio, 6),
        "公設實際比例_範圍內": round(公設面積 / site_area, 6) if site_area else None,
        "公園綠地廣場兒童遊樂場比例": round(公園綠地面積 / site_area, 6) if site_area else None,
        "公園綠地目標比例": round(PARK_GREEN_MIN_RATIO + strategy.餘裕, 6),
        # 整塊指派造成的估計超額（下限 0；分項可能因後續縮手而抵銷）
        "整塊指派超額_m2": round(max(0.0, 超額), 2),
        # 真正的超額：最終公設面積減去範圍內目標。負值代表**短少**，
        # 那是三十四點會不通過的訊號，必須看得見，不可 clamp。
        "公設超出範圍內目標_m2": round(公設面積 - inrange_ratio * site_area, 2),
        "建蔽率_pct": building_coverage_pct,
        "容積率_pct": floor_area_ratio_pct,
        "建蔽容積來源": (
            "申請人擬訂之土地使用分區管制要點值，**非由配置幾何推算**"
            if building_coverage_pct is not None or floor_area_ratio_pct is not None
            else "未提供（案件層級參數，非生成器可導出；缺值會使三十九點無法判定）"
        ),
        "街廓數": len(kept),
        "可建築街廓數": len(buildable),
        "道路刀數": len(sk.cuts),
        "道路網連通塊數": sk.road_network_parts,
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
        "區位含規則推定": 含規則推定,
    }
    if 未配置項:
        params["策略未配置項"] = 未配置項
    if 滯洪聲明:
        params["滯洪區位聲明"] = 滯洪聲明
    if res.notes:
        params["畸零地處理註記"] = list(dict.fromkeys(res.notes))
    return parcels, params


# ---------------------------------------------------------------- 接縫


def _bump(d: dict[str, int], key: str) -> None:
    d[key] = d.get(key, 0) + 1


def generate_with_report(
    site: Site, context: Context | None = None, params: dict | None = None
) -> tuple[list[Layout], GenerationReport]:
    """參數掃描產生候選集，並回傳可稽核的生成報告（含淘汰統計）。

    `params` 可覆寫掃描維度（供測試與規劃人員縮小掃描範圍）：
    `axes` / `block_depths_m` / `road_tiers` / `strategy_ids` / `target_zone`
    / `siting_rules_path`。
    """
    p = dict(params or {})
    target_zone = str(p.get("target_zone", "住宅區"))
    substitute_land_ratio = float(
        p.get("substitute_land_ratio", DEFAULT_SUBSTITUTE_LAND_RATIO)
    )
    # ★ 建蔽率／容積率**不是**生成器該算的東西：它們是計畫書「土地使用分區管制
    #   要點」裡的規劃決定，不是從配置幾何導出的量。這裡只原樣帶進 params，
    #   由案件層級（plan_case／CLI）提供。缺值時三十九點會是「未完成判定」。
    building_coverage_pct = p.get("building_coverage_pct")
    floor_area_ratio_pct = p.get("floor_area_ratio_pct")
    rules = load_siting_rules(p.get("siting_rules_path"))

    all_axes = axis_options(site.geom)
    axis_names = tuple(p.get("axes", SWEEP_AXIS_NAMES))
    depths = tuple(float(d) for d in p.get("block_depths_m", SWEEP_BLOCK_DEPTH_M))
    tiers = tuple(p.get("road_tiers", SWEEP_ROAD_TIERS))
    strategy_ids = tuple(p.get("strategy_ids", [s.id for s in rules.strategies]))

    notes: list[str] = []
    if context is not None and context.anchors:
        notes.append(
            f"Context 提供 {len(context.anchors)} 個既有紋理錨點，"
            "但本版切分**未**以其為硬約束（ticket 07 補）"
        )

    rejections: dict[str, int] = {}
    layouts: list[Layout] = []
    seen: dict[tuple, str] = {}
    seen_layout: dict[tuple, str] = {}
    duplicate_of: dict[str, list[str]] = {}
    combos = 0

    for axis_name, depth, tier, sid in itertools.product(axis_names, depths, tiers, strategy_ids):
        combos += 1
        tier_name, widths = tier
        if axis_name not in all_axes:
            _bump(rejections, f"未知的切分方向檔位：{axis_name}")
            continue
        axis_deg = round(all_axes[axis_name], 4)
        # 正方形／已軸對齊基地會讓「長軸」與「正南北」重合，產出一模一樣的方案。
        # 去重並記入淘汰統計，不靜靜地送出兩份相同候選——那會虛報候選集差異度，
        # 而差異度正是 ticket 09 要警示的東西。
        key = (axis_deg, depth, tier_name, sid)
        if key in seen:
            _bump(rejections, f"軸向重複（{axis_name} 與 {seen[key]} 同為 {axis_deg:g}°）")
            continue
        seen[key] = axis_name

        out = _build_one(
            site,
            context,
            rules,
            axis_name=axis_name,
            axis_deg=all_axes[axis_name],
            block_depth_m=depth,
            tier_name=tier_name,
            road_widths=tuple(float(w) for w in widths),
            strategy=rules.strategy(sid),
            target_zone=target_zone,
            substitute_land_ratio=substitute_land_ratio,
            building_coverage_pct=building_coverage_pct,
            floor_area_ratio_pct=floor_area_ratio_pct,
        )
        if isinstance(out, str):
            _bump(rejections, out)
            continue
        parcels, prm = out
        # 不同參數組合可能產出**完全相同**的配置：300×200 基地在街廓目標深度 45 與 60
        # 之下，遞迴的停止條件在同一層生效，切出來的街廓一模一樣。
        # 送出重複候選會虛報候選集規模，也會讓 ticket 09 的差異度警示失真
        # （平均差異度被一堆零差異的配對稀釋）。依幾何簽章去重並記入淘汰統計。
        sig = tuple(sorted((pp.use, pp.geom.wkt) for pp in parcels))
        if sig in seen_layout:
            # ★ 訊息必須是**固定字串**，不可把「首見於哪組參數」串進去——
            #   那會讓每次淘汰各自成為一個 key，統計碎成一堆 1，
            #   反而看不出「這個條件擋掉了幾組」。細節放 duplicate_of。
            _bump(rejections, "配置與先前候選完全相同（參數不同但幾何一致）")
            duplicate_of.setdefault(seen_layout[sig], []).append(
                f"{prm['切分方向']}/{prm['街廓目標深度_m']:g}m/{prm['道路層級']}/{prm['公設配置策略']}"
            )
            continue
        seen_layout[sig] = (
            f"{prm['切分方向']}/{prm['街廓目標深度_m']:g}m/{prm['道路層級']}/{prm['公設配置策略']}"
        )
        if context is not None and context.anchors:
            prm["錨點狀態"] = (
                f"Context 有 {len(context.anchors)} 個錨點，本方案**未**以其為硬約束"
                "（既有紋理延伸見 ticket 07）"
            )
        layouts.append(
            Layout(layout_id=f"L{len(layouts) + 1:04d}", parcels=tuple(parcels), params=prm)
        )

    if duplicate_of:
        notes.append(
            f"有 {sum(len(v) for v in duplicate_of.values())} 組參數產出與其他組**完全相同**的配置，"
            "已去重；候選集的實際規模小於參數組合數"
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
            + _suggest_params(site, depths, tiers)
        )
    return layouts, report


def _suggest_params(site: Site, depths, tiers) -> str:
    """落空時給**可以直接照做的數字**，不是「請調整參數」這種廢話。

    使用者撞到 68 公尺斷崖時，程式原本只說「短邊小於 2×街廓深度＋路寬」，
    卻沒告訴他該調到多少，CLI 也沒有旗標可調——違反 spec User Story 19
    「調整生成參數而不用改程式」。
    """
    mrr = site.geom.minimum_rotated_rectangle
    cs = list(mrr.exterior.coords)[:-1] if mrr.geom_type == "Polygon" else []
    if len(cs) >= 4:
        edges = sorted(
            math.hypot(cs[(i + 1) % len(cs)][0] - cs[i][0], cs[(i + 1) % len(cs)][1] - cs[i][1])
            for i in range(len(cs))
        )
        short = edges[0]
    else:
        bb = site.geom.bounds
        short = min(bb[2] - bb[0], bb[3] - bb[1])
    min_rw = min(min(float(w) for w in widths) for _n, widths in tiers) if tiers else 8.0
    max_depth = (short - min_rw) / 2.0
    ok = [d for d in depths if d <= max_depth]
    if ok:
        return (
            f"本基地最小外接矩形短邊 {short:.1f} m。現有深度檔位 {sorted(depths)} 中"
            f" {sorted(ok)} 理論上切得動，落空另有他因（見上方淘汰統計）。"
        )
    sug = max(5.0, max_depth)
    return (
        f"本基地最小外接矩形短邊 {short:.1f} m、最小路寬 {min_rw:g} m，"
        f"因此**街廓目標深度須 ≤ {max_depth:.0f} m** 才切得出橫向道路；"
        f"目前檔位 {sorted(depths)} 全部太深。\n"
        f"    直接照做：CLI 加 --block-depths {sug:.0f}，"
        f"或 API 傳 params={{'block_depths_m': [{sug:.0f}]}}。"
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
    "GENERATOR_VERSION",
    "SWEEP_AXIS_NAMES",
    "SWEEP_BLOCK_DEPTH_M",
    "SWEEP_ROAD_TIERS",
    "MIN_FRONTAGE_M",
    "cut_piece",
]
