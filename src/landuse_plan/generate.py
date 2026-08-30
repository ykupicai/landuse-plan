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
from .metrics import PUBLIC_FACILITY_USES, UTILITY_FACILITY_USES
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

    def qualified(g: BaseGeometry) -> bool:
        if g.is_empty or g.area < min_area_m2 or not has_min_width(g, min_width_m):
            return False
        return accept is None or accept(_rot(g, ang, origin=origin))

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
        piece, rest = work.intersection(cutter), work.difference(cutter)
        if qualified(piece) and qualified(rest):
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
    public_now = road_pre.area - (0.0 if _is_public(frag_use) else res.offcut_area_m2)
    target_ratio = strategy.target_ratio(target_zone)
    need = target_ratio * site_area - public_now

    def road_frontage_ok(g: BaseGeometry) -> bool:
        return frontage_length(g, probe=probe_pre) >= MIN_FRONTAGE_M

    def eligible(b: BaseGeometry) -> bool:
        """這塊地能不能單獨編定為一宗用地。

        取塊的剩餘零件會被放回候選池，其中可能有細小或細長的碎塊。
        不擋掉的話，下一項公設會把 92 ㎡ 的碎塊當成「整塊放得下」而直接指派成公園
        ——那就是自己產出畸零地（實測踩過）。
        不合格的碎塊留在池子裡不指派，收尾時自動併入道路，面積不會消失。
        """
        return (
            not b.is_empty
            and b.area >= min_area
            and has_min_width(b, min_width)
            and road_frontage_ok(b)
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
            if pl.規則非計算 and pl.use == "公園兼滯洪池":
                滯洪聲明 = (
                    "滯洪設施區位採「鄰既有排水路側」**規則**推定，"
                    "非高程／水理計算結果（本次無 DEM）。"
                    "報告與圖說須載明此為規則非計算。"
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
        road_final, frag_geom = non_block, None
    else:
        frag_geom = unary_union(list(res.offcuts) + absorbed).intersection(non_block)
        road_final = non_block.difference(frag_geom)

    if road_final.is_empty:
        return "收尾後道路用地為空"

    # ── 組裝 parcels
    parcels: list[Parcel] = []
    for use, g in assigned:
        if not g.is_empty and g.area > _AREA_EPS:
            parcels.append(Parcel(use=use, geom=g, area_m2=g.area))
    for blk in buildable:
        parcels.append(Parcel(use=target_zone, geom=blk, area_m2=blk.area))
    if frag_geom is not None and not frag_geom.is_empty and frag_geom.area > _AREA_EPS:
        parcels.append(Parcel(use=frag_use, geom=frag_geom, area_m2=frag_geom.area))
    parcels.append(Parcel(use="道路用地", geom=road_final, area_m2=road_final.area))

    if not any(p.use == target_zone for p in parcels):
        return f"無任何可建築{target_zone}（公設吃掉全部街廓）"

    公設面積 = sum(p.area_m2 for p in parcels if _is_public(p.use))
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
        "公設目標比例": round(target_ratio, 6),
        "公設實際比例": round(公設面積 / site_area, 6) if site_area else None,
        "公設超額_m2": round(超額, 2),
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
            "常見成因：基地尺度小於街廓目標深度檔位；基地為狹長或凹形使切分落空。"
        )
    return layouts, report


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
