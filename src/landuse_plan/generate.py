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
from shapely.ops import linemerge, nearest_points, substring, unary_union

from .geom_hygiene import clean_blocks, has_min_width, parts_of, sorted_parts_list
from .metrics import PARK_GREEN_USES, PUBLIC_FACILITY_USES, UTILITY_FACILITY_USES
from .seams import Context, Frontage, Layout, Parcel, Site, SiteReading
from .siting import (
    ROAD_ORIENTATIONS,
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
    angle_between_deg,
    axis_pad,
    deviation_from,
    dominant_boundary_bearing,
    grid_share,
    weighted_grid_deviation,
    block_depth_and_width,
    block_long_axis_bearing,
    build_road_network,
    cardinal_share,
    clip_line_component,
    deviation_from_cardinal,
    frontage_length,
    inward_normal_math_deg,
    local_parallel_deviation,
    road_probe,
    weighted_cardinal_deviation,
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
# 「分支」的角色前綴。★ 交叉性護欄只認**自主軸分支的次要道路**：
#   第二處出入口的連接段與隔離道路也編為「次要道路」，但它們不是格網的分支。
#   用 `tier == "次要道路"` 判會被它們滿足——實測 L 形基地因此放行了一個
#   只有 2 塊街廓、最大塊 4.61 公頃的退化配置（06R 抓到的同一種無聲退化，
#   由 06R3 新增的連接段重新製造出來）。
_RIB_ROLE_PREFIX = "自主軸分支之次要道路"

# 交付的街廓面積上限（倍數，相對街廓目標面積）。超過即淘汰——一塊 4.6 公頃的
# 「街廓」不是街廓，是還沒劃設的整片土地。★ 門檻與 `test_街廓面積區間必須一併
# 回報_平均數會藏起未切分的大塊` 的 30,000 ㎡ 對齊（2 × 最大檔位 15,000）。
_MAX_BLOCK_MULTIPLE = 2.0


def _has_rib(axes) -> bool:
    """路網是否真的有**分支**（不含連接段與隔離道路）。"""
    return any(
        a.tier == "次要道路" and a.role.startswith(_RIB_ROLE_PREFIX) for a in axes
    )


ROAD_FORMS: tuple[str, ...] = ("單一脊線", "環路")

# 鄰里公園位置。
PARK_POSITIONS: tuple[str, ...] = ("鄰既有社區", "中央")

# 滯洪型式。★ 使用者 2026-09-02：「彈性選項，但本案因為被要求公園綠地面積比例達
#   15%，考量完整性故與公園合併至於正中間」。兩者都出，讓使用者挑。
#   ★ 合併後編為「公園兼滯洪池」才**全額計入三十六點**，依據是《都市計畫公共設施
#     用地多目標使用辦法》§3③，而該款**只允許地下式**（另須開挖 ≤50%、覆土 ≥2 m
#     且經計畫書敘明）。產線分辨不出地上／地下 → **列人工確認**。
DETENTION_FORMS: tuple[str, ...] = ("獨立", "與公園合併")

# 路口截角的判定面取哪幾個道路層級。★ 寫成常數並由測試守住，不是散在程式裡的
# 字面量——服務道路端的小轉角不是路口，用「全部道路面」判定時格網裡幾乎每個
# 街廓角都算路口（實測 12~20 處，實案只有 5 條）。
_JUNCTION_TIERS: tuple[str, ...] = ("主要道路", "次要道路")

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
            out_p, out_r = _rot(piece, ang, origin=origin), _rot(rest, ang, origin=origin)
            # ★ 取塊結果必須是**有效**幾何。被截角過的街廓（非矩形）在角隅取法下，
            #   差集會在截角斜邊上留下自交的剩餘塊；它面積正確、通過寬度與臨路檢查，
            #   卻讓收尾的 `unary_union` 丟 `TopologyException`（06R3 接臺南參數後
            #   於偏斜 19° 基地實測：角隅+／角隅- 共 4 塊自交）。
            #   修法：先 `make_valid`，面積不變才收；變了就換下一種取法——
            #   不是吞掉例外，也不放寬面積閉合。
            ok = True
            fixed = []
            for g in (out_p, out_r):
                if not g.is_valid:
                    g2 = _polygonal(make_valid(g))
                    if abs(g2.area - g.area) > _AREA_EPS:
                        ok = False
                        break
                    g = g2
                fixed.append(g)
            if ok:
                return fixed[0], fixed[1], name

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
    # 義務側改以**道路**達成隔離的那幾段弧線（其餘以綠地達成）。
    # ★ 二十六點原文是「應設置隔離綠地**或退縮建築**」——一條 10 公尺道路本身即令
    #   建築退開 10 公尺，故道路可作為隔離手段。通過審議之實案實測：農業介面
    #   904.8 m 的內側是綠地 57%／**道路 26%**／公園 15%／**住宅區 0%**。
    road_arcs: tuple[LineString, ...]
    green_fraction: float
    # 義務側的**邊界弧線**。★ 06R2 需要它來構造收邊道路：收邊道路是這些弧線向內
    #   偏移（綠帶寬度 ＋ 收邊排深度）的**偏移曲線**，不是綠帶多邊形 buffer 的外環
    #   ——後者帶端帽（cap），端帽是半圓，與綠帶垂直，會讓「平行偏差」量到 87°。
    arcs: tuple[LineString, ...]
    area_m2: float
    obliged_length_m: float
    min_inward_width_m: float | None
    uncovered_samples: int
    total_samples: int
    basis: str
    notes: tuple[str, ...]


def build_greenbelt(
    site_geom: BaseGeometry, reading: SiteReading | None, rules: PlacementRules,
    *, green_fraction: float = 1.0,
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
            parts=(), road_arcs=(), green_fraction=1.0, arcs=(), area_m2=0.0,
            obliged_length_m=0.0, min_inward_width_m=None,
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
            parts=(), road_arcs=(), green_fraction=1.0, arcs=(), area_m2=0.0,
            obliged_length_m=sum(f.length_m for f in reading.greenbelt_frontages),
            min_inward_width_m=None, uncovered_samples=0, total_samples=0,
            basis=(
                "⚠ 判讀認定有隔離綠帶義務側，但該介面**缺邊界線幾何**"
                "（`Frontage.boundary` 為 None，可能來自舊版 checkpoint）："
                "本方案未劃設隔離綠帶，二十六點無從滿足。"
            ),
            notes=("⚠ 隔離綠帶義務側缺邊界線幾何，未劃設。請重跑判讀（勿沿用舊 checkpoint）。",),
        )

    # ★★ 隔離手段的比例**受三十六點的有效門檻牽引**，不是固定比例。
    #
    #   綠地／公園計入三十六點分子，**道路不計入**。所以：
    #     缺口大時多用綠地（善化因 Layer 2 要求 15%，實案綠地佔 15.09%）；
    #     缺口已滿時可用道路（省地，且道路照樣計入三十四點的 40%）。
    #   寫成固定比例就等於把某一個計畫區的答案寫死——換一個沒有 15% 加碼的計畫區，
    #   多用道路才是對的。`green_fraction` 由呼叫端依有效門檻算出。
    frac = min(1.0, max(0.0, float(green_fraction)))
    green_lines: list[LineString] = []
    road_lines: list[LineString] = []
    for ln in lines:
        if frac >= 1.0 - 1e-9:
            green_lines.append(ln)
            continue
        if frac <= 1e-9:
            road_lines.append(ln)
            continue
        cut = ln.length * frac
        g = substring(ln, 0.0, cut)
        r = substring(ln, cut, ln.length)
        if g.length >= MIN_FRONTAGE_M:
            green_lines.append(g)
        if r.length >= MIN_FRONTAGE_M:
            road_lines.append(r)
    lines = green_lines
    if not lines:
        # 全段改以道路隔離：綠帶面積為零，但義務仍以道路達成（住宅區不毗鄰介面）。
        return Greenbelt(
            parts=(), arcs=tuple(green_lines), road_arcs=tuple(road_lines),
            green_fraction=frac, area_m2=0.0,
            obliged_length_m=sum(f.length_m for f in reading.greenbelt_frontages),
            min_inward_width_m=None, uncovered_samples=0, total_samples=0,
            basis=(
                f"隔離手段**全段採道路**（綠地比例 {frac:.0%}）：三十六點的有效門檻已由"
                "其他公園綠地滿足，改以 10 公尺道路達成二十六點的隔離"
                "（原文「隔離綠地**或退縮建築**」，一條 10 公尺道路本身即令建築退開）。"
                "★ 道路計入三十四點但**不計入**三十六點分子。"
            ),
            notes=(),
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
        arcs=tuple(lines),
        road_arcs=tuple(road_lines),
        green_fraction=frac,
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


def snap_to_grid(
    site_geom: BaseGeometry, entry: Point, inward_deg: float, base_deg: float = 0.0
) -> tuple[float, str] | None:
    """把出入口的內向法向**就近吸附到基準格網**，並確認該向確實指向基地內。

    `base_deg` 為格網基準方位（`0` ＝ 正向；主導邊界基準時傳主導方向）。
    回 `(格網方向, 依據字串)`；四個方向都不指向基地內時回 None。

    ★ 為什麼要「確認指向基地內」而不是單純取最近者：出入口開在斜邊上時，
      最近的正向可能指到基地外——那條主軸一寸都拉不進去，而 `clip_line_component`
      會回一段長度趨近零的線，症狀是「出入口位置拉不出主要道路」，
      使用者會去調出入口位置，而真正的原因是方位吸附挑錯了邊。
      依序試四個正向、取第一個確實朝內的，比較誠實也比較有用。
    """
    cands = tuple((base_deg + k * 90.0) % 360.0 for k in range(4))
    order = sorted(
        cands,
        key=lambda c: (round(abs(((inward_deg - c + 180.0) % 360.0) - 180.0), 6), c),
    )
    for c in order:
        r = math.radians(c)
        if site_geom.contains(Point(entry.x + math.cos(r) * 0.5, entry.y + math.sin(r) * 0.5)):
            dev = abs(((inward_deg - c + 180.0) % 360.0) - 180.0)
            note = (
                f"主軸取基準格網方向 {c:.2f}°"
                + (f"（{_CARDINAL_NAME[round(c, 6)]}）" if round(c, 6) in _CARDINAL_NAME else "")
                + f"：格網基準 {base_deg:.2f}°、出入口內向法向 {inward_deg:.1f}°，"
                f"就近吸附後轉了 {dev:.1f}°。"
                "依 `公設配置策略.yaml` 作業順序第 3 步的 `方位基準`"
                "（**使用者專業判斷**級）。"
            )
            if c != order[0]:
                note += (
                    f"★ 最近的格網方向 {order[0]:.2f}° 不指向基地內（出入口位於斜邊），"
                    "已改取下一個朝內者。"
                )
            return c, note
    return None


def snap_to_cardinal(
    site_geom: BaseGeometry, entry: Point, inward_deg: float
) -> tuple[float, str] | None:
    """`snap_to_grid(..., base_deg=0.0)` 的薄包裝（正向基準）。"""
    return snap_to_grid(site_geom, entry, inward_deg, 0.0)


_CARDINAL_NAME = {0.0: "正東", 90.0: "正北", 180.0: "正西", 270.0: "正南"}


@dataclass(frozen=True)
class Apron:
    """綠帶收邊排：緊鄰隔離綠帶、**順界線走**的那一排。

    `grid_zone` 是扣掉收邊排之後的正向格網區；`collectors` 是平行於綠帶內緣的
    收邊道路（層級為服務道路——它刻意**不算**主要或次要道路，因為驗收條件
    「主要與次要道路落在正向 ±2°」只涵蓋那兩層，把一條順界線的斜路塞進去
    會讓那個比例失真）。
    """

    grid_zone: BaseGeometry
    collectors: tuple[LineString, ...]
    depth_m: float | None
    basis: str
    degraded: bool = False


def offset_inward(
    arc: LineString, dist: float, core: BaseGeometry
) -> list[LineString]:
    """把義務側弧線向**基地內側**偏移 `dist`，回裁進 `core` 的線段。

    ★ 用偏移曲線而不是 `多邊形.buffer(d).exterior`：後者帶**端帽**，端帽是半圓，
      與綠帶垂直。實測（合成基地）：拿 buffer 外環當收邊道路，與綠帶的局部平行
      偏差平均 38.6°、最大 87.2°——「順界線」完全沒有成立，而參數欄還是照樣印得出
      一個數字。偏移曲線沒有端帽。

    ★ 哪一側是內側**不猜**：兩側都算，取中點落在 `core` 內的那一條。
      偏移曲線的正負向取決於線的走向，而弧線的走向來自判讀的取樣順序——
      那不是可以假設的東西（同 ticket 04b 的教訓：`box()` 的環是逆時針、
      部分 shp 是順時針）。
    """
    out: list[LineString] = []
    for sgn in (1.0, -1.0):
        try:
            cur = arc.offset_curve(sgn * dist, join_style=1)
        except Exception:  # noqa: BLE001 — 自交等退化情形視為此側不可用
            continue
        segs = parts_of_lines(cur)
        if not segs:
            continue
        mid = max(segs, key=lambda g: g.length).interpolate(0.5, normalized=True)
        if not core.buffer(1.0).contains(mid):
            continue
        for g in parts_of_lines(cur.intersection(core)):
            if g.length >= MIN_FRONTAGE_M:
                out.append(g)
        if out:
            return out
    return out


def greenbelt_apron(
    core: BaseGeometry, gb: Greenbelt, block_area: float, rules: PlacementRules
) -> Apron:
    """在綠帶內緣向內偏移一個街廓深度處設一條平行於綠帶的收邊道路。

    深度依 YAML 的 `綠帶收邊排深度階梯` 逐級遞減，取**第一個仍留下可用正向格網區**
    （面積 ≥ 2 倍街廓目標面積）者。

    ★ 為什麼需要階梯：善化案的綠帶義務側佔周長 63.2%，綠帶是繞著基地的一圈，
      收邊排因此也是一圈——深度 99 公尺時正向格網區只剩 12,282 ㎡（core 的 16%），
      格網無事可做。固定深度在這種基地上會直接把正向格網擠掉。
      階梯是確定性的（固定係數、依序取第一個可用），不是搜尋。
    """
    P = rules.params
    w = P.道路層級寬度_m["服務道路"]
    gb_union = unary_union(list(gb.parts)) if gb.parts else Polygon()
    if gb_union.is_empty or not gb.arcs:
        return Apron(
            grid_zone=core, collectors=(), depth_m=None,
            basis="本案無隔離綠帶義務側，無收邊排；全區皆為正向格網。",
        )
    b0 = min(
        max(math.sqrt(block_area * _BLOCK_SHAPE_FACTOR), P.街廓深度下限_m),
        P.街廓深度上限_m,
    )
    tried: list[str] = []
    for f in P.綠帶收邊排深度階梯:
        d = b0 * f
        gz = _polygonal(core.difference(gb_union.buffer(d + w / 2.0)))
        parts = sorted_parts_list(parts_of(gz))
        if not parts:
            tried.append(f"{d:.0f} m→格網區為空")
            continue
        main = max(parts, key=lambda pp: (round(pp.area, 6), round(pp.bounds[0], 6)))
        tried.append(f"{d:.0f} m→格網區 {main.area:,.0f} ㎡")
        if main.area < 2.0 * block_area:
            continue
        if (core.area - main.area) / max(core.area, 1e-9) > P.綠帶收邊排最大佔可配置範圍比:
            tried.append(
                f"{d:.0f} m→收邊排佔 {(core.area - main.area) / core.area:.0%}"
                f" > 上限 {P.綠帶收邊排最大佔可配置範圍比:.0%}"
            )
            continue
        cols: list[LineString] = []
        for arc in gb.arcs:
            cols.extend(offset_inward(arc, P.隔離綠帶寬度_m + d, core))
        if not cols:
            tried.append(f"{d:.0f} m→取不到收邊道路線")
            continue
        return Apron(
            grid_zone=main,
            collectors=tuple(sorted(cols, key=lambda g: (-round(g.length, 6), round(g.bounds[0], 6)))),
            depth_m=round(d, 1),
            basis=(
                f"綠帶收邊排深度 {d:,.1f} m（＝街廓目標深度 {b0:,.1f} m × "
                f"階梯係數 {f:g}）：於綠帶內緣向內偏移該距離設一條**平行於綠帶內緣**的"
                f"收邊道路（{len(cols)} 條，層級服務道路），該排街廓因此夾在綠帶與收邊"
                "道路之間，兩側介面都與界線平行，不會變成楔形。"
                f"依 `公設配置策略.yaml` 作業順序第 5 步的 `混合方位`"
                "（**使用者專業判斷**級，2026-09-01）。"
                f"（階梯嘗試：{'；'.join(tried)}）"
            ),
        )
    return Apron(
        grid_zone=core, collectors=(), depth_m=None,
        basis=(
            "⚠⚠ **收邊排無法成立**：階梯上每一級深度都留不下可用的正向格網區"
            f"（需 ≥ 2×街廓目標面積 ＝ {2 * block_area:,.0f} ㎡）。"
            f"（階梯嘗試：{'；'.join(tried)}）"
            "★ 本方案因此**全區皆為正向格網**，緊鄰綠帶那一排會是楔形、"
            "角落可能出現三角畸零地——這是使用者選定的混合方位收法**未能實現**，"
            "不是它的預期結果。須人工覆核，或改小街廓目標面積、"
            "或以 `--road-orientation 順基地軸` 切回順基地軸配置。"
        ),
        degraded=True,
    )


def _local_bearing_at(line: BaseGeometry, at: Point, *, step_m: float = 3.0) -> float | None:
    """線在最靠近 `at` 之處的局部方位角（`[0, 180)`）。

    ★ 綠帶繞著基地走，整條的「主要方位」對繞圈幾何毫無意義——平行是**局部**性質。
      同 ticket 04b 的教訓（方位不可用法向算術平均）。
    """
    cands = parts_of_lines(line) or [line]
    best = min(cands, key=lambda g: g.distance(at))
    total = best.length
    if total <= 1e-9:
        return None
    ss = best.project(at)
    a = best.interpolate(max(0.0, ss - step_m))
    b = best.interpolate(min(total, ss + step_m))
    dx, dy = b.x - a.x, b.y - a.y
    if math.hypot(dx, dy) < 1e-9:
        return None
    return math.degrees(math.atan2(dy, dx)) % 180.0


def parts_of_lines(geom: BaseGeometry) -> list[LineString]:
    """把線幾何攤成 LineString 清單（丟掉點與面殘渣）。"""
    if geom is None or geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    out: list[LineString] = []
    for g in getattr(geom, "geoms", ()):
        out.extend(parts_of_lines(g))
    return out


def _plan_axes_spine(
    core: BaseGeometry, entry: Point, axis_deg: float, block_area: float,
    rules: PlacementRules, *, apron: Apron, orientation: str,
) -> AxisPlan | str:
    """單一脊線：主軸自出入口進入，次要分支垂直於它，必要時加服務道路。

    ★ 層級由**角色**決定：主軸是「自出入口進入的那一條」，不是「切得最早的那一刀」。
      初版按遞迴深度給寬度，第一刀最寬而第一刀是橫貫基地的最長一刀，
      結果寬 ≥20 m 者只佔道路面積 0.1%——層級實際上沒有形成。

    ★ 06R2：`axis_deg` 在 `正向` 基準下是**吸附後的正向**（0/90/180/270），
      因此工作座標系的 +X 與 +Y 都是正向，主軸、次要分支、平行服務道路
      全部落在正向上。`順基地軸` 基準下它是出入口的內向法向（06R 的行為）。

    ★ 三種軸線的裁切範圍**刻意不同**：
      主軸與次要分支裁到 `core`（主軸要接得到出入口、分支要把收邊排也切開），
      **平行服務道路只裁到 `apron.grid_zone`**——它們若延進收邊排，
      就會與順界線的收邊道路夾出一片一片的細長楔形，那正是混合方位要避免的東西。
    """
    P = rules.params
    tiers = P.道路層級寬度_m
    pad = axis_pad()
    to_work, to_world = work_frame(entry, axis_deg)
    core_w = to_work(core)
    if core_w.is_empty:
        return "可配置範圍為空（隔離綠帶扣除後無剩餘）"
    grid_w = to_work(apron.grid_zone)
    minx, miny, maxx, maxy = core_w.bounds

    spine_full = LineString([(minx - pad, 0.0), (maxx + pad, 0.0)])
    spine = clip_line_component(spine_full, core_w, Point(0.0, 0.0))
    if spine is None or spine.length < MIN_SPINE_LEN_M:
        got = 0.0 if spine is None else spine.length
        # ★ 原本把非正向的情形一律印成「順基地軸」——06R3 新增 `主導邊界` 之後，
        #   主導邊界基準的失效訊息會**指名另一個基準**，使用者照它去調就調錯地方。
        #   換維度時，寫死列舉的訊息不會報錯，只會開始說謊。
        base = (
            f"（方位基準 {orientation}，主軸 {axis_deg:g}°"
            + ("，沿出入口內向法向" if orientation == "順基地軸" else "")
            + "）"
        )
        if orientation == "正向":
            return (
                f"正向主軸拉不進基地{base}：自出入口沿正向的主軸在可配置範圍內只有 "
                f"{got:,.0f} m < {MIN_SPINE_LEN_M:g} m。"
                "★ 這是**換方位基準製造的新失效路徑**，與「出入口位置拉不出主要道路」"
                "不是同一件事：出入口位置可能沒問題，是正向在這個基地形狀上切不進去。"
                "可照做的調整：換 `--entry-positions`，或 "
                "`--road-orientation 順基地軸` 切回順基地軸"
            )
        return (
            f"出入口位置拉不出主要道路{base}：主軸在可配置範圍內只有 "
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
    # 平行服務道路的佈設範圍是**正向格網區**，不是整個 core。
    if grid_w.is_empty:
        gminx, gminy, gmaxx, gmaxy = minx, miny, maxx, maxy
    else:
        gminx, gminy, gmaxx, gmaxy = grid_w.bounds
    depth_pos, depth_neg = max(0.0, gmaxy), max(0.0, -gminy)
    span_x = maxx - minx  # 次要分支要覆蓋整個 core（含收邊排）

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
                LineString([(gminx - pad, y), (gmaxx + pad, y)]),
                grid_w if not grid_w.is_empty else core_w,
                Point((gminx + gmaxx) / 2.0, y),
            )
            if ln is None or ln.length < MIN_FRONTAGE_M:
                continue
            axes.append(
                Axis(
                    line=to_world(ln), width_m=tiers["服務道路"], tier="服務道路",
                    role=f"與主軸平行之服務道路（距主軸 {abs(y):,.0f} m，僅佈於正向格網區）",
                )
            )
    # ★ 次要分支的間距要用**它們實際切過的那個區域**的深度反推，不是正向格網區的。
    #
    #   分支裁到 `core`（含收邊排），而收邊排可能遠深於格網區。拿格網區的深度算，
    #   格網區被收邊排擠成薄片時 `b_ref` 就變得很小、間距 `a` 反而變得很大
    #   → 分支條數不足 → **收邊排裡出現一整片沒被切開的地**。
    #   實測（L 形基地、正向）：拿格網區算會交付一塊 46,142 ㎡（4.6 公頃）的「街廓」，
    #   而 params 的平均值看起來還在合理區間裡——同一種「平均數把大塊藏起來」的錯誤。
    core_depth = max(0.0, maxy) + max(0.0, -miny)
    core_rows = max(1, math.ceil(core_depth / P.街廓深度上限_m))
    b_ref = core_depth / core_rows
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
        # ★ 分支至少要跨過一個**最小街廓深度**才算分支。
        #   原門檻是 `MIN_FRONTAGE_M`（8 m）：一條 8 公尺的短樁分支什麼都沒切開，
        #   卻同時滿足「交叉性」與「有次要道路」兩道護欄。
        #   實測（L 形基地、正向、15,000 ㎡ 檔）：因此放行了一個只有 **2 塊**街廓、
        #   最大塊 **46,058 ㎡（4.6 公頃）**、道路率 **4.8%** 的退化配置。
        if ln is None or ln.length < P.街廓深度下限_m:
            continue
        n_rib += 1
        axes.append(
            Axis(
                line=to_world(ln), width_m=tiers["次要道路"], tier="次要道路",
                role=f"自主軸分支之次要道路 {i}/{m - 1}",
            )
        )
    axes.extend(_collector_axes(apron, tiers))
    orientations = 1 + (1 if n_rib else 0)
    return AxisPlan(
        axes=tuple(axes),
        orientations=orientations,
        detail={
            "主軸方位角_度": round(axis_deg % 180.0, 4),
            "主軸長度_m": round(L, 1),
            "可配置範圍_沿主軸長度_m": round(span_x, 1),
            "正向格網區_兩側深度_m": [round(depth_pos, 1), round(depth_neg, 1)],
            "街廓列數": rows,
            "街廓參考深度_m": round(b_ref, 1),
            "次要道路間距_m": round(a, 1),
            "次要道路條數": n_rib,
            "收邊道路條數": len(apron.collectors),
        },
    )


def _plan_axes_loop(
    core: BaseGeometry, entry: Point, axis_deg: float, block_area: float,
    rules: PlacementRules, *, apron: Apron, orientation: str,
) -> AxisPlan | str:
    """環路：主要道路自出入口進入後成環。

    ★ 06R2：`正向` 基準下環路改為**軸對齊矩形環**（四邊全部正向），
      內嵌於正向格網區；`順基地軸` 基準維持 06R 的作法（沿可配置範圍內縮的
      等距曲線，四周順基地形狀）。

      為什麼不沿用等距曲線再「轉正」：等距曲線的方位隨基地界線變化，
      沒有任何一段是正向的。要正向就得換構造，不是調參數——這與整票的
      「換基準不是加參數」是同一件事。
    """
    P = rules.params
    tiers = P.道路層級寬度_m
    pad = axis_pad()
    b = min(
        max(math.sqrt(block_area * _BLOCK_SHAPE_FACTOR), P.街廓深度下限_m),
        P.街廓深度上限_m,
    )
    zone = apron.grid_zone if not apron.grid_zone.is_empty else core

    if orientation == "正向":
        return _plan_axes_loop_cardinal(
            core, entry, axis_deg, block_area, rules, apron=apron, zone=zone, b=b
        )

    inner = _polygonal(zone.buffer(-b))
    parts = sorted_parts_list(parts_of(inner))
    if not parts:
        return (
            f"可配置範圍內縮 {b:,.0f} m 後為空，無法形成環路"
            "（基地尺度相對街廓目標面積過小；改用單一脊線或較小的街廓目標面積）"
        )
    inner_main = max(parts, key=lambda pp: (round(pp.area, 6), round(pp.bounds[0], 6)))
    if inner_main.area < block_area * 0.25:
        return (
            f"環路內圈僅 {inner_main.area:,.0f} ㎡（< 街廓目標面積的 1/4），"
            "環路成形但內圈容不下集中公設"
        )
    ring = inner_main.exterior.simplify(_LOOP_SIMPLIFY_M, preserve_topology=True)
    if not ring.within(core.buffer(0.5)):
        ring = inner_main.exterior

    conn = _entry_connector(core, entry, axis_deg, ring)
    if isinstance(conn, str):
        return conn

    axes: list[Axis] = [
        Axis(line=conn, width_m=tiers["主要道路"], tier="主要道路",
             role=f"自出入口進入之連接段（長 {conn.length:,.0f} m）"),
        Axis(line=LineString(ring.coords), width_m=tiers["主要道路"], tier="主要道路",
             role=f"環路主線（環長 {ring.length:,.0f} m，內縮 {b:,.0f} m）"),
    ]
    core_outer = max(sorted_parts_list(parts_of(core)), key=lambda pp: round(pp.area, 6))
    band_mid_len = (ring.length + core_outer.exterior.length) / 2.0
    a = min(max(block_area / max(b, 1e-6), P.街廓深度下限_m), 400.0)
    m = max(2, round(band_mid_len / a))
    n_rad = 0
    for i in range(m):
        sp = ring.interpolate(i / m, normalized=True)
        ang = inward_normal_math_deg(inner_main, sp)
        if ang is None:
            continue
        out = math.radians(ang + 180.0)
        ln = clip_line_component(
            LineString([
                (sp.x - math.cos(out) * 2.0, sp.y - math.sin(out) * 2.0),
                (sp.x + math.cos(out) * (b + pad), sp.y + math.sin(out) * (b + pad)),
            ]),
            core, sp,
        )
        if ln is None or ln.length < MIN_FRONTAGE_M:
            continue
        n_rad += 1
        axes.append(
            Axis(line=ln, width_m=tiers["次要道路"], tier="次要道路",
                 role=f"外圈放射次要道路 {i + 1}/{m}")
        )
    axes.extend(_collector_axes(apron, tiers))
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
            "收邊道路條數": len(apron.collectors),
        },
    )


