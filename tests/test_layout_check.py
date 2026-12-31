"""配置自動檢查的測試。幾何一律放在 TWD97 六位數座標並旋轉，不只餵整數。"""

import pytest
from shapely.affinity import rotate, skew, translate
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

from landuse_plan.layout_check import NOTE, PASS, UNKNOWN, WARN, CaseInputs, check_layout, judge, measure, to_text
from landuse_plan.skeleton import load_rules

ANGLES = (0, 3.7, 27, 45, 118)
FULL = CaseInputs(population=500, cars_per_person=0.3, parks_before=5000, shortages=())


def _put(g, deg):
    return rotate(translate(g, 166850, 2569750), deg, origin=(166850, 2569750))


def _layout(deg=0.0, shear=0.0):
    """200×220：十字路 10 m；西北公園（含設施凹口）、東北停車場與住宅、南側兩塊住宅。"""
    site = box(0, 0, 200, 220)
    plant = box(0, 150, 30, 180)
    road = unary_union([box(95, 0, 105, 220), skew(box(0, 100, 200, 110), ys=shear, origin=(100, 105)).intersection(site)])
    west, east = box(0, 0, 95, 220), box(105, 0, 200, 220)
    top = site.difference(road).difference(plant)
    nw = max((p for p in top.intersection(west).geoms), key=lambda p: p.centroid.y)
    ne = max((p for p in top.intersection(east).geoms), key=lambda p: p.centroid.y)
    parking = ne.intersection(box(105, 180, 200, 220))
    uses = {"道路": road, "公園": nw, "停車場": parking}
    uses["住宅"] = site.difference(plant).difference(unary_union(list(uses.values())))
    f = lambda g: _put(g, deg)  # noqa: E731
    return f(site.difference(plant)), {k: f(g) for k, g in uses.items()}, {"清潔隊": f(plant)}


def _get(checks, item):
    hit = [c for c in checks if c.item == item]
    assert len(hit) == 1, (item, [c.item for c in checks])
    return hit[0]


def _ring(site, w=12):
    """基地四周的既有道路。"""
    return site.convex_hull.buffer(w, join_style=2).difference(site.convex_hull)


@pytest.mark.parametrize("deg", ANGLES)
def test_完整配置全部通過(deg):
    lay = _layout(deg)
    checks = check_layout(*lay, FULL, existing_roads=_ring(lay[0]), buildings=Polygon())
    assert {c.status for c in checks} == {PASS}, to_text(checks)
    assert {"停車需求", "公園類占比", "公園類總量", "道路垂直", "鄰嫌惡設施_清潔隊", "住宅街廓第3塊", "路端", "公園臨路比第1處", "停車場臨路比第1處", "住宅離路距離", "公設壓到建物"} <= {c.item for c in checks}


@pytest.mark.parametrize("deg", ANGLES)
def test_鄰嫌惡設施長度正確(deg):
    site, uses, bad = _layout(deg)
    uses = {**uses, "公園": uses["住宅"], "住宅": uses["公園"]}  # 對調：設施三面（30×3）鄰住宅
    assert measure(site, uses, bad).nuisance_m["清潔隊"] == pytest.approx(90, abs=1.5)
    assert _get(check_layout(site, uses, bad, FULL), "鄰嫌惡設施_清潔隊").status == WARN


def test_細絲與角碰角不算相鄰():
    site, uses, bad = _layout()
    x, y = 166850, 2569750
    sliver = box(x + 30, y + 150, x + 30.05, y + 180)  # 5 公分寬的差集殘片
    corner = box(x + 30, y + 180, x + 50, y + 200)  # 只碰到設施東北角
    for extra in (sliver, corner):
        u = {**uses, "公園": uses["公園"].difference(extra), "住宅": unary_union([uses["住宅"], extra])}
        assert measure(site, u, bad).nuisance_m["清潔隊"] == 0


@pytest.mark.parametrize("deg", ANGLES)
def test_道路歪斜量得到且超過五度才警示(deg):
    assert measure(*_layout(deg)).road_skew == pytest.approx(0, abs=0.1)
    for tilt, status in ((3, PASS), (10, WARN)):
        lay = _layout(deg, shear=tilt)
        assert measure(*lay).road_skew == pytest.approx(tilt, abs=0.5)
        assert _get(check_layout(*lay, FULL), "道路垂直").status == status


