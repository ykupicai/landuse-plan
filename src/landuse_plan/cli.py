# -*- coding: utf-8 -*-
"""命令列入口。

用法（系統 Python 3.14）：
  python -X utf8 -m landuse_plan.cli --source synthetic:100 --case 骨架驗證
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .paths import DataPathError
from .pipeline import plan_case

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="土地使用計畫產線")
    ap.add_argument("--source", required=True, help="基地來源；ticket 01 僅支援 synthetic:<邊長>")
    ap.add_argument("--case", required=True, help="案名，決定輸出資料夾")
    ap.add_argument("--out", default=None, help="輸出目錄（預設 outputs/<案名>）")
    ap.add_argument("--target-zone", default="住宅區", choices=["住宅區", "工業區"])
    ap.add_argument(
        "--substitute-land-m2", type=float, default=0.0, help="代用地面積（位於申請範圍外）"
    )
    ap.add_argument(
        "--skip-path-check",
        action="store_true",
        help="略過資料層路徑硬檢查（僅供合成基地測試；正式執行不得使用）",
    )
    args = ap.parse_args(argv)

    out_dir = Path(args.out) if args.out else REPO_ROOT / "outputs" / args.case
    try:
        xlsx = plan_case(
            args.source,
            args.case,
            out_dir,
            check_paths=not args.skip_path_check,
            target_zone=args.target_zone,
            substitute_land_area_m2=args.substitute_land_m2,
        )
    except DataPathError as e:
        print(f"[硬停] {e}", file=sys.stderr)
        return 2

    print(f"完成：{xlsx}")
    print(f"狀態：{out_dir / 'run_state.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