def _plan_axes_loop_cardinal(
    core: BaseGeometry, entry: Point, axis_deg: float, block_area: float,
    rules: PlacementRules, *, apron: Apron, zone: BaseGeometry, b: float,
) -> AxisPlan | str:
    """正向矩形環：於正向格網區內嵌一個**軸對齊**矩形環，四邊全部正向。

    內縮量依 `綠帶收邊排深度階梯` 的同一組係數**由小到大**試（內縮越大矩形越小、
    越容易整個落在格網區內），取第一個可用者。確定性：固定係數、依序取。
    """
    P = rules.params
    tiers = P.道路層級寬度_m
    to_work, to_world = work_frame(entry, axis_deg)
    zone_w = to_work(zone)
    if zone_w.is_empty:
        return "正向格網區為空，無法形成正向矩形環"
    zminx, zminy, zmaxx, zmaxy = zone_w.bounds
    tried: list[str] = []
    for f in sorted(P.綠帶收邊排深度階梯):
        # 係數由小到大 → 內縮量由大到小：矩形越小越容易整個落在格網區內。
        inset = b / f
        rx0, ry0 = zminx + inset, zminy + inset
        rx1, ry1 = zmaxx - inset, zmaxy - inset
        if rx1 - rx0 < MIN_FRONTAGE_M or ry1 - ry0 < MIN_FRONTAGE_M:
            tried.append(f"內縮 {inset:.0f} m→矩形退化")
            continue
        rect = box(rx0, ry0, rx1, ry1)
        if not LineString(rect.exterior.coords).within(zone_w.buffer(0.5)):
            tried.append(f"內縮 {inset:.0f} m→矩形環不在格網區內")
            continue
        if rect.area < block_area * 0.25:
            tried.append(f"內縮 {inset:.0f} m→內圈 {rect.area:,.0f} ㎡ 過小")
            continue
        ring_w = LineString(rect.exterior.coords)
        ring = to_world(ring_w)
        conn = _entry_connector(core, entry, axis_deg, ring)
        if isinstance(conn, str):
            tried.append(f"內縮 {inset:.0f} m→{conn[:24]}")
            continue
        axes: list[Axis] = [
            Axis(line=conn, width_m=tiers["主要道路"], tier="主要道路",
                 role=f"自出入口沿正向進入之連接段（長 {conn.length:,.0f} m）"),
            Axis(line=ring, width_m=tiers["主要道路"], tier="主要道路",
                 role=f"**正向矩形環**主線（環長 {ring.length:,.0f} m，內縮 {inset:,.0f} m）"),
        ]
        # 外圈放射道路改為**正向**：矩形四邊各沿其法向（也是正向）向外延伸
        a = min(max(block_area / max(inset, 1e-6), P.街廓深度下限_m), 400.0)
        n_rad = 0
        edges = (
            ("x", rx0, rx1, ry0, -1.0, "下"), ("x", rx0, rx1, ry1, 1.0, "上"),
            ("y", ry0, ry1, rx0, -1.0, "左"), ("y", ry0, ry1, rx1, 1.0, "右"),
        )
        for kind, lo, hi, fixed, sign, name in edges:
            span = hi - lo
            k = max(1, round(span / a))
            for i in range(1, k):
                t = lo + span * i / k
                if kind == "x":
                    ln_w = LineString([(t, fixed - sign * 2.0),
                                       (t, fixed + sign * (b + axis_pad()))])
                    near = Point(t, fixed)
                else:
                    ln_w = LineString([(fixed - sign * 2.0, t),
                                       (fixed + sign * (b + axis_pad()), t)])
                    near = Point(fixed, t)
                ln = clip_line_component(to_world(ln_w), core, to_world(near))
                if ln is None or ln.length < MIN_FRONTAGE_M:
                    continue
                n_rad += 1
                axes.append(
                    Axis(line=ln, width_m=tiers["次要道路"], tier="次要道路",
                         role=f"正向外圈次要道路（{name}邊 {i}/{k - 1}）")
                )
        axes.extend(_collector_axes(apron, tiers))
        return AxisPlan(
            axes=tuple(axes),
            orientations=2,
            detail={
                "主軸方位角_度": round(axis_deg % 180.0, 4),
                "環型式": "正向矩形環",
                "環線長度_m": round(ring.length, 1),
                "矩形內縮_m": round(inset, 1),
                "內圈面積_m2": round(rect.area, 1),
                "連接段長度_m": round(conn.length, 1),
                "正向外圈次要道路條數": n_rad,
                "外圈間距_m": round(a, 1),
                "收邊道路條數": len(apron.collectors),
                "內縮階梯嘗試": tried,
            },
        )
    return (
        "正向矩形環嵌不進正向格網區（不規則基地上軸對齊矩形難以內嵌）："
        f"（{'；'.join(tried) if tried else '無可試內縮量'}）。"
        "★ 這是**正向基準製造的新失效路徑**，與「內縮後為空」不是同一件事："
        "順基地軸的等距曲線環在同一個基地上可能成立。"
        "可照做的調整：`--road-forms 單一脊線` 只跑袋狀路網，"
        "或 `--road-orientation 順基地軸` 切回"
    )


