# -*- coding: utf-8 -*-
"""plan_case 總入口 — 串起四個接縫，逐階段 checkpoint 並可續跑。

這一層只做編排，不做判斷。任何「怎麼算」「怎麼判」的邏輯放進 metrics / evaluate，
不要沉澱在這裡——否則它會變成第五個沒有測試的接縫。

★ 續跑的前提是**輸入指紋相符**。換了基地、換了目標分區、換了代用地面積卻沿用舊
  checkpoint，會拿舊結果配新標題——那是無聲錯誤。指紋不符時自動重跑，不是報錯，
  但會在 run_state 留下紀錄。
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

from shapely import wkt as _wkt

from .context import build_context
from .evaluate import evaluate
from .generate import generate_with_report
from .metrics import metrics_from_layout
from .paths import DataPaths, load_data_paths
from .readmap import write_reading_map
from .reading import (
    longest_access_frontage,
    read_surroundings,
    reading_from_dict,
    reading_to_dict,
    write_reading_json,
)
from .report import write_comparison, write_site_analysis
from .rules import load_ruleset
from .runstate import RunState
from .seams import Anchor, Context, Layout, Parcel, Site
from .site import read_site

_ARTIFACTS = "artifacts"


def _fingerprint(**kwargs) -> str:
    raw = json.dumps(kwargs, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _art(out_dir: Path, name: str) -> Path:
    p = out_dir / _ARTIFACTS / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _save_site(out_dir: Path, site: Site) -> None:
    _art(out_dir, "site.json").write_text(
        json.dumps(
            {"wkt": site.geom.wkt, "area_m2": site.area_m2, "source": site.source, "crs": site.crs},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _load_site(out_dir: Path) -> Site:
    d = json.loads(_art(out_dir, "site.json").read_text(encoding="utf-8"))
    return Site(geom=_wkt.loads(d["wkt"]), area_m2=d["area_m2"], source=d["source"], crs=d["crs"])


def _save_context(out_dir: Path, ctx: Context) -> None:
    _art(out_dir, "context.json").write_text(
        json.dumps(
            {
                "plan_area": ctx.plan_area,
                "plan_no": ctx.plan_no,
                "plan_category": ctx.plan_category,  # 十二點 3／5 公頃門檻的分支依據
                "zone_source": ctx.zone_source,
                "neighbor_zones": [dict(z) for z in ctx.neighbor_zones],
                "anchors": [
                    {"kind": a.kind, "wkt": a.geom.wkt, "name": a.name} for a in ctx.anchors
                ],
                "slope_pct": ctx.slope_pct,
                "slope_source": ctx.slope_source,
                "notes": list(ctx.notes),
                # ★ ticket 04b：判讀必須進 checkpoint。少存它，續跑時 06R 會拿到
                #   「周邊查無條件」的假結果——與 neighbor_zones／anchors 同一種
                #   靜默歸零。含幾何（reading_from_dict 可完整還原）。
                "reading": reading_to_dict(ctx.reading) if ctx.reading is not None else None,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _load_context(out_dir: Path) -> Context:
    d = json.loads(_art(out_dir, "context.json").read_text(encoding="utf-8"))
    raw_reading = d.get("reading")
    return Context(
        plan_area=d["plan_area"],
        plan_no=d["plan_no"],
        # .get()：舊 checkpoint 沒有這個鍵。缺鍵時為 None ＝ 未判定，十二點回
        # 「未完成判定」——比沿用預設值誠實。
        plan_category=d.get("plan_category"),
        zone_source=d["zone_source"],
        neighbor_zones=tuple(d.get("neighbor_zones") or ()),
        anchors=tuple(
            Anchor(kind=a["kind"], geom=_wkt.loads(a["wkt"]), name=a["name"])
            for a in (d.get("anchors") or ())
        ),
        slope_pct=d["slope_pct"],
        slope_source=d["slope_source"],
        notes=tuple(d["notes"]),
        reading=reading_from_dict(raw_reading) if raw_reading else None,
    )


def _save_layouts(out_dir: Path, layouts: list[Layout]) -> None:
    _art(out_dir, "layouts.json").write_text(
        json.dumps(
            [
                {
                    "layout_id": l.layout_id,
                    "params": l.params,
                    "parcels": [
                        {"use": p.use, "wkt": p.geom.wkt, "area_m2": p.area_m2} for p in l.parcels
                    ],
                }
                for l in layouts
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _load_layouts(out_dir: Path) -> list[Layout]:
    data = json.loads(_art(out_dir, "layouts.json").read_text(encoding="utf-8"))
    return [
        Layout(
            layout_id=d["layout_id"],
            params=d["params"],
            parcels=tuple(
                Parcel(use=p["use"], geom=_wkt.loads(p["wkt"]), area_m2=p["area_m2"])
                for p in d["parcels"]
            ),
        )
        for d in data
    ]


def plan_case(
    source: str,
    case: str,
    out_dir: Path,
    *,
    paths: DataPaths | None = None,
    check_paths: bool = True,
    target_zone: str = "住宅區",
    substitute_land_area_m2: float = 0.0,
    substitute_land_ratio: float | None = None,
    building_coverage_pct: float | None = None,
    floor_area_ratio_pct: float | None = None,
    # 都市計畫種類（十二Ⅰ 的 3／5 公頃分支）。**案件層級輸入，產線刻意不推**——
    # 計畫種類載於計畫書，計畫區名看不出來。給值時覆寫 context 的判定。
    plan_category: str | None = None,
    # 案件層級的法定擬制／但書／主張。三者語意不同，見 seams.LayoutMetrics 的註解。
    area_exemption: str | None = None,
    setback_required_boundary_count: int | None = None,
    connection_severed_by_road: bool | None = None,
    gen_params: dict | None = None,
    # ticket 04b：是否查 OSM（現況街道名稱／層級、綠道）。正式執行請維持 True；
    # 設 False 僅供離線測試，且 read_surroundings 會在 notes 與 run_state 留痕，
    # 不是安靜跳過。
    use_osm: bool = True,
    # OSM 回應按案件快取於 `artifacts/osm_overpass.json`：Overpass 是不穩定的外部
    # 服務，不快取則同一案件重跑可能一次有綠道、一次沒有（而「沒有」是降級不是
    # 事實）。`osm_refresh=True` 強制重取；取得失敗會回退用舊快取並留痕。
    osm_refresh: bool = False,
    resume: bool = True,
) -> Path:
    """跑一次完整產線，回傳方案比較表的路徑。"""
    out_dir = Path(out_dir)
    state = RunState.load_or_create(case, out_dir)

    fp = _fingerprint(
        source=source,
        target_zone=target_zone,
        substitute_land_area_m2=substitute_land_area_m2,
        substitute_land_ratio=substitute_land_ratio,
        building_coverage_pct=building_coverage_pct,
        floor_area_ratio_pct=floor_area_ratio_pct,
        area_exemption=area_exemption,
        setback_required_boundary_count=setback_required_boundary_count,
        connection_severed_by_road=connection_severed_by_road,
        gen_params=gen_params,
    )
    if state.fingerprint and state.fingerprint != fp:
        state.reset(f"輸入已變更（指紋 {state.fingerprint} → {fp}），捨棄舊 checkpoint 重跑")
    state.fingerprint = fp

    if paths is None and check_paths:
        paths = load_data_paths()  # 缺圖層／缺輔助檔／直譯器失效即硬停
        state.data["圖資版本"] = paths.versions()
    elif not check_paths:
        state.warn(
            "本次執行略過資料層硬檢查（--skip-path-check）：未驗證圖資版本與可用性，"
            "輸出不得用於送審"
        )

    def can_skip(stage: str) -> bool:
        return resume and stage in state.completed

    # ── read_site
    if can_skip("read_site"):
        site = _load_site(out_dir)
    else:
        site = read_site(source)
        _save_site(out_dir, site)
        state.done("read_site", {"source": site.source, "area_m2": round(site.area_m2, 2)})

    # ── build_context
    if can_skip("build_context"):
        context = _load_context(out_dir)
    else:
        context = build_context(site, paths)

        # ── ticket 04b：基地周邊條件判讀（對位之上的解讀層）
        #
        # ★ 為什麼在這裡呼叫、而不是在 build_context() 裡面：判讀要打 Overpass
        #   （OSM），而 ticket 04 的對位測試必須維持離線、確定性、不看網路臉色。
        #   判讀本身的離線測試以注入 fetcher 的方式做（見 reading.read_osm）。
        reading = read_surroundings(
            site,
            paths,
            use_osm=use_osm,
            osm_cache=_art(out_dir, "osm_overpass.json"),
            osm_refresh=osm_refresh,
        )
        context = dataclasses.replace(context, reading=reading)
        for n in reading.notes:
            state.warn(n)
        for dg in reading.degradations:
            state.warn(f"⚠ 判讀降級：{dg}（本次判讀少做了這一項，不得視為「周邊查無」）")

        for n in context.notes:
            state.warn(n)
        _save_context(out_dir, context)
        reading_json = write_reading_json(_art(out_dir, "reading.json"), reading)
        reading_map = write_reading_map(
            out_dir / "基地周邊條件判讀.svg", reading, site.geom,
            title=f"{case}　基地周邊條件判讀",
        )
        site_analysis = write_site_analysis(out_dir / "基地分析報告.docx", site, context)
        state.done(
            "build_context",
            {
                "zone_source": context.zone_source,
                "site_analysis": str(site_analysis),
                "判讀圖": str(reading_map),
                "判讀json": str(reading_json),
                # ★ 決定性事實直接落進 run_state，讓「這次跑出來的理解是什麼」
                #   不必開圖也看得到（票的驗收條件：判讀結果寫入 run_state）。
                "判讀": reading_to_dict(reading, with_geometry=False),
            },
        )

    # 都市計畫種類：案件層級輸入覆寫 Context。
    #
    # ★ 產線刻意不推這個值。實測（善化案）：對位正確判出「善化都市計畫」，但
    #   `plan_category` 仍為 None——計畫區名看不出計畫種類（善化原為鎮計畫，
    #   臺南縣市合併後計畫本身未必重新指定）。硬推的風險是把 4 公頃的特定區計畫案
    #   （門檻 5 公頃）用 3 公頃門檻放行，方向是假性通過。
    #   沒給值時十二點回「未完成判定」，比推錯誠實。
    if plan_category:
        context = dataclasses.replace(context, plan_category=plan_category)
        state.data["都市計畫種類"] = f"{plan_category}（案件層級輸入，非產線推定）"

    # ── generate
    if can_skip("generate"):
        layouts = _load_layouts(out_dir)
    else:
        # ★ target_zone 必須傳進生成器：三十四點的公設下限依變更後分區而異
        #   （住宅區 40%、工業區 30%）。不傳的話工業區案會照住宅區的 40% 生成，
        #   多劃的一成公設不加分（spec），純粹是白白吃掉可建築土地。
        gp = dict(gen_params or {})
        gp["target_zone"] = target_zone
        if substitute_land_ratio is not None:
            gp["substitute_land_ratio"] = substitute_land_ratio
        elif substitute_land_area_m2 > 0 and site.area_m2 > 0:
            gp["substitute_land_ratio"] = substitute_land_area_m2 / site.area_m2
        gp["building_coverage_pct"] = building_coverage_pct
        gp["floor_area_ratio_pct"] = floor_area_ratio_pct
        # ★★ 生成目標必須瞄準 **Layer 1／Layer 2 取嚴後的有效門檻**。
        #
        #   善化案的 06R2 候選三十六點實得 12.93%——過全國的 10%、
        #   **12/12 不過 Layer 2 的 15%**。生成器照全國值瞄準時，
        #   三個比例照樣算得出來、也不會報錯，錯誤會一路走到都委會。
        #   `evaluate()` 維持純函數、生成器也不載入判準，所以有效門檻在**這裡**
        #   自取嚴後的 ruleset 取出、以生成參數傳下去。
        _rs = load_ruleset(plan_area=context.plan_area)
        for key, rid in (
            ("effective_park_green_ratio", "park_green_ratio"),
            ("effective_public_ratio", "public_facility_total_ratio"),
        ):
            r = _rs.by_id(rid)
            if r is not None:
                th = r.threshold_for(target_zone)
                if th is not None:
                    gp[key] = float(th)
                    state.data.setdefault("生成目標_有效門檻", {})[rid] = {
                        "門檻": float(th),
                        "來源": r.門檻來源 or "Layer 1（全國）",
                    }
        layouts, gen_report = generate_with_report(site, context, gp)
        assumed = layouts[0].params["代用地比例_假設"] if layouts else None
        if assumed and substitute_land_area_m2 <= 0:
            state.warn(
                f"生成時假設代用地佔申請變更總面積 {assumed:.1%}（三十四點「其中代用地"
                f"≥5%」為 40% 之內的強制下限）。本次未輸入實際代用地面積，"
                "範圍內公設僅瞄準 (40% − 代用地比例)；**代用地須實際取得並登載**，"
                "否則三十四點與代用地比例兩項都會不通過。"
            )
        if building_coverage_pct is None or floor_area_ratio_pct is None:
            state.warn(
                "未提供建蔽率／容積率：這兩個值是計畫書「土地使用分區管制要點」的"
                "規劃決定，非由配置幾何推算，須由案件層級輸入。"
                "缺值會使三十九點「未完成判定」，進而使每個候選的 Gate 結論"
                "都停在「未完成判定」。"
            )
        first = layouts[0].params if layouts else {}
        if first.get("出入口_為宣告假設"):
            state.warn(
                "★★ 本次以**宣告的假設出入口**生成（`--assume-access`），非判讀量得："
                f"{first.get('出入口_依據', '')} **輸出不得用於送審。**"
            )
        for lay in layouts:
            for k in (
                "道路率超出合理區間", "滯洪池_偏離臨路段側",
                "⚠道路方位基準已切回", "⚠綠帶收邊排未能成立",
                "⚠綠帶收邊排不平行", "⚠主次要道路未達正向比例",
            ):
                msg = lay.params.get(k)
                if msg:
                    state.warn(f"{lay.layout_id}：{msg}")
        _save_layouts(out_dir, layouts)
        state.done(
            "generate",
            {
                "count": len(layouts),
                "參數組合數": gen_report.combinations,
                "淘汰統計": gen_report.rejections,
                # ★ 票的驗收條件要看得到的量化結果，直接落進 run_state：
                #   不必開 xlsx 也能核對道路率、街廓平均面積、層級寬度分布。
                "配置量化": [
                    {
                        "id": lay.layout_id,
                        "掃描組合": lay.params.get("掃描組合"),
                        "道路率": lay.params.get("道路率"),
                        "街廓數": lay.params.get("街廓數"),
                        "街廓平均面積_ha": lay.params.get("街廓平均面積_ha"),
                        "街廓面積區間_m2": lay.params.get("街廓面積區間_m2"),
                        "可建築街廓數": lay.params.get("可建築街廓數"),
                        "可建築街廓平均面積_ha": lay.params.get("可建築街廓平均面積_ha"),
                        "道路層級佔道路面積比": lay.params.get("道路層級佔道路面積比"),
                        "主要道路長度_m": lay.params.get("主要道路長度_m"),
                        "隔離綠帶_佔基地": lay.params.get("隔離綠帶_佔基地"),
                        "道路方位基準": lay.params.get("道路方位基準"),
                        "主次要道路_正向佔長度比": lay.params.get("主次要道路_正向佔長度比"),
                        "道路邊界_正向佔長度比": lay.params.get("道路邊界_正向佔長度比"),
                        "綠帶收邊排_深度_m": lay.params.get("綠帶收邊排_深度_m"),
                        "綠帶收邊排_深度均勻性": lay.params.get("綠帶收邊排_深度均勻性"),
                        "街廓深度_m": lay.params.get("街廓深度_m"),
                        "街廓深寬比": lay.params.get("街廓深寬比"),
                        "滯洪池_最遠距臨路段_m": lay.params.get("滯洪池_最遠距臨路段_m"),
                        "滯洪池_偏離臨路段側面積_m2": lay.params.get(
                            "滯洪池_偏離臨路段側面積_m2"
                        ),
                        "出入口_接觸臨路段長度_m": lay.params.get("出入口_接觸臨路段長度_m"),
                        "公設實際比例_範圍內": lay.params.get("公設實際比例_範圍內"),
                        "公園綠地廣場兒童遊樂場比例": lay.params.get(
                            "公園綠地廣場兒童遊樂場比例"
                        ),
                    }
                    for lay in layouts
                ],
            },
        )
        for n in gen_report.notes:
            state.warn(n)

    # ── evaluate（純函數，重跑成本低，不做 artifact 快取）
    ruleset = load_ruleset(plan_area=context.plan_area)
    if ruleset.layer2_missing:
        state.warn(
            f"Layer 2 未建檔（{context.plan_area or '計畫區未判定'}）：Gate 結果僅供參考"
        )
    else:
        state.data["Layer2"] = {
            "計畫區": context.plan_area,
            "法源": ruleset.layer2_法源,
            "法源出處": ruleset.layer2_法源出處,
            "判準檔": ruleset.layer2_source,
            "取嚴留痕": [f"{rid}：{txt}" for rid, txt in ruleset.layer2_overrides],
        }
        for rid, txt in ruleset.layer2_overrides:
            if "加碼" in txt or "獨立項" in txt:
                state.warn(f"★ Layer 2 生效（{rid}）：{txt}")

    # 代用地：允許以**比例**宣告，不強迫使用者換算成平方公尺。
    #
    # ★ 實測踩過（善化案）：使用者說「代用地以 5%」，換算成 4,226.7815 ㎡ 傳進來，
    #   metrics 再除回基地面積比對 0.05——兩次十進位↔二進位轉換的誤差累積到相對
    #   4e-9，超過 `_REL_TOL`（1e-9），於是一個宣告上剛好 5% 的案子被判不通過。
    #   判準沒錯、使用者輸入也沒錯，是**介面逼人做一次不必要的來回換算**。
    #   以比例宣告時直接由基地面積導出，比較就精確落在門檻上。
    effective_substitute_m2 = substitute_land_area_m2
    if substitute_land_area_m2 <= 0 and substitute_land_ratio is not None:
        effective_substitute_m2 = substitute_land_ratio * site.area_m2
        state.warn(
            f"代用地以比例宣告（{substitute_land_ratio:.2%}），面積由基地面積導出為 "
            f"{effective_substitute_m2:,.2f} ㎡。**代用地須實際取得並登載**，"
            "本值為規劃假設而非既有事實。"
        )

    # ── ticket 04b：十三（連接部分寬度）與十四（聯外道路寬度）的量值來源。
    #
    # 兩者原被 PROJECT_STATUS 列為「無人負責」，實測可得，由判讀產出。
    # ★ 判讀不可用（`reading is None`，例如 --skip-path-check）時一律留 None，
    #   讓對應條文回「未完成判定」——不得以 0 或任何預設值頂替：0 會讓十四點
    #   假性不通過，充足值會讓它假性通過。
    reading = context.reading
    connection_width_m = reading.connection_width_m if reading is not None else None
    access_road_width_m = reading.access_road_width_m if reading is not None else None

    # ── Layer 2 的臨路長度（善化四通 2(3)）。
    #
    # ★ 合格道路的最小寬度**不另建常數**：它就是同一款前半的「寬度 15 公尺以上
    #   計畫道路」，也就是 Layer 2 `access_road_width` 那一條的門檻。
    #   另寫一個 15.0 在程式裡，換計畫區時兩個數字會各自漂移。
    # ★ 只在該計畫區真的有這一條時才量：沒有這條規定的計畫區量了也沒有人用，
    #   而多一個欄位有值會讓人以為它被檢核過。
    access_frontage_length_m = None
    afl_rule = ruleset.by_id("access_frontage_length")
    if afl_rule is not None and reading is not None:
        w_rule = ruleset.by_id("access_road_width")
        min_w = w_rule.threshold_for(target_zone) if w_rule is not None else None
        access_frontage_length_m, afl_basis = longest_access_frontage(
            reading, float(min_w) if min_w is not None else 0.0
        )
        state.data["Layer2_連接部分長度_m"] = access_frontage_length_m
        state.data["Layer2_連接部分長度依據"] = afl_basis
        if access_frontage_length_m is None:
            state.warn(
                "Layer 2「連接部分長度」無量值："
                + afl_basis
                + " 該項回「未完成判定」，不得逕判不通過。"
            )
    if reading is None:
        state.warn(
            "本次執行未進行基地周邊條件判讀（判讀需資料層），十三點（連接部分寬度）"
            "與十四點（聯外道路寬度）無量值，回「未完成判定」。"
        )
    else:
        if connection_width_m is not None:
            state.data["連接部分寬度_m"] = connection_width_m
            state.data["連接部分寬度依據"] = reading.connection_width_basis
        if access_road_width_m is not None:
            state.data["聯外道路寬度_m"] = access_road_width_m
        else:
            state.warn(
                "判讀未取得聯外道路寬度（無臨計畫道路邊界段或該處量不到寬度）："
                "十四點回「未完成判定」，須人工確認臨路情形。"
            )

    rows = []
    for layout in layouts:
        # ★ 建蔽率／容積率是**案件層級輸入**（計畫書「土地使用分區管制要點」的規劃
        #   決定），不是從配置幾何推算的量。生成器只把它們原樣帶進 `Layout.params`，
        #   由這裡接進 LayoutMetrics。
        #   合併 ticket 06 時實測到的接線缺口：`metrics_from_layout` 的入口早就開好、
        #   CLI 旗標也收得到值，但 pipeline 沒把它們傳下去——結果 `--building-coverage 50`
        #   照樣讓三十九點回「未完成判定」，而 `GateResult.status` 只要一項未判定就
        #   整體未判定，**每個候選的 Gate 結論都停在未完成判定，L3 的
        #   「Gate 過濾 → 評分排序」鏈路整條走不完**。
        p = layout.params
        metrics = metrics_from_layout(
            layout,
            site.area_m2,
            context,
            substitute_land_area_m2=effective_substitute_m2,
            target_zone=target_zone,
            building_coverage_pct=p.get("building_coverage_pct", building_coverage_pct),
            floor_area_ratio_pct=p.get("floor_area_ratio_pct", floor_area_ratio_pct),
            area_exemption=area_exemption,
            setback_required_boundary_count=setback_required_boundary_count,
            connection_severed_by_road=connection_severed_by_road,
            # ★ ticket 04b 補上的兩個「無人負責」量值（PROJECT_STATUS 的拆票疏漏
            #   表：十三、十四）。兩者都是**基地與周邊的幾何屬性**，不隨候選配置
            #   改變，所以由判讀一次算出、對每個候選都相同——這正是它們原本落在
            #   生成器與判準之間的空隙裡的原因。
            #   十四點的入口 ticket 04 就開好了（`neighbor_zones` 有值），只是
            #   從來沒有人把它傳下去；十三點則從無來源。
            connection_width_m=connection_width_m,
            access_road_width_m=access_road_width_m,
            # ★ 與 `connection_width_m`（十三點頸部寬度）是**不同對象**的兩個欄位。
            access_frontage_length_m=access_frontage_length_m,
        )
        rows.append((layout, evaluate(metrics, ruleset)))
    state.done(
        "evaluate",
        {
            "evaluated": len(rows),
            "結論": {r[0].layout_id: r[1].gate.status for r in rows},
        },
    )

    # ── report
    xlsx = write_comparison(
        out_dir / "方案比較表.xlsx",
        rows,
        site_area_m2=site.area_m2,
        ruleset_desc=f"{ruleset.法源}（{ruleset.法源版本}）",
        ruleset_sources=ruleset.sources,
        法源查核日期=ruleset.法源查核日期,
        layer2_missing=ruleset.layer2_missing,
        layer2_plan_area=context.plan_area,
        manual_items=ruleset.manual_items,
        banners=tuple(state.warnings),
    )
    state.done("report", {"comparison": str(xlsx)})
    return xlsx
