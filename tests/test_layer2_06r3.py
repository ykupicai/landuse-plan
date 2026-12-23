# -*- coding: utf-8 -*-
"""ticket 06R3 A 部：Layer 2 取嚴合併的驗收測試。

## 這一份要守的核心

CLAUDE.md 三：「同一項目兩層都有規定時取較嚴者。**這不是可選的精緻化。**
善化都市計畫要求連接計畫道路 ≥15 公尺，全國規範只要求聯外道路 ≥8 公尺。
只查 Layer 1 會回報『遠超門檻、過關』，而真正該檢核的門檻高出將近一倍——
**這種錯誤不會報錯，會一路走到都委會**。」

本票的起點事實：06R2 的候選三十六點實得 **12.93%**，過 Layer 1 的 10%、
**不過 Layer 2 的 15%**。那個錯誤型態在本產線上實例成立過。

## ★★ 最容易做錯的一條

Layer 2 的「連接部分不小於 100 公尺」量的是**臨路長度**；
Layer 1 十三點的「連接部分最小寬度 ≥30 公尺」量的是**基地頸部寬度**。
**條文用語相同、量測對象不同。** 合併會把臨路長度拿去卡形狀。
我方先前正是在十三點上犯過這個錯（拿道路接觸長度 156 m 去填形狀條文）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from shapely.geometry import LineString, Polygon, box

from landuse_plan.evaluate import evaluate
from landuse_plan.metrics import metrics_from_layout
from landuse_plan.reading import longest_access_frontage
from landuse_plan.rules import RuleSet, find_layer2, load_ruleset
from landuse_plan.seams import Frontage, LayoutMetrics, SiteReading

REPO_ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = REPO_ROOT / "config" / "rules"
善化 = "善化都市計畫"


def 善化ruleset() -> RuleSet:
    return load_ruleset(plan_area=善化)


# ══════════════════════════════════════════════════ 取嚴合併


def test_依計畫區自動載入layer2並取嚴():
    rs = 善化ruleset()
    assert rs.layer2_missing is False
    assert rs.layer2_plan_area == 善化
    assert "layer2_善化都市計畫.yaml" in rs.layer2_source
    assert "946" in rs.layer2_法源 or "善化" in rs.layer2_法源
    assert "8-22" in rs.layer2_法源出處, "出處要指到書內頁碼，答詢時要回查"

    # 十四點：全國 8 → 善化 15
    w = rs.by_id("access_road_width")
    assert w.threshold_for("住宅區") == pytest.approx(15.0)
    assert w.層級 == "layer1+layer2"
    # 三十六點：全國 10% → 善化 15%
    g = rs.by_id("park_green_ratio")
    assert g.threshold_for("住宅區") == pytest.approx(0.15)
    assert g.層級 == "layer1+layer2"


def test_取嚴後必須留痕_看得出原全國值是多少():
    """★ 只印「15.0」而不說原本是 8.0，審查者無從判斷這個門檻是誰要求的，
    也無從察覺 Layer 2 有沒有真的生效。"""
    rs = 善化ruleset()
    for rid, 全國, 加碼 in (("access_road_width", "8", "15"), ("park_green_ratio", "0.1", "0.15")):
        src = rs.by_id(rid).門檻來源
        assert "Layer 2 加碼" in src and 善化 in src, rid
        assert 全國 in src and 加碼 in src, f"{rid} 的留痕看不出「{全國} → {加碼}」：{src}"
        assert "2(3)" in src or "2(4)" in src, f"{rid} 的留痕未指出 Layer 2 的條號"
    assert dict(rs.layer2_overrides).keys() >= {"access_road_width", "park_green_ratio"}


def test_合併後條號仍是layer1的條號():
    """★ 條號是條文的**識別**，下游與測試都以它定位「十四點」。
    串成「十四／四通2(3)」會讓那個 key 消失——實測踩過（04b 端到端測試直接 KeyError）。
    Layer 2 的條號改記在 `門檻來源` 與 `查證`，追溯性不減。"""
    rs = 善化ruleset()
    assert rs.by_id("access_road_width").條號 == "十四"
    assert rs.by_id("park_green_ratio").條號 == "三十六"
    # Layer 2 的出處改記在查證與門檻來源，兩者都要看得到
    assert "四通計畫書" in rs.by_id("access_road_width").查證
    assert "2(3)" in rs.by_id("access_road_width").門檻來源


# ══════════════════════════════════════════════════ ★★ 不同對象不得合併


def test_連接部分長度是獨立項_不得掛在十三點上():
    """★★ 本檔最重要的一條。

    Layer 2「連接部分不小於 100 公尺」＝**臨路長度**；
    Layer 1 十三點「連接部分最小寬度 ≥30 公尺」＝**基地頸部寬度**。
    條文用語相同、量測對象不同，合併會把臨路長度拿去卡形狀。
    """
    rs = 善化ruleset()

    afl = rs.by_id("access_frontage_length")
    assert afl is not None, "Layer 2 的獨立項必須被載入"
    assert afl.層級 == "layer2"
    assert afl.threshold_for("住宅區") == pytest.approx(100.0)
    assert afl.spec.get("對應layer1") is None, "獨立項不得有對應"
    assert "獨立" in afl.門檻來源 and "不與任何 Layer 1 條合併" in dict(rs.layer2_overrides)[afl.id]

    # 十三點必須原封不動
    cw = rs.by_id("connection_width")
    assert cw.層級 == "layer1", "十三點不得被 Layer 2 覆寫"
    assert cw.threshold_for("住宅區") == pytest.approx(30.0), "十三點門檻不得被改成 100"
    assert cw.門檻來源 == ""

    # 兩者量的是**不同欄位**
    assert afl.spec["量測"] == "access_frontage_length_m"
    assert cw.spec["量測"] == "connection_width_m"
    assert afl.spec["量測"] != cw.spec["量測"]


def test_兩個量值在會分岔的基地上給出不同結論():
    """★ 兩種讀法在善化案**都通過**（153.7 與 137.2 皆 ≥100），
    該案無法為其中一種背書。這條用會分岔的合成量值證明兩點確實各自獨立。

    沿路展開的長條地：臨路 200 m、頸寬 20 m → 臨路長度過、十三點不過。
    """
    rs = 善化ruleset()
    m = LayoutMetrics(
        total_area_m2=84_000.0,
        access_frontage_length_m=200.0,   # Layer 2：≥100 → 通過
        connection_width_m=20.0,          # 十三點：≥30 → 不通過
        connection_severed_by_road=False,
    )
    ev = evaluate(m, rs)
    by = {i.id: i for i in ev.gate.items}
    assert by["access_frontage_length"].passed is True
    assert by["connection_width"].passed is False, (
        "頸寬 20 m 應不過十三點——若被臨路長度覆寫就會誤判通過"
    )

    # 反向：深進去的大塊地，臨路 60 m、頸寬 180 m
    m2 = LayoutMetrics(
        total_area_m2=84_000.0,
        access_frontage_length_m=60.0,
        connection_width_m=180.0,
        connection_severed_by_road=False,
    )
    by2 = {i.id: i for i in evaluate(m2, rs).gate.items}
    assert by2["access_frontage_length"].passed is False
    assert by2["connection_width"].passed is True


# ══════════════════════════════════════════════════ 起點事實：Layer 2 生效


def test_layer2生效_公園綠地12趴9過layer1但不過layer2():
    """★ 本票的起點事實。06R2 的 12 個候選三十六點實得 **12.93%**。"""
    m = LayoutMetrics(
        total_area_m2=84_535.63,
        park_green_plaza_playground_m2=0.129302 * 84_535.63,
    )
    只有layer1 = load_ruleset(plan_area="不存在的計畫區")
    assert 只有layer1.layer2_missing is True
    i1 = {i.id: i for i in evaluate(m, 只有layer1).gate.items}["park_green_ratio"]
    assert i1.threshold == pytest.approx(0.10) and i1.passed is True, (
        "只查 Layer 1 時 12.93% 會回報「遠超門檻、過關」——那正是要擋的錯誤"
    )

    i2 = {i.id: i for i in evaluate(m, 善化ruleset()).gate.items}["park_green_ratio"]
    assert i2.threshold == pytest.approx(0.15) and i2.passed is False, (
        "接上 Layer 2 後 12.93% 必須不通過 15%"
    )


def test_缺layer2的計畫區仍走警語路徑():
    """★ 本票讓善化有檔了，但這條路徑是給**其他**計畫區用的，不得拆掉。"""
    rs = load_ruleset(plan_area="南投市都市計畫")
    assert rs.layer2_missing is True
    assert rs.layer2_source == "" and rs.layer2_overrides == ()
    assert rs.by_id("park_green_ratio").threshold_for("住宅區") == pytest.approx(0.10)
    assert rs.by_id("access_frontage_length") is None, "沒有 Layer 2 就不該有那條獨立項"
    assert load_ruleset(plan_area=None).layer2_missing is True


# ══════════════════════════════════════════════════ 待人工確認


def test_layer2的待人工確認項目不得進Gate逐項表():
    rs = 善化ruleset()
    ids = {m.id for m in rs.manual_items}
    for want in ("agri_authority_consent", "location_within_1500m",
                 "feedback_align_major_projects", "complete_ownership_consent"):
        assert want in ids, want
        assert rs.by_id(want) is None, f"{want} 不得同時出現在 Gate 逐項表"
    # ★「為優先」不是硬門檻：寫成硬門檻會讓 1500 公尺外的合法案件被誤判不通過
    loc = rs.by_manual_id("location_within_1500m")
    assert loc.級別 == "考量事項"
    assert "為優先" in loc.理由 and "誤判不通過" in loc.理由


# ══════════════════════════════════════════════════ 載入端的硬錯


def _write(tmp_path: Path, name: str, body: str) -> Path:
    p = tmp_path / name
    p.write_text(body, encoding="utf-8")
    return p


_L2_HEAD = """計畫區: 測試計畫區
法源: 測試
檢核項目:
"""


def test_對應layer1的id打錯必須硬錯(tmp_path):
    """★ id 打錯會讓加碼門檻**靜默消失**——那正是 Layer 2 存在的理由被抵銷。"""
    p = _write(tmp_path, "layer2_測試.yaml", _L2_HEAD + """
  - id: x
    名稱: x
    對應layer1: park_green_ratioo
    類型: ratio
    門檻: 0.2
    比較: gte