def _entry_connector(
    core: BaseGeometry, entry: Point, axis_deg: float, ring: BaseGeometry
) -> LineString | str:
    """自出入口沿 `axis_deg` 進入，至首次與環線相交處為止。"""
    r = math.radians(axis_deg)
    diag = math.hypot(core.bounds[2] - core.bounds[0], core.bounds[3] - core.bounds[1])
    ray = LineString(
        [(entry.x, entry.y), (entry.x + math.cos(r) * diag, entry.y + math.sin(r) * diag)]
    )
    seg = clip_line_component(ray, core, entry)
    if seg is None or seg.length < MIN_ENTRANCE_M:
        return "出入口沿該方位進不了可配置範圍，環路無法連接"
    hit = seg.intersection(ring)
    if hit.is_empty:
        return "出入口至環路的連接線未觸及環線：改用單一脊線或較小的街廓目標面積"
    pts = [
        g for g in ([hit] if isinstance(hit, Point) else getattr(hit, "geoms", ()))
        if isinstance(g, Point)
    ]
    if not pts:
        pts = [Point(hit.centroid)]
    d_hit = min(seg.project(pt) for pt in pts)
    return substring(seg, 0.0, max(d_hit, MIN_ENTRANCE_M))


def _collector_axes(apron: Apron, tiers: dict[str, float]) -> list[Axis]:
    return [
        Axis(
            line=col, width_m=tiers["服務道路"], tier="服務道路",
            role=(
                f"沿隔離綠帶之收邊道路 {i}/{len(apron.collectors)}"
                f"（**順界線，非正向**；距綠帶內緣 {apron.depth_m:,.1f} m）"
            ),
        )
        for i, col in enumerate(apron.collectors, 1)
    ]


# ---------------------------------------------------------------- 單一候選


def _is_public(use: str) -> bool:
    return use in PUBLIC_FACILITY_USES or use in UTILITY_FACILITY_USES


def split_entrance_segments(
    lengths: Sequence[float], *, min_m: float = MIN_ENTRANCE_M
) -> tuple[list[float], list[float]]:
    """把「道路面與臨路段的接觸段長度」分成**出入口**與**零星接觸段**。

    回 `(出入口段, 零星段)`，兩者皆已排序、四捨五入到 0.1 m，且**互斥、聯集為全部**。

    ★ 為什麼獨立成函式：這條分類規則是「出入口 2 處」這個驗收條件的**全部**依據。
      `road_probe` 外脹之後，沿臨路段的道路面會蹭出 1~2 公尺的零星接觸
      （實測善化案 [1.4, 1.9, 16.1, 21.9]）。把它們算成出入口，「兩處」就對
      **任何**實作都成立——永真的驗收條件等於沒有驗收條件。
      ★★ 而合成基地上不一定生得出零星段，於是「分類是否正確」在整合測試上
      **零鑑別力**（突變檢查實測 GREEN）。抽成純函式才釘得住。
    """
    大 = sorted(round(float(x), 1) for x in lengths if float(x) >= min_m)
    小 = sorted(round(float(x), 1) for x in lengths if float(x) < min_m)
    return 大, 小