def test_沿斜邊界的道路不會被當成歪斜():
    site = _put(Polygon([(0, -40), (200, 0), (200, 150), (0, 150)]), 21)  # 南界為斜邊
    road = _put(unary_union([box(95, -60, 105, 150), box(0, -60, 200, 10)]), 21).intersection(site)
    f = measure(site, {"道路": road, "住宅": site.difference(road)}, {})
    assert f.road_skew == pytest.approx(0, abs=0.1)


def test_只有單向道路時道路垂直為不明():
    site = _put(box(0, 0, 200, 100), 12)
    road = _put(box(95, 0, 105, 100), 12)
    f = measure(site, {"道路": road, "住宅": site.difference(road)}, {})
    assert f.road_skew is None
    assert _get(judge(f, FULL, load_rules(), "集合住宅"), "道路垂直").status == UNKNOWN


def test_沒劃停車場要警示_寫理由才放行():
    site, uses, bad = _layout()
    u = {k: g for k, g in uses.items() if k != "停車場"}
    u["住宅"] = unary_union([uses["住宅"], uses["停車場"]])
    assert _get(check_layout(site, u, bad, FULL), "公設_停車場").status == WARN
    why = CaseInputs(shortages=(), reasons={"停車場": "鄰地已開闢"})
    assert _get(check_layout(site, u, bad, why), "公設_停車場").status == PASS


def test_計畫區不足的公設沒劃要警示():
    c = check_layout(*_layout(), CaseInputs(shortages=("機關",)))
    assert _get(c, "公設_機關").status == WARN


def test_停車需求依人口算_不足列缺額():
    site, uses, bad = _layout()  # 停車場 95×40＝3,800 ㎡
    c = lambda n: _get(check_layout(site, uses, bad, CaseInputs(n, 0.3)), "停車需求")  # noqa: E731
    assert c(2110).status == PASS  # 需 3,798
    assert c(2112).status == WARN and "缺 2 ㎡" in c(2112).detail  # 需 3,802


def test_沒給資料是不明不是通過():
    checks = check_layout(*_layout(), CaseInputs())
    for item in ("停車需求", "公園類總量", "公設_計畫區缺額"):
        assert _get(checks, item).status == UNKNOWN
    assert _get(check_layout(*_layout(), CaseInputs(population=500)), "停車需求").status == UNKNOWN


def _park(area_each, n=1, name="公園"):
    """1 公頃以上基地，放 n 處指定面積的公園，其餘住宅。"""
    site = _put(box(0, 0, 400, 100), 33)
    parks = MultiPolygon([box(i * 150, 0, i * 150 + area_each / 100, 100) for i in range(n)])
    parks = _put(parks, 33)
    return site, {name: parks, "住宅": site.difference(parks)}, {}


def test_公園逐處檢查最小面積_不以合計代替():
    ok, bad = check_layout(*_park(5000), FULL), check_layout(*_park(4556, 2), FULL)
    assert _get(ok, "公園第1處").status == PASS
    assert _get(bad, "公園第1處").status == WARN and _get(bad, "公園第2處").status == WARN
    assert _get(check_layout(*_park(1000, name="兒童遊樂場"), FULL), "兒童遊樂場第1處").status == PASS
    assert _get(check_layout(*_park(950, name="兒童遊樂場"), FULL), "兒童遊樂場第1處").status == WARN


def test_公園類占比與總量():
    c = check_layout(*_park(3900), CaseInputs(parks_before=4000))  # 3,900／40,000＝9.75%
    assert _get(c, "公園類占比").status == WARN and _get(c, "公園類總量").status == WARN
    c = check_layout(*_park(4100, name="綠地"), CaseInputs(parks_before=4100))
    assert _get(c, "公園類占比").status == PASS and _get(c, "公園類總量").status == PASS


def test_街廓過大才警示_且跟著住宅型態():
    site = _put(box(0, 0, 300, 100), 8)
    road = _put(box(128, 0, 138, 100), 8)
    lay = (site, {"道路": road, "住宅": site.difference(road)}, {})  # 16,200 與 12,800
    c = check_layout(*lay, FULL)
    assert _get(c, "住宅街廓第1塊").status == WARN and _get(c, "住宅街廓第2塊").status == WARN
    small = check_layout(*_layout(), FULL)  # 最大 9,500 ㎡
    assert _get(small, "住宅街廓第1塊").status == PASS
    assert _get(check_layout(*_layout(), FULL, housing="透天"), "住宅街廓第1塊").status == WARN  # 上限 7,000


