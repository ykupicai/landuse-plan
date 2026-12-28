"""配置自動檢查的測試。幾何一律放在 TWD97 六位數座標並旋轉，不只餵整數。"""

import pytest
from shapely.affinity import rotate, skew, translate
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.ops import unary_union

from landuse_plan.layout_check import PASS, UNKNOWN, WARN, CaseInputs, check_layout, judge, measure, to_text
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


@pytest.mark.parametrize("deg", ANGLES)
def test_完整配置全部通過(deg):
    checks = check_layout(*_layout(deg), FULL)
    assert {c.status for c in checks} == {PASS}, to_text(checks)
    assert {"停車需求", "公園類占比", "公園類總量", "道路垂直", "鄰嫌惡設施_清潔隊", "住宅街廓第3塊"} <= {c.item for c in checks}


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
