# -*- coding: utf-8 -*-
"""畸零地處理 — 銳角尖端以直線弦切除、剔除寬度不足的細條。

技法沿用 `大量圖資轉換工具/scripts/split_road.py`（布袋考試潭段306 案，2026-08-02）。
依 CLAUDE.md 二節「跨 repo 一律 subprocess ＋ 檔案交換，不 import」，此處為**移植**
而非引用；原檔唯讀不動。

## 為什麼這件事不能省

差集／buffer／simplify 的數值產物肉眼看不見、面積趨近零，但**距離測試照樣命中**，
而留設義務的判定正是靠距離測試。見衍古
`01_AI協作共用知識/50_Lessons/幾何差集的隱形產物會翻轉法律判定.md`：布袋306 一案
連中三個，一條 0.49 ㎡／44 公尺（寬約 1 公分）的細縫，讓整條南界從「免留設」翻成
「應留設」，多劃 44 公尺綠帶——使用者看圖才抓到，程式全程沒有任何錯誤訊息。

該教訓的通則：**法律判定用的距離測試，前面必須有「實體寬度」過濾**
（侵蝕測試、負 buffer、面積門檻擇一）。本模組提供該過濾。

## 本模組的額外紀律：不丟棄面積

切下來的碎片一律**回傳**，由呼叫端併入相鄰用地。理由是 `metrics.metrics_from_layout`
有分區面積總和不變式檢查（`AreaClosureError`）——靜靜地把碎片丟掉會讓總和短少，
而那個檢查存在的目的正是抓這件事。**不要為了讓它過而放寬容差。**

## 與 split_road.py 的一處刻意差異

`interior_angles` 原版以 `acos` 取兩邊夾角，該值對**凹（reflex）頂點**回傳的是
360° 減內角。一個 300° 的凹角會被算成 60°，若門檻設 60° 以上就會被誤判成銳角尖端
而遭切除。本模組改以有向面積（cross/dot 的 atan2）取真內角，凹頂點回傳 >180°，
永遠不會被誤認為尖端。這是嚴格較安全的方向：只會少切，不會多切。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

from shapely import make_valid
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient

# 面積小於此值的幾何視為數值殘渣，不再追究其形狀。
_EPS_AREA = 1e-6


def parts_of(geom: BaseGeometry) -> list[Polygon]:
    """把 Polygon / MultiPolygon / GeometryCollection 攤平成 Polygon 清單。"""
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    out: list[Polygon] = []
    for g in getattr(geom, "geoms", ()):
        out.extend(parts_of(g))
    return out


def sorted_parts(geom: BaseGeometry) -> list[Polygon]:
    """攤平並以座標排序 —— **確定性**所需。

    GEOS 的 union/difference 不保證輸出零件順序穩定，下游若依序取用（例如「取第一塊
    當公園」）就會變成不確定。所有依序取用之處一律先過這個函式。
    """
    return sorted(
        parts_of(geom),
        key=lambda p: (
            round(p.bounds[0], 6),
            round(p.bounds[1], 6),
            round(p.bounds[2], 6),
            round(p.bounds[3], 6),
            round(p.area, 6),
        ),
    )


def interior_angles(poly: Polygon) -> list[float]:
    """外環各頂點的**真內角**（度），順序同 `orient(poly).exterior.coords[:-1]`。

    凹頂點回傳 >180°（見模組 docstring 的刻意差異說明）。
    """
    ring = orient(poly, sign=1.0).exterior  # 逆時針
    cs = list(ring.coords)[:-1]
    n = len(cs)
    out: list[float] = []
    for i in range(n):
        a, p, c = cs[(i - 1) % n], cs[i], cs[(i + 1) % n]
        vin = (p[0] - a[0], p[1] - a[1])
        vout = (c[0] - p[0], c[1] - p[1])
        if math.hypot(*vin) < 1e-9 or math.hypot(*vout) < 1e-9:
            out.append(180.0)
            continue
        cross = vin[0] * vout[1] - vin[1] * vout[0]
        dot = vin[0] * vout[0] + vin[1] * vout[1]
        turn = math.degrees(math.atan2(cross, dot))  # 左轉為正
        out.append(180.0 - turn)
    return out


def _oriented_coords(poly: Polygon) -> list[tuple[float, float]]:
    return list(orient(poly, sign=1.0).exterior.coords)[:-1]


def trim_spikes(
    poly: Polygon,
    *,
    min_angle_deg: float = 45.0,
    max_span: int = 6,
    max_cut_frac: float = 0.08,
    max_rounds: int = 8,
) -> tuple[Polygon, list[Polygon], list[str]]:
    """內角 < `min_angle_deg` 的尖端以**直線弦**切除。

    回傳 `(整理後多邊形, 切下的碎片, 註記)`。碎片必須由呼叫端併入相鄰用地。

    三個踩過的坑（原文見 split_road.py docstring）：

    - 只切尖端那一個三角形會讓**相鄰頂點變得更尖**（布袋306 實測：V05 由 97.8° 變
      16.8°）。必須搜尋一條**跨越整個尖端**的弦，在既有頂點間連直線、取切除面積
      最小者。
    - 判斷條件是「**目標**銳角消失且沒生出新銳角」，不是「切完全域無銳角」——
      有兩處銳角時後者永遠不成立，兩處都切不掉。
    - 退化針尖（0°）面積本來就是 0，切除條件不可要求 `lost > 0`。
    """
    notes: list[str] = []
    cut: list[Polygon] = []
    if poly.is_empty or poly.geom_type != "Polygon":
        return poly, cut, notes
    if poly.interiors:
        # 有洞的街廓不做尖端切除：弦切除只處理外環，對帶洞幾何會改變洞的關係。
        notes.append("街廓含內環（洞），略過銳角弦切除")
        return poly, cut, notes

    stuck: set[tuple[float, float]] = set()

    def key(p) -> tuple[float, float]:
        return (round(p[0], 3), round(p[1], 3))

    for _ in range(max_rounds):
        cs = _oriented_coords(poly)
        n = len(cs)
        if n < 4:
            break
        angs = interior_angles(poly)
        bad = [i for i, t in enumerate(angs) if t < min_angle_deg and key(cs[i]) not in stuck]
        if not bad:
            break
        k = bad[0]
        old_bad = {key(p) for p, t in zip(cs, angs) if t < min_angle_deg}
        best: tuple[float, Polygon] | None = None
        for span in range(2, max_span + 1):
            for off in range(1, span):
                idx = [((k - off) + t) % n for t in range(span, n + 1)]
                if len(idx) < 3:
                    continue
                cand = make_valid(Polygon([cs[t] for t in idx]))
                if cand.geom_type != "Polygon" or cand.is_empty:
                    continue
                if not cand.within(poly.buffer(1e-6)):
                    continue
                lost = poly.area - cand.area
                # ★ 不要求 lost > 0：退化針尖面積本來就是 0
                if lost < -1e-6 or lost > poly.area * max_cut_frac:
                    continue
                c_cs = _oriented_coords(cand)
                new_bad = {
                    key(p)
                    for p, t in zip(c_cs, interior_angles(cand))
                    if t < min_angle_deg
                }
                # ★ 目標銳角須消失，且不得生出「原本沒有」的新銳角
                if key(cs[k]) in new_bad or not new_bad <= (old_bad - {key(cs[k])}):
                    continue
                if best is None or lost < best[0]:
                    best = (lost, cand)
        if best is None:
            notes.append(f"頂點（{angs[k]:.1f}°）找不到可切之弦，保留原狀")
            stuck.add(key(cs[k]))
            continue
        piece = make_valid(poly.difference(best[1]))
        cut += [p for p in sorted_parts(piece) if p.area > _EPS_AREA]
        poly = best[1]

    return poly, cut, notes


def has_min_width(geom: BaseGeometry, min_width_m: float) -> bool:
    """侵蝕測試：幾何**某處**是否具備至少 `min_width_m` 的實體寬度。

    這是〈幾何差集的隱形產物會翻轉法律判定〉要求的「實體寬度過濾」。
    `buffer(-w/2)` 侵蝕後為空，代表整塊都比 w 窄。
    """
    if geom is None or geom.is_empty or min_width_m <= 0:
        return not (geom is None or geom.is_empty)
    return not geom.buffer(-min_width_m / 2.0).is_empty


def is_sliver(geom: BaseGeometry, *, min_width_m: float, min_area_m2: float) -> bool:
    """細條判定：寬度不足**或**面積不足。兩個條件都要，缺一不可。

    只看面積會漏掉「面積夠大但像麵條」的長細條；只看寬度會漏掉「有個小胖點但整體
    是碎屑」的殘渣。布袋306 的 0.49 ㎡／44 公尺細縫兩者皆中。
    """
    if geom is None or geom.is_empty:
        return True
    if geom.area < min_area_m2:
        return True
    return not has_min_width(geom, min_width_m)


@dataclass(frozen=True)
class HygieneResult:
    """畸零地處理結果。`kept` 與 `offcuts` 的面積和必為輸入面積和（不丟棄面積）。"""

    kept: tuple[Polygon, ...]
    offcuts: tuple[Polygon, ...]
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def offcut_area_m2(self) -> float:
        return sum(p.area for p in self.offcuts)


def clean_blocks(
    blocks: Sequence[Polygon],
    *,
    min_width_m: float,
    min_area_m2: float,
    min_angle_deg: float,
) -> HygieneResult:
    """對一組街廓做畸零地處理。

    順序刻意是「先切尖端、再判細條」：弦切除會把尖端變成碎片，而碎片本身多半是
    細條；反過來做會先把整塊尖角街廓判成細條而整塊剔除，剔掉的是可用地。
    """
    kept: list[Polygon] = []
    offcuts: list[Polygon] = []
    notes: list[str] = []

    for blk in sorted_parts_list(list(blocks)):
        if blk.is_empty:
            continue
        trimmed, cuts, ns = trim_spikes(blk, min_angle_deg=min_angle_deg)
        notes.extend(ns)
        offcuts.extend(cuts)
        for part in sorted_parts(trimmed):
            if is_sliver(part, min_width_m=min_width_m, min_area_m2=min_area_m2):
                offcuts.append(part)
            else:
                kept.append(part)

    return HygieneResult(
        kept=tuple(sorted_parts_list(kept)),
        offcuts=tuple(sorted_parts_list(offcuts)),
        notes=tuple(notes),
    )


def sorted_parts_list(polys: Sequence[Polygon]) -> list[Polygon]:
    return sorted(
        polys,
        key=lambda p: (
            round(p.bounds[0], 6),
            round(p.bounds[1], 6),
            round(p.bounds[2], 6),
            round(p.bounds[3], 6),
            round(p.area, 6),
        ),
    )


__all__ = [
    "parts_of",
    "sorted_parts",
    "sorted_parts_list",
    "interior_angles",
    "trim_spikes",
    "has_min_width",
    "is_sliver",
    "clean_blocks",
    "HygieneResult",
]