def test_重疊或漏空直接報錯():
    site, uses, bad = _layout()
    with pytest.raises(ValueError, match="不符"):
        measure(site, {k: g for k, g in uses.items() if k != "停車場"}, bad)
    swap = {**uses, "停車場": translate(uses["停車場"], 0, -40)}  # 面積總和不變，但重疊又漏空
    with pytest.raises(ValueError, match="重疊"):
        measure(site, swap, bad)


def test_未知住宅型態報錯():
    with pytest.raises(ValueError, match="未知住宅型態"):
        check_layout(*_layout(), FULL, housing="別墅")


def test_文字輸出警示排最前():
    lines = to_text(check_layout(*_layout(shear=10), CaseInputs(shortages=()))).splitlines()
    assert lines[0].startswith("[警示] 道路垂直")
    assert lines[-1].startswith("[通過]")


# ── 路端、臨路比、住宅離路、壓到建物（2026-12-31，待辦 B4）──


def _strip(*roads, w=200, h=100):
    """w×h 基地，放指定的路，其餘住宅。"""
    site = box(0, 0, w, h)
    road = unary_union(roads).intersection(site)
    return site, {"道路": road, "住宅": site.difference(road)}


def _gaps(site, uses, existing, deg=0.0):
    f = measure(_put(site, deg), {k: _put(g, deg) for k, g in uses.items()}, {}, existing_roads=_put(existing, deg))
    return sorted(round(min(g[2], 999)) for g in f.road_end_gaps)


@pytest.mark.parametrize("deg", ANGLES)
def test_路端逐端量_沒接到的列警示並給位置(deg):
    west = box(-10, -50, 0, 150)
    site, uses = _strip(box(0, 45, 150, 55))
    assert _gaps(site, uses, west, deg) == [0, 150]  # 東端停在街廓中間
    u = {k: _put(g, deg) for k, g in uses.items()}
    c = _get(check_layout(_put(site, deg), u, {}, FULL, existing_roads=_put(west, deg)), "路端")
    tip = _put(box(150, 50, 150.01, 50.01), deg).centroid
    assert c.status == WARN and f"({tip.x:.0f}, {tip.y:.0f})" in c.detail and "2 個路端中 1 個" in c.detail
    both = unary_union([west, box(200, -50, 210, 150)])
    site, uses = _strip(box(0, 45, 200, 55))
    assert _gaps(site, uses, both, deg) == [0, 0]
    assert _gaps(site, uses, Polygon(), deg) == [999, 999]  # 查過確定沒有既有道路：兩端都是斷頭


def test_沿基地邊界的道路不誤報成斷頭():
    north = box(-20, 100, 220, 112)
    l_shape = _strip(box(0, 0, 10, 100), box(0, 0, 200, 10), box(190, 0, 200, 100))  # 沿西、南、東界繞行，接回北側
    assert _gaps(*l_shape, north) == [0, 0]
    loop = _strip(box(0, 0, 200, 100).difference(box(10, 10, 190, 90)))
    assert _gaps(*loop, north) == []
    along = _strip(box(0, 90, 200, 100))  # 整條貼著既有道路
    assert _gaps(*along, north) == [0, 0]


def test_路端_斜邊界與截角與迴車道與環路內的盡頭():
    site = Polygon([(0, 0), (250, 0), (150, 100), (0, 100)])  # 東界 45 度
    road = box(0, 45, 250, 55).intersection(site)
    assert _gaps(site, {"道路": road, "住宅": site.difference(road)}, box(-10, -50, 0, 150)) == [0, 195]
    flare = Polygon([(190, 45), (200, 40), (200, 60), (190, 55)])
    assert _gaps(*_strip(box(0, 45, 200, 55), flare), box(200, -50, 210, 150)) == [0, 200]
    bulb = box(150, 50, 150.01, 50.01).centroid.buffer(9)
    got = _gaps(*_strip(box(0, 45, 150, 55), bulb), box(-10, -50, 0, 150))
    assert len(got) == 2 and got[0] == 0 and got[1] >= 140  # 迴車道只算一處
    # 短的 L 形支路：外側 30 m 的路緣兩端也都是凸角，但往內只有路寬，不是路端
    site, uses = _strip(box(100, 0, 110, 60), box(100, 50, 130, 60))
    ends = measure(site, uses, {}, existing_roads=box(0, -10, 200, 0)).road_end_gaps
    assert sorted((round(x), round(y)) for x, y, _ in ends) == [(105, 0), (130, 55)]
    ring = box(0, 0, 200, 100).difference(box(10, 10, 190, 90))
    assert len(_gaps(*_strip(ring, box(100, 5, 110, 60)), box(-10, -50, 0, 150))) == 1