def chamfer_corners(
    block: Polygon, road: BaseGeometry, size_m: float, *, tol_m: float = 0.6,
    size_fn=None, notes: list | None = None,
) -> tuple[Polygon, list[Polygon]]:
    """把街廓落在**路口**的角切掉，回 `(截角後街廓, 切下的三角形)`。

    腰長：給 `size_fn(prev, here, nxt) -> (腰長 | None, 說明)` 時**逐角查**
    （生成器傳入《臺南市建築管理自治條例》附表的查表函式），否則用固定 `size_m`。
    `notes` 不為 None 時，每一個判為路口的角都附一筆查表說明（含免截者）。

    ★ 「在路口」的判定：該頂點的兩條相鄰邊**都**貼著道路面（各取邊中點附近試探）。
      只看頂點貼不貼道路不夠——街廓沿路的每一個折點都貼著道路，那樣會把整條沿街
      邊界削成鋸齒。要求**兩邊都臨路**才是路口的角。

    ★ 切下的三角形**一律回傳**，由呼叫端併入相鄰用地（道路最後推導時自動落進道路）。
      丟掉會讓分區面積總和短少，而 `AreaClosureError` 正是抓這件事——
      修法是別弄丟，不是放寬容差。
    """
    cut: list[Polygon] = []
    if block is None or block.is_empty or block.geom_type != "Polygon":
        return block, cut
    if size_fn is None and size_m <= 0:
        return block, cut
    if road is None or road.is_empty:
        return block, cut
    probe = road.buffer(tol_m)
    cs = list(block.exterior.coords)[:-1]
    n = len(cs)
    if n < 4:
        return block, cut

    def _edge_on_road(a, b) -> bool:
        seg = LineString([a, b])
        if seg.length < 1e-9:
            return False
        return all(
            probe.contains(seg.interpolate(t, normalized=True)) for t in (0.25, 0.5, 0.75)
        )

    out: list[tuple[float, float]] = []
    for i in range(n):
        prev, here, nxt = cs[(i - 1) % n], cs[i], cs[(i + 1) % n]
        d0 = math.hypot(here[0] - prev[0], here[1] - prev[1])
        d1 = math.hypot(nxt[0] - here[0], nxt[1] - here[1])
        sz = size_m
        if _edge_on_road(prev, here) and _edge_on_road(here, nxt):
            if size_fn is not None:
                sz, why = size_fn(prev, here, nxt)
                if notes is not None:
                    notes.append(why)
            if sz is not None and sz > 0 and d0 > 2.0 * sz and d1 > 2.0 * sz:
                out.append((here[0] + (prev[0] - here[0]) * sz / d0,
                            here[1] + (prev[1] - here[1]) * sz / d0))
                out.append((here[0] + (nxt[0] - here[0]) * sz / d1,
                            here[1] + (nxt[1] - here[1]) * sz / d1))
                continue
        out.append(here)
    if len(out) == n:
        return block, cut
    new = make_valid(Polygon(out))
    if new.geom_type != "Polygon" or new.is_empty or not new.within(block.buffer(1e-6)):
        return block, cut
    lost = _polygonal(block.difference(new))
    cut = [g for g in sorted_parts_list(parts_of(lost)) if g.area > _AREA_EPS]
    return new, cut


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
    road_orientation: str,
    detention_form: str,
    target_zone: str,
    eff_park_green_ratio: float | None,
    eff_public_ratio: float | None,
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

    # ── 有效門檻：Layer 1／Layer 2 取嚴後的值，由呼叫端（pipeline）餵入。
    #
    # ★ 生成器**不載入判準**（那是 `rules.py` 的事，且 `evaluate()` 要維持純函數），
    #   但生成目標必須瞄準**有效**門檻——否則善化案會照全國的 10% 生成，
    #   12 個候選全部不過 Layer 2 的 15%，而三個比例照樣算得出來、不會報錯。
    #   缺值時退回 YAML 的全國值並留痕（不得靜默沿用）。
    eff_pg = P.公園綠地目標比例 if eff_park_green_ratio is None else float(eff_park_green_ratio)
    eff_pub = None if eff_public_ratio is None else float(eff_public_ratio)
    門檻來源 = (
        "有效門檻由判準層（Layer 1／Layer 2 取嚴）餵入"
        if eff_park_green_ratio is not None
        else "★ 未收到有效門檻，退回 `公設配置策略.yaml` 的全國值——"
             "若該計畫區有 Layer 2 加碼，生成目標會低於實際門檻"
    )

    # ── ② 隔離手段的比例：**受三十六點的有效門檻牽引**（B-2 的張力）
    #
    # 綠地／公園計入三十六點分子，**道路不計入**。缺口大時多用綠地、缺口已滿時
    # 可用道路（省地，且道路照樣計入三十四點）。寫成固定比例就等於把某一個計畫區
    # 的答案寫死——換一個沒有 15% 加碼的計畫區，多用道路才是對的。
    obliged_len = (
        sum(f.length_m for f in reading.greenbelt_frontages) if reading is not None else 0.0
    )
    need_pg = (eff_pg + P.餘裕) * site_area
    全用綠地可得 = obliged_len * P.隔離綠帶寬度_m
    green_fraction = 1.0
    if 全用綠地可得 > need_pg > 0.0:
        green_fraction = need_pg / 全用綠地可得
    隔離依據 = (
        f"三十六點有效門檻 {eff_pg:.1%}（＋餘裕 {P.餘裕:.1%}）需公園綠地 "
        f"{need_pg:,.0f} ㎡；義務側 {obliged_len:,.1f} m 全用綠地可得 "
        f"{全用綠地可得:,.0f} ㎡ → **綠地佔義務側 {green_fraction:.0%}**"
        + ("（缺口仍大，全段用綠地，其餘缺口由鄰里公園補）" if green_fraction >= 1.0
           else "（門檻已足，其餘改以 10 公尺道路隔離以省地）")
        + f"。{門檻來源}。"
        "★ 依據：二十六點原文「應設置隔離綠地**或退縮建築**」——一條 10 公尺道路"
        "本身即令建築退開 10 公尺。通過審議之實案實測農業介面內側為"
        "綠地 57%／**道路 26%**／公園 15%／**住宅區 0%**（使用者專業判斷，2026-09-02）。"
    )

    # ── ① 隔離綠帶先扣
    gb = build_greenbelt(site_geom, reading, rules, green_fraction=green_fraction)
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

    # ── ③ 主要道路：方位基準（使用者專業判斷級，2026-09-01）
    if road_orientation not in ROAD_ORIENTATIONS:
        raise ValueError(
            f"未知的道路方位基準 {road_orientation!r}；合法值：{list(ROAD_ORIENTATIONS)}"
        )
    grid_base = 0.0
    grid_detail: dict = {}
    if road_orientation == "主導邊界":
        grid_base, grid_detail = dominant_boundary_bearing(site_geom)
    if road_orientation in ("主導邊界", "正向"):
        snapped = snap_to_grid(site_geom, entry, inward, grid_base)
        if snapped is None:
            return (
                f"出入口（臨路段 {entry_t:.0%} 位置）基準格網的四個方向都不指向基地內"
                "（出入口位於極銳的角隅）：主軸無從進入。"
                f"★ 方位基準（{road_orientation}）製造的新失效路徑，"
                "可換 `--entry-positions` 或切回 `--road-orientation 順基地軸`"
            )
        axis_deg, axis_basis = snapped
        if road_orientation == "主導邊界":
            axis_basis += (
                f"　★ 基準為**主導邊界方向** {grid_base:.2f}°"
                f"（偏離正向 {grid_detail.get('偏離正向_度', 0.0):.2f}°；"
                f"主導群 {grid_detail.get('主導群長度_m', 0.0):,.0f} m，"
                f"佔取樣邊長 {(grid_detail.get('主導群佔取樣邊長') or 0.0):.1%}）。"
                "使用者 2026-09-02 定案：「方位容差要看基地形狀，"
                "我審議通過的道路多與基地邊界平行」。"
            )
    else:
        axis_deg = inward
        grid_base = inward % 90.0
        axis_basis = (
            f"主軸沿出入口的內向法向 {inward:.1f}°（**方位基準已切回「順基地軸」**，"
            "非使用者 2026-09-02 定案的主導邊界方向）。"
        )

    # ── ⑤ 混合方位：緊鄰綠帶的最後一排順界線走（使用者專業判斷級）
    #    ★ 只在正向基準下設收邊排：順基地軸下路網本來就大致平行界線，
    #      再加一條順界線的收邊道路只是多切一刀。
    # ★ 綠帶收邊排只在**正向**基準下設。
    #
    #   06R2 的收邊排是為了收「硬性正向 vs 斜界線」的楔形；主導邊界基準下路網本身
    #   已對位界線（實案加權偏差 4.61°），楔形大幅減輕，收邊排的代價反而顯著：
    #   06R2 實測它佔基地 **43.5%**（36,754 ㎡）——規模遠大於「一排」。
    #   ★ 這是**量了才決定**的，不是盲目刪：見 PROJECT_STATUS 的前後對照。
    apron = (
        greenbelt_apron(core, gb, block_area, rules)
        if road_orientation == "正向"
        else Apron(
            grid_zone=core, collectors=(), depth_m=None,
            basis=(
                f"方位基準為「{road_orientation}」，不設綠帶收邊排"
                "——路網已對位主導邊界方向，楔形大幅減輕；"
                "而收邊排在 06R2（硬性正向）實測佔基地 43.5%，代價遠大於收益。"
            ),
        )
    )

    if form == "單一脊線":
        plan = _plan_axes_spine(
            core, entry, axis_deg, block_area, rules,
            apron=apron, orientation=road_orientation,
        )
    elif form == "環路":
        plan = _plan_axes_loop(
            core, entry, axis_deg, block_area, rules,
            apron=apron, orientation=road_orientation,
        )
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
    # ★ 以道路達成隔離的那幾段：沿界線向內偏移半個路寬設軸線，
    #   其路帶因此覆蓋界線內側 0~10 公尺 → 住宅區不會直接毗鄰農業介面。
    iso_axes: list[Axis] = []
    iso_w = P.隔離綠帶寬度_m
    for i, arc in enumerate(gb.road_arcs, 1):
        for ln in offset_inward(arc, iso_w / 2.0, core):
            iso_axes.append(
                Axis(
                    line=ln, width_m=iso_w, tier="服務道路",
                    role=(
                        f"沿農業介面之隔離道路 {i}/{len(gb.road_arcs)}"
                        f"（寬 {iso_w:g} m，兼二十六點之隔離手段；**不計入三十六點分子**）"
                    ),
                )
            )
    # ── ⑤ 出入口**兩處**（使用者 2026-09-02：「建議開兩處以利都市防災」）
    #
    # ★★ provenance 是**使用者專業判斷，不是法條**。本規範**不要求**二條獨立聯外
    #   道路（那是**非都市土地**開發審議作業規範總編 §26，`基地判讀規則.yaml`
    #   「聯外道路條數」條已載明）。兩處是對二十五點「消防救災路線」的**實質回應**，
    #   但二十五點本身沒有「兩處」這個數字。**不得寫成法條級。**
    # ★ 實案實測：道路面與臨路段的接觸為 43.5 公尺、**2 段**（19.1 ＋ 24.4）。
    second_axes: list[Axis] = []
    第二出入口 = None
    # ★ 開不出第二處時**要說出來**：「不成立」與「沒有嘗試」在報表上長得一樣。
    #   逐個候選位置記下被否決的原因，任一位置成立就清空。
    第二出入口_否決: list[str] = []
    if P.出入口處數 < 2:
        第二出入口_否決.append(f"YAML `出入口處數` 為 {P.出入口處數}，未要求第二處")
    elif access.line.length <= P.出入口最小間距_m:
        第二出入口_否決.append(
            f"臨路段僅 {access.line.length:,.1f} m，容不下 "
            f"{P.出入口最小間距_m:g} m 的最小間距"
        )
    if P.出入口處數 >= 2 and access.line.length > P.出入口最小間距_m:
        # 取距主出入口最遠、且仍在臨路段上的位置（間距至少 `出入口最小間距_m`）
        t2 = 1.0 - entry_t if abs(1.0 - 2.0 * entry_t) > 1e-6 else 0.15
        for cand in (t2, 1.0 - entry_t, 0.1, 0.9):
            pt = access.line.interpolate(cand, normalized=True)
            if pt.distance(entry) < P.出入口最小間距_m:
                第二出入口_否決.append(
                    f"{cand:.0%} 位置距主出入口僅 {pt.distance(entry):,.1f} m"
                )
                continue
            if core.distance(pt) > 0.5:
                第二出入口_否決.append(f"{cand:.0%} 位置不在可配置範圍邊上")
                continue
            iw = inward_normal_math_deg(site_geom, pt)
            if iw is None:
                第二出入口_否決.append(f"{cand:.0%} 位置量不到內向法向")
                continue
            snapped2 = (
                snap_to_grid(site_geom, pt, iw, grid_base)
                if road_orientation in ("主導邊界", "正向")
                else (iw, "")
            )
            if snapped2 is None:
                第二出入口_否決.append(f"{cand:.0%} 位置吸附不到基準格網")
                continue
            a2 = snapped2[0]
            r2 = math.radians(a2)
            diag = math.hypot(
                core.bounds[2] - core.bounds[0], core.bounds[3] - core.bounds[1]
            )
            ray = LineString(
                [(pt.x, pt.y), (pt.x + math.cos(r2) * diag, pt.y + math.sin(r2) * diag)]
            )
            seg = clip_line_component(ray, core, pt)
            if seg is None or seg.length < MIN_ENTRANCE_M:
                第二出入口_否決.append(
                    f"{cand:.0%} 位置的連接段長度不足 {MIN_ENTRANCE_M:g} m"
                )
                continue
            # 只要接到既有路網即可，不必貫穿：取到**首次觸及**已規劃路網的距離。
            #
            # ★ 不用 `seg.intersection(已規劃)` 取交點——重疊時交集回的是 LineString
            #   而不是 Point，`min()` 會拿到空序列而炸（實測於善化案）。
            #   改用固定步長的定距取樣：確定性、不依賴 GEOS 的交集型別。
            已規劃 = unary_union([a.line.buffer(a.width_m / 2.0) for a in plan.axes])
            dd = None
            步 = 1.0
            n步 = int(seg.length / 步) + 1
            for k in range(n步 + 1):
                t = min(k * 步, seg.length)
                if 已規劃.contains(seg.interpolate(t)):
                    dd = t
                    break
            if dd is not None:
                seg = substring(seg, 0.0, max(dd, MIN_ENTRANCE_M))
            second_axes.append(
                Axis(
                    line=seg, width_m=P.道路層級寬度_m["次要道路"], tier="次要道路",
                    role=(
                        f"第二處出入口之連接段（臨路段 {cand:.0%} 位置，"
                        f"長 {seg.length:,.0f} m；**使用者專業判斷**：都市防災，非法定要求）"
                    ),
                )
            )
            第二出入口 = (cand, pt)
            第二出入口_否決 = []
            break

    if not (iso_axes or second_axes):
        plan = AxisPlan(
            axes=plan.axes,
            orientations=plan.orientations,
            detail={
                **plan.detail,
                "隔離道路條數": 0,
                "第二處出入口": None,
                "第二處出入口_未成立原因": 第二出入口_否決 or ["未記錄"],
            },
        )
    else:
        plan = AxisPlan(
            axes=tuple(plan.axes) + tuple(iso_axes) + tuple(second_axes),
            orientations=plan.orientations,
            detail={
                **plan.detail,
                "隔離道路條數": len(iso_axes),
                "第二處出入口": (
                    {"臨路段位置": round(第二出入口[0], 4),
                     "座標": [round(第二出入口[1].x, 2), round(第二出入口[1].y, 2)]}
                    if 第二出入口 is not None else None
                ),
                "第二處出入口_未成立原因": (
                    None if 第二出入口 is not None else 第二出入口_否決
                ),
            },
        )

    axes, net, dropped_axes = _prune_disconnected(core, plan.axes, entry)
    if net.road.is_empty:
        return "道路網與可配置範圍無交集"
    if net.parts > 1:
        # ★ 兩種失效原因必須分開報（CLAUDE.md 陷阱 11）。使用者看到「凹形基地」
        #   會去改基地界線，但「所有軸線同向」的真正病灶是參數（街廓目標面積
        #   太大導致排不出分支）。診斷指錯方向跟沒有診斷一樣糟。
        # 剪枝後可能連分支都不剩，orientations 要照**剪枝後**的軸線重算，
        # 否則會拿「原本有分支」去否定「路網無交叉」這個正確的診斷。
        orientations = 1 + (1 if _has_rib(axes) else 0)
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
    if not _has_rib(axes):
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

    # ── ④ 路口截角：逐角查《臺南市建築管理自治條例》附表
    #
    # ★ 切下的三角形**一律回傳**：它們不進任何用地，收尾時由「道路最後推導」
    #   自動落進道路用地。丟掉會讓分區面積總和短少，而 `AreaClosureError`
    #   正是抓這件事——修法是別弄丟，不是放寬容差。
    chamfer_cuts: list[Polygon] = []
    chamfered = 0
    截角說明: list[str] = []
    截角腰長: list[float] = []
    _jaxes = [a for a in axes if a.tier in _JUNCTION_TIERS]

    def _width_at(a_pt, b_pt) -> float | None:
        """邊 a→b 貼的是哪一條路：取**邊中點**到軸線距離最接近半路寬者。"""
        mid = Point((a_pt[0] + b_pt[0]) / 2.0, (a_pt[1] + b_pt[1]) / 2.0)
        best = None
        for ax in _jaxes:
            err = abs(ax.line.distance(mid) - ax.width_m / 2.0)
            if best is None or err < best[0]:
                best = (err, ax.width_m)
        return None if best is None or best[0] > 1.0 else best[1]

    def _chamfer_size(prev, here, nxt):
        w1, w2 = _width_at(prev, here), _width_at(here, nxt)
        if w1 is None or w2 is None:
            return None, "量不到交會兩路的劃設寬度，不截角"
        # 交叉角：以街廓在該角的**內角**表示兩路相交的角度。
        v1 = (prev[0] - here[0], prev[1] - here[1])
        v2 = (nxt[0] - here[0], nxt[1] - here[1])
        ang = abs(math.degrees(math.atan2(
            v1[0] * v2[1] - v1[1] * v2[0], v1[0] * v2[0] + v1[1] * v2[1]
        )))
        sz, why = P.截角表.lookup(w1, w2, ang)
        if sz is not None:
            截角腰長.append(sz)
        return sz, why

    if _jaxes:
        # ★ 只在**主要／次要道路**的路口截角，不含服務道路與差集殘留的道路面。
        #   用「街廓 − 全部道路面」當判定面時，格網裡幾乎每個街廓角都算路口
        #   （實測善化案 12~20 處，實案只有 5 條）。截角是交叉口的視距處理，
        #   服務道路端的小轉角不做。
        _junction = unary_union(
            [
                a.line.buffer(a.width_m / 2.0)
                for a in axes
                if a.tier in _JUNCTION_TIERS
            ]
            or [Polygon()]
        )
        新kept: list[Polygon] = []
        for b in kept:
            nb, cc = chamfer_corners(
                b, _junction, 0.0, size_fn=_chamfer_size, notes=截角說明
            )
            if cc:
                chamfered += len(cc)
                chamfer_cuts.extend(cc)
            新kept.append(nb)
        kept = sorted_parts_list(新kept)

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
    base_pub = (
        P.public_target_ratio(target_zone) if eff_pub is None else eff_pub + P.餘裕
    )
    inrange_ratio = max(0.0, base_pub - substitute_land_ratio)
    public_now = gb.area_m2 + road_pre.area
    need_parkgreen = need_pg
    park_need = max(0.0, need_parkgreen - gb.area_m2)
    park_area = max(park_need, P.鄰里公園最小面積_m2)
    det_residual = inrange_ratio * site_area - public_now - park_area
    det_min = P.滯洪設施最小佔基地比例 * site_area
    det_area = max(det_residual, det_min)

    # ── ⑥／④ 滯洪型式（使用者 2026-09-02：「彈性選項」）
    #
    # ★ `與公園合併`：實案即如此——「因為被要求公園綠地面積比例達 15%，
    #   考量完整性故與公園合併至於正中間」。合併後編為 `公園兼滯洪池`，
    #   **全額計入三十六點分子**，依據《都市計畫公共設施用地多目標使用辦法》§3③。
    # ★★ 該款**只允許地下式**（另須開挖 ≤50%、覆土 ≥2 m 且經計畫書敘明）。
    #   產線分辨不出地上／地下 → 合併方案一律附人工確認。
    # ★ 區位偏好置中（實案形心距基地形心 28.2 m ＝ 對角線 4.9%，且不貼界線），
    #   但**出流路徑仍受 `drainage_outlet` 拘束**（不得排入農業灌溉渠道、
    #   須往道路側溝排）——區位偏好與出流路徑是兩件事。
    merged = detention_form == "與公園合併"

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

    # 合併時：公園與滯洪併為**一塊** `公園兼滯洪池`，區位**置中**。
    park_use = "公園" if not merged else "公園兼滯洪池"
    park_target = park_area if not merged else park_area + det_area
    # 合併塊中「公園」那一份的名目面積；合併塊實得扣掉它，才是塊內的滯洪份額。
    _park_part_m2 = park_area
    if merged:
        d_park = Direction(
            vector=(0.0, 0.0),
            basis=(
                "公園兼滯洪池**置中**：使用者 2026-09-02「彈性選項，但本案因為被要求"
                "公園綠地面積比例達 15%，考量完整性故與公園合併至於正中間」。"
                "實案形心距基地形心 28.2 m（＝對角線 4.9%）且不貼基地界線。"
                "★ 區位偏好置中，但**出流路徑仍受 `drainage_outlet` 拘束**"
                "（不得排入農業灌溉渠道、須往道路側溝排）——兩者是兩件事。"
                "　" + d_det.basis
            ),
            computed=True,
        )

    pool = sum(b.area for b in kept)
    if park_target + (0.0 if merged else det_area) > pool + _AREA_EPS:
        return (
            f"街廓面積不足以配置公設（需 {park_use} {park_target:,.0f} ㎡"
            + ("" if merged else f" ＋ 滯洪 {det_area:,.0f} ㎡")
            + f"，可用街廓僅 {pool:,.0f} ㎡）"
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
    park_area = park_target
    區位依據.append(f"{park_use}｜{d.basis}")
    if not d.computed:
        含規則推定 = True
    ranked = [b for b in rank_blocks(available, site_geom, d) if eligible(b)]
    park_geom: BaseGeometry | None = None
    park_pick = "切塊"
    park_pick_max = None
    # ★ **排序向量與取塊向量是兩件事。**
    #
    #   `Direction.vector == (0, 0)` 的語意是「靠基地重心」——那是**排序**用的
    #   （`rank_blocks` 對零向量走「離重心越近越優先」）。但 `cut_piece` 是
    #   「沿 direction 的遠端切一塊」，零向量沒有遠端可言，三種取法全部退化，
    #   一律回 None → **每次都走整塊指派**。
    #   實測（L 形基地、`滯洪與公園合併`，區位置中）：目標 10,956 ㎡ 的合併塊
    #   被整塊指派到一塊 3 公頃的街廓上，公設實際比例衝到 **0.5507**（目標 0.3550）——
    #   而「超額」在 params 裡只是一個數字，沒有任何錯誤。
    #   置中偏好用排序表達即可；切的方向改取基準格網方向。
    _cut_vec = d.vector
    if abs(_cut_vec[0]) < 1e-12 and abs(_cut_vec[1]) < 1e-12:
        _r = math.radians(grid_base)
        _cut_vec = (math.cos(_r), math.sin(_r))
    for blk in ranked[:_MAX_CUT_ATTEMPTS]:
        if blk.area <= park_area + _AREA_EPS:
            continue
        cut = cut_piece(
            blk, _cut_vec, park_area,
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
        #
        # ★ 取**排序前幾名中面積最大**的那一塊，不是「第一塊達最小量體的」。
        #   06R2 的正向格網把街廓切得比較碎（善化案最大街廓由 1.3 公頃降到 1.2 公頃、
        #   平均 0.54→0.30 公頃），於是常常沒有任何一塊大於公園目標、只能整塊指派；
        #   若取「第一塊達 2,000 ㎡ 的」，公園就會停在 2,500 ㎡ 左右，
        #   **三十六點（公園綠地 ≥10%）因此短少**——實測方整基地掉到 7.86%。
        #   「一塊集中」是使用者的決定，不能改；能改的是在單塊約束下**取最大的那塊**。
        #   仍限定在 `ranked[:_MAX_CUT_ATTEMPTS]` 內，方位偏好不因此失效。
        cands = [b for b in ranked[:_MAX_CUT_ATTEMPTS] if b.area >= P.鄰里公園最小面積_m2]
        park_pick_max = round(max((b.area for b in cands), default=0.0), 2)
        # ★★ **取「夠大且最接近目標」，不是無條件取最大。**
        #
        #   06R2 由「取第一塊達最小量體的」改為「取最大」，理由是前者讓三十六點
        #   短少（方整基地掉到 7.86%）。但無條件取最大在**目標很小**時反向失控：
        #   實測（偏斜 19° 基地、公園目標 3,810 ㎡）整塊指派取了一塊
        #   **20,672 ㎡（2.07 公頃）** 的街廓，公設實際比例衝到 **0.5556**
        #   （目標 0.3550）——超額 20 個百分點，而「超額」在 params 裡只是個數字。
        #   兩個極端的共同修法：先取**達目標者中最小的**（超額最少）；
        #   全都不達目標時才退回取最大（那才是短少的情形，取最大是對的）。
        #   ★ 這兩支路徑要分別留痕，否則「取法」欄看不出走的是哪一支。
        達標 = [b for b in cands if b.area >= park_area - _AREA_EPS]
        if 達標:
            whole = min(達標, key=lambda b: (round(b.area, 6), round(b.bounds[0], 6)))
            park_pick = "整塊指派_取達目標者中最小（超額最少）"
        elif cands:
            whole = max(cands, key=lambda b: (round(b.area, 6), round(b.bounds[0], 6)))
            park_pick = "整塊指派_無達標者取可選最大（短少最少）"
        else:
            whole = None
            park_pick = "整塊指派_取排序前段中最大"
        if whole is None:
            whole = next((b for b in ranked if b.area >= P.鄰里公園最小面積_m2), None)
            park_pick = "整塊指派_退回全域第一塊達最小量體者"
            park_pick_max = round(whole.area, 2) if whole is not None else 0.0
        if whole is None:
            return (
                f"配不出達最小量體的集中{park_use}"
                f"（需 ≥{P.鄰里公園最小面積_m2:,.0f} ㎡ 的**單一**街廓或可切塊）"
            )
        park_geom = whole
        available.remove(whole)
        超額 += max(0.0, whole.area - park_area)
    assigned.append((park_use, park_geom))
    park_actual = park_geom.area

    # ── ④ 滯洪：面積為殘額，依公園的**實得**面積重算
    det_residual = inrange_ratio * site_area - public_now - park_actual
    det_area = max(det_residual, det_min)

    # 合併時滯洪已含在上面那一塊裡；**但整塊指派可能只拿到比目標小的街廓**，
    # 那時殘額必須另配一宗獨立滯洪，否則公設會安靜地短少。
    #
    # ★ 實測（L 形基地，`滯洪與公園合併`）：目標 10,956 ㎡ 的合併塊只指派到
    #   5,995 ㎡，短少 4,961 ㎡ ＝ 基地的 5.9%，公設實際比例 **0.2798**
    #   對目標 0.3550——三個比例照樣印得出來，只有「公園兼滯洪池須人工確認
    #   地下式」那條註記在旁邊，看不出公設短少。
    #   獨立型式有 `det_residual` 依**實得**公園面積重算的機制（06R 修過一次），
    #   合併型式當時漏了同一件事。
    # ── ⑥b 公園單塊放不下時，三十六點的缺口以**綠地**補足——由滯洪殘額**移撥**
    #
    # ★ 公園受「一塊集中」約束（使用者 2026-09-01），街廓都小於公園目標時只能整塊
    #   指派，實得小於目標，三十六點因此短少；在有效門檻 15%（善化 Layer 2）下，
    #   那等於 Gate 不通過。06R3 接臺南參數（街廓深 60~110 m）後實測：合成基地
    #   2/18 個候選只有 14.77%。
    # ★ 修法是**移撥**而非加量：滯洪池計入三十四點但不計入三十六點，綠地兩者皆計。
    #   把殘額中超出滯洪最小量體的部分改編為綠地，三十四點的公設總量**不變**、
    #   三十六點補足。不新增公設、不吃可建築土地。
    #   公園本身仍是一塊（綠地是另一種用地，不違反「公園一塊集中」）。
    #   移撥上限＝滯洪殘額扣掉滯洪最小量體；不夠補時照舊留短少痕。
    pg_now = gb.area_m2 + park_actual
    缺口_pg = max(0.0, need_pg - pg_now)
    # ★ 移撥上限＝滯洪量體在移撥後**仍不低於最小量體**（`滯洪設施最小佔基地比例`）。
    #   合併型式的滯洪一部分在「公園兼滯洪池」塊內：塊內份額＝合併塊實得 − 公園名目份額。
    #   合併塊被整塊指派到較小街廓時，塊內份額可能不足下限，此時補配的獨立滯洪
    #   **不得**再被移撥光——否則滯洪量體跌破下限，而三十六點（含合併塊全額）照樣變好看。
    if merged:
        滯洪塊內_m2 = max(0.0, park_actual - _park_part_m2)
        可移撥 = max(0.0, det_residual - max(0.0, det_min - 滯洪塊內_m2))
    else:
        滯洪塊內_m2 = 0.0
        可移撥 = max(0.0, det_area - det_min)
    擬移撥_m2 = min(缺口_pg, 可移撥) if 缺口_pg > 1.0 else 0.0
    # ★ 移撥**只切塊、不整塊指派**。滯洪的放置迴圈在切不動時會整塊指派（寧可超額），
    #   沿用它放綠地會把一個 147 ㎡ 的缺口變成一整塊 6,226 ㎡ 的綠地——實測公設
    #   0.4242 對目標 0.3550。綠地補足是「微調」，切不動就不補、照舊留短少痕，
    #   沒移撥出去的面積回到滯洪（三十四點總量不變）。
    綠地補足_m2 = 0.0
    if 擬移撥_m2 >= hy.最小街廓面積_m2:
        for blk in [b for b in rank_blocks(available, site_geom, d_park) if eligible(b)][
            :_MAX_CUT_ATTEMPTS
        ]:
            cut = cut_piece(
                blk, d_park.vector if any(d_park.vector) else _cut_vec, 擬移撥_m2,
                min_width_m=min_width, min_area_m2=min_area, accept=road_frontage_ok,
            )
            if cut is None:
                continue
            piece, rest, _mode = cut
            assigned.append(("綠地", piece))
            available.remove(blk)
            available = sorted_parts_list(available + parts_of(rest))
            綠地補足_m2 = piece.area
            break

    合併補配_m2 = 0.0
    if merged:
        合併補配_m2 = max(0.0, det_residual - 綠地補足_m2)
        det_placements = (
            (("滯洪池", 合併補配_m2, d_det),) if 合併補配_m2 > _AREA_EPS else ()
        )
    else:
        det_placements = (("滯洪池", det_area - 綠地補足_m2, d_det),)
    for use, want, d in det_placements:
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

    if not any(u == park_use for u, _g in assigned):
        return f"配不出鄰里公園（所有街廓都切不出合格的{park_use}）"
    if not merged and not any(u == "滯洪池" for u, _g in assigned):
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
    _ent = access.line.intersection(road_probe(road_final))
    entrance_final = float(getattr(_ent, "length", 0.0))
    _ent_parts = [
        g for g in ([_ent] if isinstance(_ent, LineString) else getattr(_ent, "geoms", []))
        if isinstance(g, LineString) and g.length > 0.5
    ]
    # ★ 只有達 `MIN_ENTRANCE_M` 的接觸段才算「一處出入口」。
    #   `road_probe` 外脹之後，沿臨路段的道路面會蹭出 1~2 公尺的零星接觸
    #   （實測善化案 [1.4, 1.9, 16.1, 21.9]）——把它們算成出入口，
    #   「兩處」這個驗收條件就會**永真**，而永真的驗收條件等於沒有驗收條件。
    出入口段, 出入口零星段 = split_entrance_segments(
        [g.length for g in _ent_parts]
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

    # ── ② 驗算：可建築分區**毗鄰農業介面的長度**（原則檔②的不變式）
    #
    # ★ 量的是**長度**，不是距離。用 `distance(...) > 0` 判會被義務側兩端的
    #   端點接觸誤判成「毗鄰」——綠帶的起訖點正好落在義務側的端點上，
    #   南邊那塊住宅區只在**一個點**上碰到義務側，`distance` 是 0.0，
    #   而毗鄰長度是 0.0 m。條文管的是「介面」，介面是有長度的東西。
    # ★ 也不用 `road_probe` 的侵蝕—外脹：那是為了量道路面的臨路長度而設；
    #   這裡兩個幾何都是實體用地，直接對義務側外脹一個薄殼取交集即可。
    #   薄殼 5 公分：端點接觸量到 ~0.1 m，真毗鄰量到數十公尺，兩者差三個量級。
    _ob = unary_union(
        [f.boundary for f in (reading.greenbelt_frontages if reading else ())
         if f.boundary is not None and not f.boundary.is_empty]
    ) if reading is not None and reading.greenbelt_frontages else None
    毗鄰農業介面 = {}
    if _ob is not None and not _ob.is_empty:
        殼 = _ob.buffer(0.05)
        for use in sorted({pc.use for pc in parcels}):
            L = 0.0
            for pc in parcels:
                if pc.use != use:
                    continue
                for g in parts_of(pc.geom):
                    L += 殼.intersection(g.exterior).length
            if L > 0.2:
                毗鄰農業介面[use] = round(L, 1)

    # ── ③ 驗算：道路方位**實際**落在哪，不是只宣告。
    #
    # ★ 同滯洪的教訓（06R2 前一票）：宣告的意圖不是量測的結果。
    #   「本方案採正向」寫在 params 裡零成本，但如果軸線構造有誤、或某條軸線被
    #   基地形狀扭成斜的，報表上看不出來。所以方位一律量。
    tol = P.正向容差_度
    主次軸 = unary_union(
        [a.line for a in axes if a.tier in ("主要道路", "次要道路")]
    ) if any(a.tier in ("主要道路", "次要道路") for a in axes) else None
    主次_內, 主次_總 = grid_share(主次軸, grid_base, tol) if 主次軸 is not None else (0.0, 0.0)
    主次_對位佔比 = round(主次_內 / 主次_總, 4) if 主次_總 > 0 else None
    主次_偏離 = weighted_grid_deviation(主次軸, grid_base) if 主次軸 is not None else None
    # ★ 對**正向**的同一組量值一併保留（06R2 的驗收口徑）。
    #   06R3 換基準時把這兩個 key 改名成「對位基準格網」，於是「主次要道路是不是
    #   正向」這個問題**在交付物上消失了**——而 `正向` 基準仍是合法選項，
    #   切回去時沒有任何欄位回答得了它。兩個口徑並列，並在量測定義裡說清楚
    #   `grid_base == 0` 時兩者必然同值。
    主次_正_內, 主次_正_總 = (
        grid_share(主次軸, 0.0, tol) if 主次軸 is not None else (0.0, 0.0)
    )
    主次_正向佔比 = round(主次_正_內 / 主次_正_總, 4) if 主次_正_總 > 0 else None
    主次_對正向偏離 = (
        weighted_grid_deviation(主次軸, 0.0) if 主次軸 is not None else None
    )
    # 交付的道路面**邊界**（review 在 06R／06R2 上用的同一個口徑，供前後對照）
    邊界_內, 邊界_總 = grid_share(road_final, grid_base, tol)
    邊界_正向佔比 = round(邊界_內 / 邊界_總, 4) if 邊界_總 > 0 else None
    # ★ 驗收條件用的是**對位邊界**的容差（實案 4.61°／≤5° 佔 74.6%），
    #   與軸線自身的構造精度（應為 0.0°）是兩件事。
    邊界_對位內, _ = grid_share(road_final, grid_base, P.道路對位邊界容差_度)
    邊界_對位佔比 = round(邊界_對位內 / 邊界_總, 4) if 邊界_總 > 0 else None
    邊界_加權偏差 = weighted_grid_deviation(road_final, grid_base)
    # 對照：同一份道路面對**正向**的偏差（善化實案 8.30°，對主導 4.61°）
    邊界_對正向偏差 = weighted_grid_deviation(road_final, 0.0)

    # ── ⑤ 驗算：綠帶收邊排是否真的順界線
    #
    # ★ 主要量法是**深度均勻性**，不是角度。「順綠帶走」的物理意義就是那一排
    #   **深度固定**（是等寬帶，不是楔形）；而角度量在偏移曲線的圓角處會失真：
    #   實測（善化案，round join）平行偏差平均 0.31°、**最大 3.36°**，但同一條線
    #   的深度是 44.4~44.5 m ——最大值那幾個樣本落在折點的圓弧上，參考線的切線
    #   取在頂點，量到的是取樣假影，不是實際傾斜。
    #   ⚠ 這**不是**放寬容差把訊號吞掉（04b 第 3 條的教訓）：深度均勻性是**更嚴**
    #     的物理陳述，且獨立於角度量；平均值仍以容差把關，最大值照樣回報供診斷。
    #
    # ★ 曾試過 mitre join 想消掉圓角，實測**更糟**：平行偏差平均 4.81°、最大 66.5°、
    #   深度 44.5~55.5 m——mitre 在折點拉出尖角，等寬帶就不等寬了。維持 round。
    收邊道路 = [a for a in axes if "收邊道路" in a.role]
    # ★ 平行服務道路**不得延進收邊排**：它們是正向的，延進去就會與順界線的收邊
    #   道路夾出一片片細長楔形，那正是混合方位要避免的東西。裁切範圍已經限在
    #   正向格網區，這裡把「有沒有真的限住」量出來——只靠註解說明的紀律，
    #   改壞了不會有任何徵兆。
    apron_region = _polygonal(core.difference(apron.grid_zone)) if apron.depth_m else None
    平行侵入 = 0.0
    if apron_region is not None and not apron_region.is_empty:
        平行侵入 = sum(
            a.line.intersection(apron_region).length
            for a in axes
            if "與主軸平行" in a.role
        )
    收邊平行偏差 = None
    收邊深度均勻性 = None
    if 收邊道路 and not gb_union.is_empty:
        devs = [local_parallel_deviation(a.line, gb_union) for a in 收邊道路]
        devs = [d for d in devs if d is not None]
        if devs:
            收邊平行偏差 = {
                "平均_度": round(sum(d[0] for d in devs) / len(devs), 3),
                "最大_度": round(max(d[1] for d in devs), 3),
            }
        ds: list[float] = []
        for a in 收邊道路:
            n = 40
            for i in range(n):
                ds.append(a.line.interpolate((i + 0.5) / n, normalized=True).distance(gb_union))
        if ds:
            收邊深度均勻性 = {
                "最小_m": round(min(ds), 2), "最大_m": round(max(ds), 2),
                "全距_m": round(max(ds) - min(ds), 2),
            }

    # ── ⑤ 街廓深度與深寬比（06R2 一併補：06R 把街廓從目標深度改成目標面積，
    #    深度因此變成沒人管的衍生量，而使用者會問它）
    深度資料 = [block_depth_and_width(b) for b in buildable]
    深度 = sorted(d for d, _w in 深度資料 if d > 0)
    深寬比 = sorted(
        round(d / w, 4) for d, w in 深度資料 if w > 1e-9 and d > 0
    )
    等效深度 = sorted(
        round(b.area / w, 1) for b, (_d, w) in zip(buildable, 深度資料) if w > 1e-9
    )

    def _stat(xs: list[float]) -> dict | None:
        if not xs:
            return None
        n = len(xs)
        mid = xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0
        return {
            "平均": round(sum(xs) / n, 2), "中位": round(mid, 2),
            "最小": round(xs[0], 2), "最大": round(xs[-1], 2), "n": n,
        }

    # ── ④ 驗算：滯洪**實際**落在哪，不是只宣告。
    #
    # ★ 方位是宣告的意圖，不是量測的結果，中間原本沒有人核對——`滯洪池_方位` 是
    #   寫死的 `access.compass`，而滯洪會被切成數塊散在基地各處。這是本產線最忌
    #   的失效型態：報表上看不出任何異常，Gate 也沒有一項會紅。
    _det_use = "公園兼滯洪池" if merged else "滯洪池"
    det_parts = [
        pp for p in parcels if p.use == _det_use for pp in parts_of(p.geom)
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

    # ★ **未被切分的大塊必須淘汰，不是回報了就算。**
    #
    #   平均數會把它藏起來：實測交付過最大 51,243 ㎡（5.1 公頃）的「街廓」，
    #   而平均值 1.36 公頃看起來還在合理區間裡。06R2 起 `街廓面積區間_m2` 已一併
    #   回報，但**回報不等於擋掉**——判準是「街廓」，一塊 4.6 公頃的地不是街廓，
    #   它是還沒劃設的整片土地。
    #   門檻取 2×街廓目標面積：格網的邊格本來就會比目標小或略大，
    #   超過兩倍就不是「邊格」而是「沒切」。
    if grid_areas[-1] > _MAX_BLOCK_MULTIPLE * block_area + _AREA_EPS:
        return (
            f"有未被切分的大塊（最大街廓 {grid_areas[-1]:,.0f} ㎡ ＞ "
            f"{_MAX_BLOCK_MULTIPLE:g}×街廓目標面積 {block_area:,.0f} ㎡）："
            f"共 {len(grid_areas)} 塊、平均 "
            f"{sum(grid_areas) / len(grid_areas):,.0f} ㎡——"
            "**該調的是街廓目標面積檔位（改小可排出更多分支）或出入口位置**，"
            "不是基地界線。★ 平均值看不出這件事，不要只看平均"
        )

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
        "出入口_處數": len(出入口段),
        "出入口_各處接觸長度_m": 出入口段,
        "出入口_零星接觸段_m": 出入口零星段,
        "出入口_一處最小長度_m": MIN_ENTRANCE_M,
        "出入口_處數目標": P.出入口處數,
        "出入口_處數provenance": (
            "使用者專業判斷（2026-09-02「建議開兩處以利都市防災」）。"
            "★★ **不是法條**：本規範**不要求**二條獨立聯外道路（那是**非都市土地**"
            "開發審議作業規範總編 §26，見 `基地判讀規則.yaml`「聯外道路條數」條）。"
            "兩處是對審議規範二十五點「消防救災路線」的**實質回應**，"
            "但二十五點本身沒有「兩處」這個數字。"
        ),
        "路口截角_查表來源": P.截角表.source,
        "路口截角_各處腰長_m": sorted(截角腰長),
        "路口截角_查表說明": sorted(set(截角說明)),
        # ★ 合併型式下這一塊**既是公園也是滯洪池**，故兩組欄位都報同一塊的面積，
        #   並明白寫「不可相加」。原本 `鄰里公園_面積_m2` 在合併時是 **0**，
        #   於是「公園達最小可用量體」這件事在合併候選上**看起來全部不合格**，
        #   而三十六點的分子其實已經含了它——報表自相矛盾且無人報錯。
        # 三個比例的**分母**（＝申請變更總面積）。★ 交付物上原本沒有它，
        # 於是任何要自行復算比例的人都得從別處猜分母——而三十四／三十六點
        # 最容易抄錯的地方就是分母。
        "基地面積_m2": round(site_area, 2),
        "公園與滯洪為同一塊": merged,
        # ★ 合併塊實得不足時另配一宗**獨立**滯洪補足殘額。這件事必須看得見：
        #   否則「合併型式卻出現滯洪池用地」讀起來像 bug，而它其實是補配。
        "滯洪_合併塊短少補配_m2": round(合併補配_m2, 1),
        "綠地補足_m2": round(綠地補足_m2, 1),
        # ★ 滯洪**量體**（不是用地面積）：獨立滯洪池 ＋ 合併塊內的滯洪份額。
        #   移撥綠地之後仍須 ≥ 下限；這組數字讓「挪走之後還剩多少」看得見。
        "滯洪量體_合計_m2": round(
            sum(g.area for u, g in assigned if u == "滯洪池") + 滯洪塊內_m2, 1
        ),
        "滯洪量體_合併塊內_m2": round(滯洪塊內_m2, 1),
        "滯洪量體_下限_m2": round(det_min, 1),
        "綠地補足_依據": (
            "公園單塊實得小於目標，三十六點缺口由滯洪殘額**移撥**為綠地"
            f"（缺口 {缺口_pg:,.0f} ㎡、可移撥 {可移撥:,.0f} ㎡、擬移撥 {擬移撥_m2:,.0f} ㎡、"
            f"實際切得 {綠地補足_m2:,.0f} ㎡）。"
            "三十四點公設總量不變；滯洪仍保留最小量體。"
            if 綠地補足_m2 > 0 else (
                f"擬移撥 {擬移撥_m2:,.0f} ㎡ 但切不出合格綠地（或小於最小街廓面積），未移撥"
                if 擬移撥_m2 > 0 else "公園實得已達三十六點目標，無須移撥"
            )
        ),
        "滯洪_合併塊短少補配依據": (
            "合併塊由整塊指派取得，實得可能小於「公園 ＋ 滯洪」目標；"
            "殘額另配一宗獨立滯洪池補足，否則公設會安靜地短少"
            "（實測 L 形基地短少基地的 5.9%、公設 0.2798 對目標 0.3550）。"
            if merged else "獨立型式不適用"
        ),
        "公園滯洪面積不可相加": (
            "★ `鄰里公園_面積_m2` 與 `滯洪池_面積_m2` 指向**同一塊**"
            "「公園兼滯洪池」，兩者不可相加（相加會讓公設比例憑空多一份）。"
            if merged
            else "獨立型式：公園與滯洪為兩宗不同用地，面積可相加。"
        ),
        "路口截角_處數": chamfered,
        # ★ 判定面的**中間量**寫進 params 再讓測試釘它：
        #   「只取主／次要道路」與「取全部道路面」兩個實作在處數上差 3~4 倍，
        #   但任何處數門檻都會同時放過或同時擋住某些基地——兩個實作之間沒有
        #   門檻空間時不要調門檻，改去釘機制（CLAUDE.md 五之一）。
        "路口截角_判定面取層級": list(_JUNCTION_TIERS),
        "路口截角_面積_m2": round(sum(g.area for g in chamfer_cuts), 2),
        "路口截角_依據": (
            "腰長**逐角查**《臺南市建築管理自治條例》附表（config/rules/截角附表.yaml，"
            "法條級）：交會兩路的劃設寬度四捨五入後查表；交叉角 >120° 依附註六免截；"
            "切角為等腰三角形（附註五）。表列欄之間的路寬取不大於它的最大表列欄"
            "（附表未明定，本產線讀法，`路口截角_查表說明` 會標 ⚠）。"
            "判定面只取**主要／次要道路**（服務道路端的小轉角不是路口）。"
            "判定為路口的角＝該頂點的**兩條**相鄰邊都貼著道路面"
            "（只看頂點貼不貼道路會把整條沿街邊界削成鋸齒）。"
            "切下的三角形一律回傳，收尾時落進道路用地——面積閉合不得放寬。"
        ),
        "出入口_該處劃設路寬_m": access.road_width_m,
        "出入口_依據": access.basis,
        "出入口_為宣告假設": access.assumed,
        # ── ③ 路網與方位
        "道路方位基準": road_orientation,
        "道路方位基準_provenance": (
            "使用者專業判斷（2026-09-02「方位容差要看基地形狀，"
            "我審議通過的道路多與基地邊界平行」）"
            if road_orientation == "主導邊界"
            else f"★ 已切回「{road_orientation}」——**非**使用者 2026-09-02 定案的主導邊界"
        ),
        "道路方位基準_依據": axis_basis,
        # ★ 歸納檔「街廓座向.容許」：主座向距基地邊界主導方向**或**正向 ≤10° 即屬常態。
        #   這是**驗收**，不是吸附規則——不把主軸往正向拉（使用者 2026-09-02 定案主導邊界，
        #   「正東西南北」是他對同一件事的近似描述）。
        "座向_距主導邊界_度": round(deviation_from(axis_deg % 180.0, grid_base), 4),
        "座向_距正向_度": round(deviation_from_cardinal(axis_deg % 180.0), 4),
        "座向_屬常態": (
            min(deviation_from(axis_deg % 180.0, grid_base),
                deviation_from_cardinal(axis_deg % 180.0)) <= P.道路對位邊界容差_度
        ),
        "座向_常態容差_度": P.道路對位邊界容差_度,
        "參數_歸納來源": dict(P.歸納來源),
        "基準格網方位_度": round(grid_base % 90.0, 4),
        "主導邊界方向明細": grid_detail or None,
        "主軸方位角_度": round(axis_deg % 180.0, 4),
        "主軸偏離基準格網_度": round(deviation_from(axis_deg % 180.0, grid_base), 4),
        "主軸偏離正向_度": round(deviation_from_cardinal(axis_deg % 180.0), 4),
        "主次要道路_對位基準格網佔長度比": 主次_對位佔比,
        "主次要道路_正向佔長度比": 主次_正向佔比,
        "主次要道路_加權偏離正向_度": (
            round(主次_對正向偏離, 4) if 主次_對正向偏離 is not None else None
        ),
        "主次要道路_方位量測定義": (
            "兩個基準都報：`對位基準格網` 相對 `基準格網方位_度`（本方案的"
            "`道路方位基準`），`正向` 相對 0°／90°。"
            "★ `道路方位基準 == 正向` 時 `基準格網方位_度` 為 0，兩者必然同值——"
            "**那正是方整基地上兩種基準零鑑別力的原因**，不是兩個量重複。"
        ),
        "主次要道路_加權偏離基準格網_度": round(主次_偏離, 4) if 主次_偏離 is not None else None,
        "道路邊界_對位基準格網佔長度比": 邊界_對位佔比,
        "道路邊界_加權偏離基準格網_度": (
            round(邊界_加權偏差, 4) if 邊界_加權偏差 is not None else None
        ),
        "道路邊界_加權偏離正向_度": (
            round(邊界_對正向偏差, 4) if 邊界_對正向偏差 is not None else None
        ),
        "道路對位邊界容差_度": P.道路對位邊界容差_度,
        "正向容差_度": tol,
        # ★ 道路**面邊界**的正向佔比：與 06R 的 review 用的是同一個口徑，
        #   供「正向前 vs 正向後」對照。它必然低於軸線的佔比，因為邊界包含
        #   順界線的收邊道路、街角截線、以及基地界線本身切出來的那些邊。
        "道路邊界_正向佔長度比": 邊界_正向佔比,
        "主要道路型式": form,
        "道路層級寬度_m": dict(P.道路層級寬度_m),
        "道路層級面積_m2": {t: round(tier_area[t], 1) for t in TIER_ORDER},
        "道路層級佔道路面積比": tier_share,
        # ── B-4／原則檔④：層級的**分布**，不是只有寬度表
        #
        # ★ 實案：8／10／16~19 公尺三級，**沒有 ≥20 公尺**（≥20 者佔道路面積
        #   0.0%），而 ≥10 公尺者佔道路面積 **59.5%**——10 公尺是主力，
        #   不是「有一條大路就算有層級」。06R 初版的 ≥20 公尺佔 0.1%
        #   （層級實際上沒有形成）正是這個量法抓出來的。
        # ★ 分母用 `net.road_area_m2`（逐層扣除後三層之和恆等於道路面積），
        #   不是各層 buffer 面積相加——相加會把交叉口重複計入而灌水。
        "道路層級_最大寬度_m": round(max(P.道路層級寬度_m.values()), 1),
        "道路層級_有20m以上級": any(
            w >= 20.0 for w in P.道路層級寬度_m.values()
        ),
        "道路層級_寬度10m以上佔道路面積比": (
            round(
                sum(
                    tier_area[t]
                    for t in TIER_ORDER
                    if P.道路層級寬度_m.get(t, 0.0) >= 10.0
                )
                / net.road_area_m2,
                4,
            )
            if net.road_area_m2 > 0
            else None
        ),
        "道路層級_量測定義": (
            "`寬度10m以上佔道路面積比` 的分母為 `RoadNetwork.road_area_m2`"
            "（各層面積已逐層扣除重疊，三層之和恆等於道路面積）——"
            "各層 buffer 面積相加會把交叉口重複計入，"
            "而「≥10 公尺者佔道路面積 X%」這個要驗證層級的數字就會被灌水。"
            "★ 實案：≥20 公尺 0.0%、≥10 公尺 59.5%。"
        ),
        "道路層級軸線長度_m": {t: round(net.tier_length_m.get(t, 0.0), 1) for t in TIER_ORDER},
        "主要道路長度_m": round(net.primary_length_m, 1),
        "主要道路連續": net.primary_parts == 1,
        "道路網連通塊數": net.parts,
        "道路軸線": [
            {"層級": a.tier, "寬度_m": a.width_m, "角色": a.role, "長度_m": round(a.line.length, 1)}
            for a in axes
        ],
        # 中心線幾何（裁到基地內），供 DXF 的「道路中心線」圖層使用。
        "道路軸線_幾何": [
            {"層級": a.tier, "寬度_m": a.width_m, "wkt": g.wkt}
            for a in axes
            for g in [a.line.intersection(site_geom)]
            if not g.is_empty and g.length > 1.0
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
        # ★ 原則檔②的不變式：可建築分區毗鄰農業介面的長度須為 0。
        #   實案農業介面內側為 綠地 57%／道路 26%／公園 15%／**住宅區 0%**。
        "毗鄰農業介面_各用地長度_m": 毗鄰農業介面,
        "毗鄰農業介面_可建築分區長度_m": round(
            毗鄰農業介面.get(target_zone, 0.0), 1
        ),
        "毗鄰農業介面_量測定義": (
            "量**長度**不是距離：對義務側邊界外脹 5 公分取薄殼，"
            "與各用地外環取交集後量長度。"
            "★ 用 `distance > 0` 判會被義務側**端點**的接觸誤判成毗鄰——"
            "綠帶的起訖點正好落在義務側端點上，隔壁那塊住宅區只在一個點上"
            "碰到義務側，距離是 0.0 而毗鄰長度是 0.0 m。條文管的是介面，"
            "介面是有長度的東西。"
        ),
        "隔離綠帶_依據": gb.basis,
        # ── ④ 滯洪
        "滯洪型式": detention_form,
        "滯洪型式_provenance": (
            "使用者專業判斷（2026-09-02「彈性選項」）"
        ),
        "隔離手段_綠地佔義務側": round(gb.green_fraction, 4),
        "隔離手段_道路段數": len(gb.road_arcs),
        "隔離手段_依據": 隔離依據,
        "三十六點有效門檻": round(eff_pg, 6),
        "三十六點有效門檻來源": 門檻來源,
        "三十四點有效門檻": round(eff_pub, 6) if eff_pub is not None else None,
        "滯洪池_面積_m2": round(sum(g.area for u, g in assigned if u == _det_use), 1),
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
        # ★ `park_use` 而不是字面 "公園"：合併型式下用地名是「公園兼滯洪池」，
        #   寫死 "公園" 會讓合併候選的公園面積歸零（而三十六點的分子其實含了它）。
        "鄰里公園_面積_m2": round(
            sum(g.area for u, g in assigned if u == park_use), 1
        ),
        "鄰里公園_目標面積_m2": round(park_area, 1),
        "鄰里公園_塊數": sum(1 for u, _g in assigned if u == park_use),
        "鄰里公園_用地名": park_use,
        # ★ 取法與「當時可選的最大塊」都記下來。單塊約束下公園常常只能整塊指派，
        #   而「取第一塊達最小量體的」與「取最大的」差別很大：前者讓三十六點短少
        #   （實測方整基地掉到 7.86%）。只記面積看不出是哪一種取法造成的。
        "鄰里公園_取法": park_pick,
        "鄰里公園_整塊指派可選最大_m2": park_pick_max,
        "面積結算順序": (
            "公園（單塊約束，先結算實得面積）→ 滯洪（殘額 ＝ 範圍內公設目標 − 隔離綠帶 "
            "− 道路 − 公園**實得**面積）。★ 與 `作業順序` 的第 4／6 步順序不同是刻意的："
            "那份順序講的是規劃邏輯（各配在哪一側，決定方位），這裡是面積結算順序。"
        ),
        # ── ⑤／⑦ 街廓與比例
        # ── ⑤ 綠帶收邊排（混合方位）
        "綠帶收邊排_深度_m": apron.depth_m,
        "綠帶收邊排_道路條數": len(收邊道路),
        "綠帶收邊排_面積_m2": (
            round(core.area - apron.grid_zone.area, 1) if apron.depth_m else 0.0
        ),
        "綠帶收邊排_佔基地": (
            round((core.area - apron.grid_zone.area) / site_area, 4)
            if apron.depth_m and site_area else None
        ),
        "綠帶收邊排_平行服務道路侵入長度_m": round(平行侵入, 2),
        "綠帶收邊排_與綠帶平行偏差": 收邊平行偏差,
        "綠帶收邊排_平行容差_度": P.綠帶收邊排平行容差_度,
        # ★ 主要量法：那一排是不是**等寬帶**。全距趨近 0 才是「順綠帶走」。
        "綠帶收邊排_深度均勻性": 收邊深度均勻性,
        "綠帶收邊排_量測定義": (
            "「順綠帶走」以**深度均勻性**為主要量法：沿收邊道路每 1/40 取樣，量到"
            "綠帶的距離，全距趨近 0 即為等寬帶（不是楔形）。"
            "`與綠帶平行偏差` 為輔：**平均**受容差把關，**最大**僅供診斷"
            "——偏移曲線在界線折點處是圓弧，那幾個樣本的參考切線取在頂點，"
            "量到的是取樣假影（善化案實測平均 0.31°／最大 3.36°，而深度 44.4~44.5 m）。"
        ),
        "綠帶收邊排_依據": apron.basis,
        # ── ⑤ 街廓深度與深寬比
        "街廓深度_m": _stat(深度),
        "街廓深寬比": _stat(深寬比),
        "街廓等效均勻深度_m": _stat(等效深度),
        "街廓深度量測定義": (
            "★ 兩種定義都報，數字不可互換："
            "①`街廓深度_m` ＝ **最小旋轉外接矩形的短邊**（`街廓深寬比` ＝ 短邊÷長邊）；"
            "②`街廓等效均勻深度_m` ＝ **面積 ÷ 最小旋轉外接矩形長邊**。"
            "非矩形街廓上兩者差 10~15 公尺（善化案 06R 實測：①平均 58.6 m、"
            "②只有 41.7~52.3 m），差距本身就是「街廓不是矩形」的量度。"
            "沒寫定義的數字會被當成同一件事比較——那與拿道路接觸長度去填形狀條文"
            "是同一類錯誤。★ 統計對象為**可建築街廓**，不含編為公設者。"
        ),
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
        # ★ 生成目標＝**有效門檻**（Layer 1／Layer 2 取嚴）＋餘裕，不是 YAML 的全國值。
        #   原本這裡與下方的短少留痕都用 `P.公園綠地目標比例`（全國 10%）：善化有效門檻
        #   15% 時，一個 14.77% 的候選拿不到任何警示（14.77 > 10.5），Gate 三十六點
        #   卻會判它不通過——生成端對自己沒達標**一聲不吭**。
        #   06R3 接臺南參數後實測（合成大農業介面基地）抓到：2/18 個候選 14.77%、無留痕。
        "公園綠地目標比例": round(eff_pg + P.餘裕, 6),
        "公園綠地目標比例_全國值": round(P.公園綠地目標比例 + P.餘裕, 6),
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
    if params["滯洪量體_合計_m2"] < det_min - 1.0:
        params["⚠滯洪量體低於最小量體"] = (
            f"滯洪量體合計 {params['滯洪量體_合計_m2']:,.0f} ㎡（獨立滯洪池＋合併塊內份額）"
            f"低於最小量體 {det_min:,.0f} ㎡。★ 不得以移撥綠地造成；"
            "此處多為合併塊整塊指派到過小街廓所致，須人工覆核滯洪計算。"
        )
    if 公園綠地面積 < (eff_pg + P.餘裕) * site_area - 1.0:
        params["⚠公園綠地未達三十六點生成目標"] = (
            f"公園綠地廣場兒童遊樂場合計 {公園綠地面積 / site_area:.2%}，低於生成目標 "
            f"{eff_pg + P.餘裕:.2%}（三十六點有效門檻 {eff_pg:.0%}；"
            f"{門檻來源}）。"
            + ("★ **低於有效門檻本身**，Gate 三十六點將判不通過。"
               if 公園綠地面積 < eff_pg * site_area - 1.0 else "")
            + "成因：鄰里公園是**單塊**約束"
            f"（使用者 2026-09-01 決定「一塊集中」），而本方案切出的街廓中最大者"
            f"只有 {max(grid_areas):,.0f} ㎡，單塊放不下所需的公園量體，"
            f"實得 {sum(g.area for u, g in assigned if u == park_use):,.0f} ㎡。"
            "★ 本項只標明**不淘汰**：三十六點由 `evaluate()` 依法定門檻判定，"
            "生成端不代為裁決。可照做的調整：改大 `--block-areas`（切出較大的街廓），"
            "或請使用者裁示是否允許公園分為兩塊。"
        )
    if merged:
        params["⚠公園兼滯洪池_須人工確認地下式"] = (
            "本方案把滯洪與公園合併編為「公園兼滯洪池」，並**全額計入三十六點分子**"
            f"（該塊 {park_actual:,.0f} ㎡）。依據是《都市計畫公共設施用地多目標使用"
            "辦法》**§3③**「**地下**作自來水、再生水、下水道系統相關設施或滯洪設施」"
            "不受附表限制——**該款只允許地下式**。"
            "★★ 本產線分辨不出地上／地下，故此計入方式隱含「滯洪為地下式」這個前提，"
            "**須人工覆核**；另須另證開挖面積／公園面積 ≤50%、覆土深度 ≥2 公尺，"
            "且經計畫書敘明。若實際採地面式，該塊不得計入三十六點分子，"
            "三十六點的結論會翻轉。"
            "★ 通過審議之實案即採合併置中（6,236 ㎡，形心距基地形心 28.2 m），"
            "其三十六點 17.78% 同樣隱含此前提。"
            "★ 實案另有 2,300 ㎡ 停車場位於該塊之內（佔 36.9%）＝多目標使用的**疊套**，"
            "其合法性與計入方式亦須人工確認；**本產線不產生疊套幾何**"
            "（疊套會讓分區面積總和重複計算，而面積閉合不變式正是抓這件事）。"
        )
    # ★ 基準與**使用者現行決定**不同時才留痕，且「現行決定」以 YAML 的
    #   `道路方位基準` 為準，不是寫死某個值。
    #
    #   06R2 寫的是 `!= "正向"`，因為當時使用者的決定是「道路希望為正東西南北向」。
    #   2026-09-02 使用者更正：真正的依據是「道路多與基地邊界平行」，正向只是
    #   對這件事的近似描述（實測對主導邊界的加權偏差 4.61°、對正向 8.30°）。
    #   於是 YAML 預設改為 `主導邊界`，而那條寫死 `"正向"` 的警示變成
    #   **對每一個候選都成立**——一個恆真的警示等於沒有警示，
    #   而且它印出來的內容還是**過期的**使用者決定。
    if road_orientation != P.道路方位基準:
        params["⚠道路方位基準已切回"] = (
            f"本方案的道路方位基準為「{road_orientation}」，**不是** "
            f"`公設配置策略.yaml` 現行的「{P.道路方位基準}」"
            f"（provenance：{P.provenance.get('道路方位基準', '')}）。"
            "切回是刻意的對照或除錯用，交付前請確認使用者同意。"
        )
    if apron.degraded:
        params["⚠綠帶收邊排未能成立"] = apron.basis
    if (
        收邊平行偏差 is not None
        and 收邊平行偏差["平均_度"] > P.綠帶收邊排平行容差_度
    ) or (
        收邊深度均勻性 is not None
        and 收邊深度均勻性["全距_m"] > P.道路層級寬度_m["服務道路"]
    ):
        params["⚠綠帶收邊排不平行"] = (
            f"收邊道路與綠帶內緣的局部平行偏差平均 "
            f"{收邊平行偏差['平均_度'] if 收邊平行偏差 else float('nan'):.2f}°"
            f"（容差 {P.綠帶收邊排平行容差_度:g}°）、深度全距 "
            f"{收邊深度均勻性['全距_m'] if 收邊深度均勻性 else float('nan'):.2f} m。"
            "收邊道路是綠帶內緣的等距偏移曲線，理論上是等寬帶；"
            "超出代表偏移構造或裁切出了問題，須人工覆核。"
        )
    if 主次_正向佔比 is not None and 主次_正向佔比 < 0.95:
        params["⚠主次要道路未對位基準格網"] = (
            f"主要與次要道路落在基準格網（{grid_base:.2f}°）±{tol:g}° 的長度只佔 "
            f"{主次_正向佔比:.1%}（驗收條件為 ≥95%）。軸線是照基準格網精確構造的，"
            "未達比例代表有軸線被基地形狀扭斜或層級標錯，須人工覆核。"
        )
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
    detention_forms = tuple(p.get("detention_forms", DETENTION_FORMS))
    for f in detention_forms:
        if f not in DETENTION_FORMS:
            raise ValueError(f"未知的滯洪型式 {f!r}；合法值：{list(DETENTION_FORMS)}")
    # ★ 有效門檻由呼叫端（pipeline）自**取嚴後**的判準餵入。生成器不載入判準。
    eff_pg = p.get("effective_park_green_ratio")
    eff_pub = p.get("effective_public_ratio")
    road_orientation = str(p.get("road_orientation", P.道路方位基準))
    if road_orientation not in ROAD_ORIENTATIONS:
        raise ValueError(
            f"未知的道路方位基準 {road_orientation!r}；合法值：{list(ROAD_ORIENTATIONS)}"
        )

    notes: list[str] = []
    if access.assumed:
        notes.append(
            "★★ 本次以**宣告的假設出入口**生成（非判讀量得）：輸出不得用於送審。"
        )
    # ★ 與 YAML 現行值比較，不寫死字面量（params 那條警示 06R3 已修過同一件事）。
    if road_orientation != P.道路方位基準:
        notes.append(
            f"★★ 本次道路方位基準為「{road_orientation}」，**不是** `公設配置策略.yaml` "
            f"現行的「{P.道路方位基準}」（使用者專業判斷級）。切回是刻意的對照或除錯用。"
        )
    if eff_pg is None:
        notes.append(
            "★★ 未收到三十六點的**有效門檻**（Layer 1／Layer 2 取嚴後的值），"
            "生成目標退回全國值。若該計畫區有 Layer 2 加碼，"
            "產出的候選會系統性地低於實際門檻——那正是「不會報錯、會一路走到都委會」"
            "的錯誤型態（善化案 06R2 的 12 個候選即為 12.93% vs 門檻 15%）。"
        )
    else:
        notes.append(
            f"生成目標瞄準**有效門檻**：三十六點 {float(eff_pg):.1%}"
            + (f"、三十四點 {float(eff_pub):.1%}" if eff_pub is not None else "")
            + "（Layer 1／Layer 2 取嚴後）。"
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

    for entry_t, form, block_area, park_position, det_form in itertools.product(
        entries, forms, block_areas, park_positions, detention_forms
    ):
        combos += 1
        out = _build_one(
            site, context, rules, access,
            entry_t=entry_t,
            form=form,
            block_area=block_area,
            park_position=park_position,
            road_orientation=road_orientation,
            detention_form=det_form,
            target_zone=target_zone,
            eff_park_green_ratio=eff_pg,
            eff_public_ratio=eff_pub,
            substitute_land_ratio=substitute_land_ratio,
            building_coverage_pct=building_coverage_pct,
            floor_area_ratio_pct=floor_area_ratio_pct,
        )
        if isinstance(out, str):
            _bump(rejections, out)
            continue
        parcels, prm = out
        sig = tuple(sorted((pp.use, pp.geom.wkt) for pp in parcels))
        tag = (
            f"出入口{entry_t:g}/{form}/{block_area:g}㎡/公園{park_position}/滯洪{det_form}"
        )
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
    "greenbelt_apron",
    "snap_to_cardinal",
    "offset_inward",
    "resolve_access",
    "cut_piece",
]
