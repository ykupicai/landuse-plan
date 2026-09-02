# -*- coding: utf-8 -*-
"""命令列入口。

用法（系統 Python 3.14）：
  python -X utf8 -m landuse_plan.cli --source synthetic:100 --case 骨架驗證
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .generate import AccessRequiredError, GenerationError
from .paths import DataPathError
from .pipeline import plan_case

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="土地使用計畫產線")
    ap.add_argument("--source", required=True, help="基地來源：synthetic:<邊長>、.shp／.gpkg（可用 `路徑::圖層名` 指定圖層）")
    ap.add_argument("--case", required=True, help="案名，決定輸出資料夾")
    ap.add_argument("--out", default=None, help="輸出目錄（預設 outputs/<案名>）")
    ap.add_argument("--target-zone", default="住宅區", choices=["住宅區", "工業區"])
    ap.add_argument(
        "--substitute-land-m2", type=float, default=0.0, help="代用地面積（位於申請範圍外）"
    )
    # ── 生成參數（spec User Story 19：調整生成參數而不用改程式）
    #
    # ★ ticket 06R 換掉了掃描維度。舊旗標 `--block-depths`（街廓目標深度）與
    #   `--road-tiers`（道路層級寬度檔位）已移除：它們是「對最小外接矩形遞迴切分」
    #   這個**被使用者否決的骨幹**的參數，不是可調參數。道路層級寬度改為單一組，
    #   登錄在 `config/rules/公設配置策略.yaml`（要改用 --siting-rules 換整份 YAML）。
    ap.add_argument(
        "--entry-positions",
        default=None,
        metavar="0.3,0.5,0.7",
        help="出入口沿主要臨路段的位置比例檔位，逗號分隔，須落在 (0,1) 開區間。"
        "撞到「出入口位置拉不出主要道路」時調這個",
    )
    ap.add_argument(
        "--road-forms",
        default=None,
        metavar="單一脊線,環路",
        help="主要道路型式檔位，逗號分隔（單一脊線／環路）",
    )
    ap.add_argument(
        "--block-areas",
        default=None,
        metavar="7000,11000",
        help="街廓目標**面積**檔位（平方公尺），逗號分隔。"
        "撞到「路網無交叉」或道路率偏低時調這個（改小可排出更多分支）",
    )
    ap.add_argument(
        "--road-orientation",
        default=None,
        choices=["主導邊界", "正向", "順基地軸"],
        help="道路方位基準。**預設主導邊界**（使用者 2026-09-02 定案：真正的依據是"
        "「道路多與基地邊界平行」；2026-09-01 的「正東西南北向」是使用者對這件事的"
        "近似描述。實案量測：對主導邊界方向的加權偏差 4.61°，對正向 8.30°）。"
        "provenance 為使用者專業判斷級，優先於產線的設計判斷。"
        "`正向` 與 `順基地軸`（06R 的行為，主軸沿出入口的內向法向）保留以供切回"
        "與對照；切回時在方案 params 與 run_state 留痕，不是安靜切換",
    )
    ap.add_argument(
        "--park-positions",
        default=None,
        metavar="鄰既有社區,中央",
        help="鄰里公園位置檔位，逗號分隔（鄰既有社區／中央）",
    )
    ap.add_argument(
        "--assume-access",
        default=None,
        metavar="方位",
        help="★ **宣告**假設出入口方位（北／東北／東…），僅供合成基地測試。"
        "生成器在無有效臨路段時**硬錯**（判讀層可以降級留痕，生成器不能在不知道"
        "出入口在哪的情況下配置路網）；本旗標是唯一的宣告式逃生門，"
        "會寫進方案 params 與 run_state，並標明輸出不得送審",
    )
    ap.add_argument("--siting-rules", default=None, help="改用另一份配置規則 YAML")
    ap.add_argument(
        "--substitute-land-ratio",
        type=float,
        default=None,
        help="代用地占申請變更總面積之比例（預設 0.05；三十四點 40%% 之內的強制下限）",
    )
    ap.add_argument(
        "--building-coverage",
        type=float,
        default=None,
        help="建蔽率%%。申請人擬訂之管制要點值，非由配置推算；缺值三十九點無法判定",
    )
    ap.add_argument(
        "--floor-area-ratio",
        type=float,
        default=None,
        help="容積率%%。同上，為案件層級輸入",
    )
    ap.add_argument(
        "--plan-category",
        default=None,
        choices=[
            "直轄市計畫",
            "省轄市計畫",
            "縣轄市計畫",
            "鄉街計畫",
            "鎮計畫",
            "特定區計畫",
        ],
        help="都市計畫種類。決定十二Ⅰ 的最小面積門檻：前三者 ≥3 公頃、後三者 ≥5 公頃。"
        "★ 本產線刻意**不推**這個值——計畫種類載於計畫書，計畫區名看不出來"
        "（如「善化都市計畫」原為鎮計畫，縣市合併後未必重新指定），"
        "推錯會讓 4 公頃的特定區計畫案被 3 公頃門檻放行（假性通過）",
    )
    # ── 案件層級的法定擬制／但書／主張。三者語意不同，旗標也分開（見 seams.py）。
    ap.add_argument(
        "--area-exemption",
        default=None,
        metavar="款次描述",
        help="十二Ⅱ 面積門檻例外之**主張**（如「四周為 8 公尺以上計畫道路阻隔」）。"
        "例外之認定屬都委會裁量，產線不會因主張而判通過，只會轉為待人工確認",
    )
    ap.add_argument(
        "--setback-required-boundaries",
        type=int,
        default=None,
        metavar="N",
        help="二十六點**須設置**隔離綠地或退縮建築之毗鄰邊界段數。"
        "0 ＝ 全部邊界皆屬但書豁免（面臨公共水域或永久性公共綠地空地）；"
        "N>0 ＝ 有 N 段須設置。刻意用計數不用是非值——「任一側臨河即豁免」"
        "會讓三面臨農業區、完全沒退縮的方案通過",
    )
    ap.add_argument(
        "--connection-severed-by-road",
        dest="connection_severed",
        action="store_const",
        const=True,
        default=None,
        help="十三後段之**事實認定**：基地為既成道路或都市計畫道路分隔者，"
        "視同完整連接（不受連接部分 ≥30 公尺拘束）",
    )
    ap.add_argument(
        "--no-osm",
        dest="use_osm",
        action="store_false",
        default=True,
        help="停用 OSM（Overpass）查詢。★ 停用等於放棄現況街道名稱／層級與綠道"
        "（藍綠帶串聯對象）的判讀；本機「市區道路（路街／巷弄）」圖層在部分地區"
        "為 0 筆（善化一帶實測即是），**不可**據以判定「無既有街道」。"
        "停用會寫進 notes 與 run_state，不是安靜跳過",
    )
    ap.add_argument(
        "--osm-refresh",
        action="store_true",
        help="強制重新向 Overpass 取得 OSM，覆寫案件快取"
        "（`artifacts/osm_overpass.json`）。預設會用快取，讓同一案件重跑可複現"
        "——Overpass 不穩，不快取則兩次跑可能一次有綠道、一次沒有。"
        "本次取得失敗時會回退用舊快取並在 osm_status 留痕",
    )
    ap.add_argument(
        "--skip-path-check",
        action="store_true",
        help="略過資料層路徑硬檢查（僅供合成基地測試；正式執行不得使用）",
    )
    args = ap.parse_args(argv)

    gen_params: dict = {}
    if args.entry_positions:
        gen_params["entry_positions"] = [
            float(x) for x in args.entry_positions.split(",") if x.strip()
        ]
    if args.road_forms:
        gen_params["road_forms"] = [x.strip() for x in args.road_forms.split(",") if x.strip()]
    if args.block_areas:
        gen_params["block_areas_m2"] = [
            float(x) for x in args.block_areas.split(",") if x.strip()
        ]
    if args.park_positions:
        gen_params["park_positions"] = [
            x.strip() for x in args.park_positions.split(",") if x.strip()
        ]
    if args.road_orientation:
        gen_params["road_orientation"] = args.road_orientation
    if args.assume_access:
        gen_params["assumed_access"] = args.assume_access
    if args.siting_rules:
        gen_params["siting_rules_path"] = Path(args.siting_rules)

    out_dir = Path(args.out) if args.out else REPO_ROOT / "outputs" / args.case
    try:
        xlsx = plan_case(
            args.source,
            args.case,
            out_dir,
            check_paths=not args.skip_path_check,
            target_zone=args.target_zone,
            substitute_land_area_m2=args.substitute_land_m2,
            substitute_land_ratio=args.substitute_land_ratio,
            building_coverage_pct=args.building_coverage,
            floor_area_ratio_pct=args.floor_area_ratio,
            plan_category=args.plan_category,
            area_exemption=args.area_exemption,
            setback_required_boundary_count=args.setback_required_boundaries,
            connection_severed_by_road=args.connection_severed,
            gen_params=gen_params or None,
            use_osm=args.use_osm,
            osm_refresh=args.osm_refresh,
        )
    except DataPathError as e:
        print(f"[硬停] {e}", file=sys.stderr)
        return 2
    except AccessRequiredError as e:
        # ★ 與「所有候選都被淘汰」不是同一件事：這是**配置的前提不成立**
        #   （不知道出入口在哪）。混為一句話會讓使用者去調參數，而參數沒有問題。
        print(f"[硬錯・無有效臨路段] {e}", file=sys.stderr)
        return 4
    except GenerationError as e:
        # 訊息內含淘汰統計與可直接照做的參數建議
        print(f"[生不出候選] {e}", file=sys.stderr)
        return 3

    print(f"完成：{xlsx}")
    print(f"狀態：{out_dir / 'run_state.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