@pytest.mark.parametrize("deg", ANGLES)
def test_臨路比計入區內與區外道路_細絲不算(deg):
    site = box(0, 0, 200, 100)
    road = box(95, 0, 105, 100)
    park, lot = box(0, 0, 95, 100), box(105, 0, 145, 40)
    uses = {"道路": road, "公園": park, "停車場": lot}
    uses["住宅"] = site.difference(unary_union(list(uses.values())))
    south = box(-20, -12, 220, 0)

    def got(existing, u=uses):
        return measure(_put(site, deg), {k: _put(g, deg) for k, g in u.items()}, {}, existing_roads=_put(existing, deg)).frontage

    assert got(Polygon())["公園"][0] == pytest.approx(100 / 390, abs=0.005)
    assert got(south)["公園"][0] == pytest.approx(195 / 390, abs=0.005)
    assert got(south)["停車場"][0] == pytest.approx(80 / 160, abs=0.01)
    hair = box(-0.05, 0, 0, 100)  # 5 公分寬的殘片不是路
    assert got(unary_union([south, hair]))["公園"][0] == pytest.approx(195 / 390, abs=0.005)


def test_臨路比不足才警示():
    site, uses, bad = _layout()
    c = check_layout(site, uses, bad, FULL, existing_roads=Polygon())
    assert _get(c, "停車場臨路比第1處").status == WARN  # 95×40 只有西側 40 m 臨路，15%
    assert _get(c, "公園臨路比第1處").status == WARN
    c = check_layout(site, uses, bad, FULL, existing_roads=_ring(site))
    assert _get(c, "停車場臨路比第1處").status == PASS and _get(c, "公園臨路比第1處").status == PASS


@pytest.mark.parametrize("deg", ANGLES)
def test_住宅離路太遠的比例_距離跟著住宅型態(deg):
    site, uses = _strip(box(0, 0, 200, 10))
    s, u = _put(site, deg), {k: _put(g, deg) for k, g in uses.items()}
    f = measure(s, u, {}, existing_roads=Polygon(), reach=25)
    assert f.far_home == pytest.approx((90 - 25) / 90, abs=0.002)
    # 街廓深 80 m、兩側臨路：最遠 40 m，集合住宅可以，透天太深
    site, uses = _strip(box(0, 0, 200, 10), box(0, 90, 200, 100))
    s, u = _put(site, deg), {k: _put(g, deg) for k, g in uses.items()}
    c = {h: _get(check_layout(s, u, {}, FULL, h, existing_roads=Polygon()), "住宅離路距離") for h in ("集合住宅", "透天")}
    assert (c["集合住宅"].status, c["透天"].status) == (PASS, WARN)
    assert "超過 45 m" in c["集合住宅"].detail and "超過 25 m" in c["透天"].detail


def test_公設壓到建物_保留與否未定時不判定():
    from dataclasses import replace

    site, uses, bad = _layout()
    x, y = 166850, 2569750
    on_road = box(x + 90, y + 20, x + 100, y + 40)  # 一半在路上、一半在住宅
    run = lambda b, keep=None: _get(check_layout(site, uses, bad, replace(FULL, keep_buildings=keep), buildings=b), "公設壓到建物")  # noqa: E731
    assert run(on_road).status == UNKNOWN and "保留或拆遷" in run(on_road).detail
    assert run(on_road, True).status == WARN and "道路 100" in run(on_road, True).detail
    assert run(on_road, False).status == PASS and "拆遷" in run(on_road, False).detail
    assert run(box(x + 20, y + 20, x + 40, y + 40), True).status == PASS  # 只在住宅用地內，不算公設壓到


def test_沒給道路或建物是不明不是通過():
    checks = check_layout(*_layout(), FULL)
    for item in ("路端", "臨路比", "住宅離路距離", "公設壓到建物"):
        assert _get(checks, item).status == UNKNOWN
    assert _get(check_layout(*_park(5000), FULL, existing_roads=Polygon()), "路端").status == UNKNOWN  # 沒劃道路