""")
    with pytest.raises(ValueError, match="對應layer1"):
        load_ruleset(plan_area="測試計畫區", layer2_path=p)


def test_同一計畫區有多份layer2必須硬錯(tmp_path):
    for n in ("layer2_a.yaml", "layer2_b.yaml"):
        _write(tmp_path, n, "計畫區: 重複區\n檢核項目: []\n")
    with pytest.raises(ValueError, match="多份"):
        find_layer2("重複區", tmp_path)


def test_依檔內計畫區欄比對_不是檔名(tmp_path):
    """★ 檔名只是慣例；改名或多語系命名都可能讓比對失效，
    而失效的後果是**靜默**走回「只查全國規範」。"""
    _write(tmp_path, "layer2_隨便取的名字.yaml", "計畫區: 某某都市計畫\n檢核項目: []\n")
    assert find_layer2("某某都市計畫", tmp_path) is not None
    assert find_layer2("隨便取的名字", tmp_path) is None


def test_layer2較鬆時仍取嚴(tmp_path):
    """取嚴是**雙向**的：Layer 2 比較鬆時保留全國值。"""
    p = _write(tmp_path, "layer2_鬆.yaml", _L2_HEAD + """
  - id: pg
    名稱: 鬆的公園綠地
    對應layer1: park_green_ratio
    類型: ratio
    門檻: 0.05
    比較: gte
