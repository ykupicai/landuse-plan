# -*- coding: utf-8 -*-
"""plan_case 總入口 — 串起四個接縫，逐階段 checkpoint。

這一層只做編排，不做判斷。任何「怎麼算」「怎麼判」的邏輯放進 metrics / evaluate，
不要沉澱在這裡——否則它會變成第五個沒有測試的接縫。
"""
from __future__ import annotations

from pathlib import Path

from .context import build_context
from .evaluate import evaluate
from .generate import generate
from .metrics import metrics_from_layout
from .paths import DataPaths, load_data_paths
from .report import write_comparison
from .rules import load_ruleset
from .runstate import RunState
from .site import read_site


def plan_case(
    source: str,
    case: str,
    out_dir: Path,
    *,
    paths: DataPaths | None = None,
    check_paths: bool = True,
    target_zone: str = "住宅區",
    substitute_land_area_m2: float = 0.0,
) -> Path:
    """跑一次完整產線，回傳方案比較表的路徑。"""
    out_dir = Path(out_dir)
    state = RunState.load_or_create(case, out_dir)

    if paths is None and check_paths:
        paths = load_data_paths()  # 缺圖層即硬停

    site = read_site(source)
    state.done("read_site", {"source": site.source, "area_m2": round(site.area_m2, 2)})

    context = build_context(site, paths)
    for n in context.notes:
        state.warn(n)
    state.done("build_context", {"zone_source": context.zone_source})

    layouts = list(generate(site, context))
    state.done("generate", {"count": len(layouts)})

    ruleset = load_ruleset(plan_area=context.plan_area)
    if ruleset.layer2_missing:
        state.warn(
            f"Layer 2 未建檔（{context.plan_area or '計畫區未判定'}）：Gate 結果僅供參考"
        )

    rows = []
    for layout in layouts:
        metrics = metrics_from_layout(
            layout,
            site.area_m2,
            context,
            substitute_land_area_m2=substitute_land_area_m2,
            target_zone=target_zone,
        )
        rows.append((layout, evaluate(metrics, ruleset)))
    state.done("evaluate", {"evaluated": len(rows)})

    xlsx = write_comparison(
        out_dir / "方案比較表.xlsx",
        rows,
        site_area_m2=site.area_m2,
        ruleset_desc=f"{ruleset.法源}（{ruleset.法源版本}）",
    )
    state.done("report", {"comparison": str(xlsx)})
    return xlsx