# ── 門檻調整（2026-12-31，待辦 B5）──


@pytest.mark.parametrize("deg", ANGLES)
def test_道路歪斜_周邊兩個方向都有平行街道才改為提示(deg):
    site, uses, bad = _layout(deg, shear=10)
    st = lambda *g: _put(unary_union(g), deg)  # noqa: E731
    slant = lambda x: skew(box(x, 100, x + 80, 110), ys=10, origin=(x, 105))  # noqa: E731  與區內歪斜的路平行
    straight, upright = box(-90, 100, -10, 110), box(95, 230, 105, 310)

    def run(existing):
        return _get(check_layout(site, uses, bad, FULL, existing_roads=existing), "道路垂直")

    assert run(st(slant(-90), upright)).status == NOTE
    assert run(st(straight, upright)).status == WARN  # 周邊是正的，歪的只有自己
    assert run(st(slant(210))).status == WARN  # 縱向沒有街道可比
    assert run(st(slant(400), upright)).status == WARN  # 太遠，不算周邊
    assert run(Polygon()).status == WARN
    none = _get(check_layout(site, uses, bad, FULL), "道路垂直")
    assert none.status == WARN and "未提供既有道路" in none.detail  # 沒資料不得放寬
    flat = _layout(deg)
    assert _get(check_layout(*flat, FULL, existing_roads=st(slant(-90), upright)), "道路垂直").status == PASS


def test_比對周邊街道_裁切線與短路緣不算街道():
    site, uses, bad = _layout(shear=10)
    x, y = 166850, 2569750
    run = lambda g: _get(check_layout(site, uses, bad, FULL, existing_roads=g), "道路垂直").status  # noqa: E731
    # 周邊整片是廣場：範圍內沒有任何路緣，只有裁切出來的線
    assert run(box(x - 900, y - 900, x + 900, y + 900)) == WARN
    # 平行四邊形基地：裁切線會平行基地邊，也就平行區內道路；外圍廣場的內緣是正的，沒有斜的街道
    lean = lambda g: _put(skew(g, ys=10, origin=(0, 0)), 0)  # noqa: E731
    s2, r2 = lean(box(0, 0, 200, 200)), lean(unary_union([box(95, 0, 105, 200), box(0, 95, 200, 105)]))
    plaza = box(x - 900, y - 900, x + 1100, y + 1100).difference(box(x - 20, y - 20, x + 220, y + 260))
    c = check_layout(s2, {"道路": r2, "住宅": s2.difference(r2)}, {}, FULL, existing_roads=plaza)
    assert _get(c, "道路垂直").status == WARN
    stub = skew(box(x - 40, y + 100, x - 26, y + 110), ys=10, origin=(x - 40, y + 105))  # 只有 14 m
    assert run(unary_union([stub, box(x + 95, y + 230, x + 105, y + 310)])) == WARN


def test_公園兼兒童遊樂場_用一千平方公尺且算有劃公園():
    ok = check_layout(*_park(1100, name="公園兼兒童遊樂場"), FULL)
    assert _get(ok, "公園兼兒童遊樂場第1處").status == PASS and _get(ok, "公設_公園").status == PASS
    assert _get(check_layout(*_park(950, name="公園兼兒童遊樂場"), FULL), "公園兼兒童遊樂場第1處").status == WARN
    assert _get(check_layout(*_park(4100, name="公園兼兒童遊樂場"), FULL), "公園類占比").status == PASS
    assert _get(check_layout(*_park(1100), FULL), "公園第1處").status == WARN  # 一般公園仍是 5,000
    c = check_layout(*_park(4100, name="公園兼兒童遊樂場"), FULL, existing_roads=Polygon())
    assert _get(c, "公園兼兒童遊樂場臨路比第1處").status == WARN


def test_文字輸出提示排在通過之前():
    site, uses, bad = _layout(shear=10)
    x, y = 166850, 2569750
    st = unary_union([_put(skew(box(-90, 100, -10, 110), ys=10, origin=(-90, 105)), 0), box(x + 95, y + 230, x + 105, y + 310)])
    kinds = [t[1:3] for t in to_text(check_layout(site, uses, bad, FULL, existing_roads=st)).splitlines()]
    assert "提示" in kinds and kinds.index("提示") < kinds.index("通過") and "提示" not in kinds[kinds.index("通過") :]