""")
    rs = load_ruleset(plan_area="測試計畫區", layer2_path=p)
    assert rs.by_id("park_green_ratio").threshold_for("住宅區") == pytest.approx(0.10)
    assert "取嚴後仍為全國值" in rs.by_id("park_green_ratio").門檻來源


# ══════════════════════════════════════════════════ ⚠零覆蓋的子決定
#
# 善化案只有一段臨路（153.7 m），**該案無法驗證下列子決定**。
# 依 CLAUDE.md 的可移植判準（「兩種實作在這筆資料上會不會給出不同答案？」），
# 這裡一律用合成幾何。


def _site(w: float = 300.0, h: float = 300.0) -> Polygon:
    return box(190_000.0, 2_540_000.0, 190_000.0 + w, 2_540_000.0 + h)


def _frontage(g: Polygon, s0: float, s1: float, *, width: float | None,
              compass: str = "北") -> Frontage:
    ring = g.exterior
    a = ring.interpolate(s0, normalized=True)
    b = ring.interpolate(s1, normalized=True)
    ln = LineString([a, b])
    return Frontage(
        kind="計畫道路", zone="計畫道路用地", length_m=round(ln.length, 1),
        perimeter_share=round(ln.length / ring.length, 4), compass=compass,
        bearing_deg=0.0, mid=(ln.centroid.x, ln.centroid.y), segment_count=1,
        road_width_m=width, boundary=ln,
    )


def _reading(g: Polygon, fs: list[Frontage]) -> SiteReading:
    return SiteReading(
        site_area_m2=g.area, boundary_length_m=g.exterior.length,
        frontages=tuple(fs), access_frontages=tuple(fs),
        primary_access=max(fs, key=lambda f: f.length_m) if fs else None,
    )


def test_多段臨路取最長連續段_不加總():
    """★ 零覆蓋的子決定。依原款末句「**且應完整連接**」取連續段而非分散加總；
    否則**三段各 40 公尺的零星臨路會合計成 120 公尺而通過**。"""
    g = _site()
    n = 40.0 / g.exterior.length
    fs = [
        _frontage(g, 0.02, 0.02 + n, width=40.0, compass="東"),
        _frontage(g, 0.30, 0.30 + n, width=40.0, compass="北"),
        _frontage(g, 0.60, 0.60 + n, width=40.0, compass="西"),
    ]
    got, basis = longest_access_frontage(_reading(g, fs), 15.0)
    assert got == pytest.approx(40.0, abs=0.5), (
        f"三段各 40 公尺應取 40，實得 {got}——加總成 120 就會讓零星臨路通過 100 公尺門檻"
    )
    assert got < 100.0, "本測資的重點：加總會通過、取最長段不會"
    assert "不加總" in basis and "完整連接" in basis
    assert "合格段共 3 段" in basis


def test_只計臨寬度足夠之計畫道路():
    """★ 同款前半的限定：「連接都市計畫區內**寬度 15 公尺以上**計畫道路」。

    測資讓兩者結論相反：長段臨 12 公尺路（不合格）、短段臨 40 公尺路（合格）。
    不篩寬度就會取到 200 公尺而通過。
    """
    g = _site()
    fs = [
        _frontage(g, 0.02, 0.02 + 200.0 / g.exterior.length, width=12.0, compass="東"),
        _frontage(g, 0.50, 0.50 + 60.0 / g.exterior.length, width=40.0, compass="西"),
    ]
    got, basis = longest_access_frontage(_reading(g, fs), 15.0)
    assert got == pytest.approx(60.0, abs=0.5), f"應只取臨 40 公尺路的那段，實得 {got}"
    assert got < 100.0 and "12.0 m < 15 m" in basis
    # 不篩寬度的話會取到 200（並因此通過門檻）——證明這個篩選有鑑別力
    寬鬆, _ = longest_access_frontage(_reading(g, fs), 0.0)
    assert 寬鬆 == pytest.approx(200.0, abs=0.5)


def test_同一介面的不相接兩段不得當成一段():
    """★「連續」以**邊界線的連通零件**判定，不是以判讀的介面分組判定。

    判讀依「相鄰同類」合併，而首尾接回只在同一個環內進行——同一組介面的邊界線
    可能是不相接的兩段。拿分組長度當連續段長度會高估。
    """
    from shapely.geometry import MultiLineString

    g = _site()
    ring = g.exterior
    seg1 = LineString([ring.interpolate(0.02, normalized=True),
                       ring.interpolate(0.02 + 60.0 / ring.length, normalized=True)])
    seg2 = LineString([ring.interpolate(0.50, normalized=True),
                       ring.interpolate(0.50 + 60.0 / ring.length, normalized=True)])
    f = Frontage(
        kind="計畫道路", zone="計畫道路用地",
        length_m=round(seg1.length + seg2.length, 1),  # 分組長度 ＝ 120
        perimeter_share=0.1, compass="北", bearing_deg=0.0, mid=(0.0, 0.0),
        segment_count=2, road_width_m=40.0, boundary=MultiLineString([seg1, seg2]),
    )
    got, _ = longest_access_frontage(_reading(g, [f]), 15.0)
    assert got == pytest.approx(60.0, abs=0.5), (
        f"分組長度是 120，但兩段不相接；連續段只有 60，實得 {got}"
    )
    assert f.length_m > 100.0 >= got, "測資前提：兩種量法必須跨過 100 公尺門檻的兩側"


def test_無合格段時回None不回零():
    """★ `0.0` 的語意是「量過且為零」，那與「量不到」是兩件事。
    回 0.0 會讓該項被判成**不通過**，而正確的結論是「未完成判定」。"""
    g = _site()
    fs = [_frontage(g, 0.02, 0.20, width=12.0)]
    got, basis = longest_access_frontage(_reading(g, fs), 15.0)
    assert got is None, "不得回 0.0"
    assert "無量值" in basis and "≠ 為零" in basis

    # 進 Gate 之後必須是「未完成判定」而不是「不通過」
    rs = 善化ruleset()
    it = {i.id: i for i in evaluate(
        LayoutMetrics(total_area_m2=84_000.0, access_frontage_length_m=None), rs
    ).gate.items}["access_frontage_length"]
    assert it.passed is None, "未量測不得判成不通過"


def test_無臨路段時回None():
    g = _site()
    got, basis = longest_access_frontage(_reading(g, []), 15.0)
    assert got is None and "查無臨計畫道路" in basis
    assert longest_access_frontage(None, 15.0)[0] is None


# ══════════════════════════════════════════════════ 端到端：留痕進比較表


def test_門檻來源進比較表(tmp_path):
    from openpyxl import load_workbook

    from landuse_plan.report import write_comparison
    from landuse_plan.seams import Layout, Parcel

    rs = 善化ruleset()
    lay = Layout(
        layout_id="L0001",
        parcels=(Parcel(use="住宅區", geom=box(0, 0, 10, 10), area_m2=100.0),),
        params={},
    )
    m = LayoutMetrics(
        total_area_m2=84_535.63,
        park_green_plaza_playground_m2=0.129302 * 84_535.63,
        access_road_width_m=40.0, access_frontage_length_m=153.7,
        connection_width_m=137.2,
    )
    xlsx = write_comparison(
        tmp_path / "比較表.xlsx", [(lay, evaluate(m, rs))], site_area_m2=84_535.63,
        layer2_missing=rs.layer2_missing, layer2_plan_area=善化,
    )
    wb = load_workbook(xlsx)
    ws = wb["Gate 逐項"]
    hdr = [c.value for c in ws[1]]
    assert "門檻來源" in hdr
    rows = {r[hdr.index("檢核項目")]: r for r in ws.iter_rows(min_row=2, values_only=True)}
    pg = rows["公園、綠地、廣場、兒童遊樂場合計比例"]
    assert pg[hdr.index("門檻")] == pytest.approx(0.15)
    assert pg[hdr.index("結果")] == "不通過"
    src = str(pg[hdr.index("門檻來源")])
    assert "Layer 2 加碼" in src and "0.1" in src and "0.15" in src, (
        f"比較表看不出原全國值：{src}"
    )
    afl = rows["連接部分長度（善化加碼）"]
    assert afl[hdr.index("條號")] != "十三", "獨立項不得被印成十三點"
    assert "獨立項" in str(afl[hdr.index("門檻來源")])


# ══════════════════════════════════════════════════ 端到端：接線（不是量測）
#
# ★ ticket 06 合併時實測過同型缺陷：`metrics_from_layout` 的入口早就開好、
#   CLI 旗標也收得到值，但 pipeline 沒把它們傳下去——量測正確 ＋ 接線漏掉，
#   症狀與「量不到」完全相同。Layer 2 的新量值同樣需要一條守接線的測試。

_SHANHUA_SHP = REPO_ROOT / "SHANHUA" / "20210720基地範圍外框.shp"


@pytest.fixture(scope="module")
def real_paths():
    from landuse_plan.paths import load_data_paths

    return load_data_paths()


def test_pipeline端到端_layer2生效且臨路長度接得上(tmp_path, real_paths):
    """善化案跑完：三十六點門檻 0.15（不通過 12.93%）、十四點 15.0、
    連接部分長度 153.7 ≥100 通過且**不掛在十三點下**。"""
    from openpyxl import load_workbook

    from landuse_plan.pipeline import plan_case

    out_dir = tmp_path / "案"
    xlsx = plan_case(
        str(_SHANHUA_SHP), "善化Layer2測試", out_dir,
        paths=real_paths, plan_category="鎮計畫", substitute_land_ratio=0.05,
        building_coverage_pct=50.0, floor_area_ratio_pct=200.0,
        use_osm=False,  # 接線測試不依賴網路
    )
    assert xlsx.exists()

    state = json.loads((out_dir / "run_state.json").read_text(encoding="utf-8"))
    assert state["data"]["Layer2"]["計畫區"] == 善化
    assert state["data"]["Layer2_連接部分長度_m"] == pytest.approx(153.7, abs=1.0)
    # ★ 合格道路的最小寬度必須**來自 Layer 2 `access_road_width` 的門檻**，
    #   不是程式裡另寫一個 15.0。善化只有一段臨路（該處路寬 40 m），
    #   寫死 0.0 也量得到同一個 153.7——**該案對這個耦合零鑑別力**，
    #   只能靠依據字串把「用的是哪個門檻」留痕釘住。
    基準 = state["data"]["Layer2_連接部分長度依據"]
    assert "≥ 15 m" in 基準, f"依據未載明合格道路寬度取自 Layer 2 門檻：{基準}"
    assert any("Layer 2 生效" in w for w in state["warnings"])
    assert not any("Layer 2 未建檔" in w for w in state["warnings"])

    wb = load_workbook(xlsx)
    hdr = [c.value for c in wb["Gate 逐項"][1]]
    rows: dict[tuple, tuple] = {}
    for r in wb["Gate 逐項"].iter_rows(min_row=2, values_only=True):
        rows.setdefault((r[hdr.index("條號")], r[hdr.index("檢核項目")]), r)

    pg = rows[("三十六", "公園、綠地、廣場、兒童遊樂場合計比例")]
    assert pg[hdr.index("門檻")] == pytest.approx(0.15)
    assert "Layer 2 加碼" in str(pg[hdr.index("門檻來源")])
    # ★★ **對象已替換。** A 部寫這條時斷言的是「結果＝不通過」，理由是
    #   06R2 的生成器產出 12.93%（過 Layer 1 的 10%、不過 Layer 2 的 15%）。
    #   B 部（生成器校準）的**全部目的**就是把它拉過 15%——舊斷言若留著，
    #   本票達成目標就會讓測試變紅。判別（CLAUDE.md 五之一硬規則 2）：
    #   「舊機制若還在，這條斷言會不會失效？」不會（06R2 的產出仍是 12.93%）
    #   → 對象已替換，該退場。
    #   接手的防線是**耦合**而不是結論：門檻取自 Layer 2（0.15，上面已斷言）、
    #   實際值以同一個分子分母算出、且結果與兩者一致。
    #   「低於 15% 必須不通過」這個方向由 `test_三十六點的Layer2門檻取嚴後為015`
    #   等合成測試守（不依賴生成器的產出）。
    實際 = float(pg[hdr.index("實際值")])
    assert 實際 >= 0.15, (
        f"B 部的成敗判準：三十六點必須達 Layer 2 的 15%（實得 {實際:.4f}；"
        "06R2 為 0.1293、12/12 不通過）"
    )
    assert pg[hdr.index("結果")] == "通過"

    w = rows[("十四", "聯外道路寬度")]
    assert w[hdr.index("門檻")] == pytest.approx(15.0)
    assert w[hdr.index("結果")] == "通過"

    afl = rows[("四通後續辦理事項 (一)2(3)", "連接部分長度（善化加碼）")]
    assert float(afl[hdr.index("實際值")]) == pytest.approx(153.7, abs=1.0)
    assert afl[hdr.index("結果")] == "通過"

    # ★ 十三點必須仍以**頸部寬度**判定，不得被臨路長度取代
    cw = rows[("十三", "形狀連接部分最小寬度")]
    assert cw[hdr.index("門檻")] == pytest.approx(30.0)
    assert float(cw[hdr.index("實際值")]) == pytest.approx(137.2, abs=1.0)
