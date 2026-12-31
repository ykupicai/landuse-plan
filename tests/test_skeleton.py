"""骨架產生器：街口偵測、對齊、斷頭收邊、錯位警示、住宅型態。幾何含旋轉與 TWD97 座標。"""

import math
from types import SimpleNamespace

import pytest
from shapely import affinity
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from landuse_plan.skeleton import (
    Line,
    Mouth,
    _axis_options,
    _build,
    _dense_junctions,
    _directions,
    _layout_penalty,
    _miss_penalty,
    _open_sides,
    _reflex_vertices,
    find_mouths,
    generate_skeletons,
    grid_angle,
    neighbour_block_area,
)

OX, OY = 178400.0, 2558800.0
W, H = 360.0, 170.0


def _site():
    return box(OX, OY, OX + W, OY + H)


def _roads(north=(120, 240), south=(120, 240), west=(80,), east=(80,), south_road=True, w=10.0):
    """四周 20 m 邊界道路，外接 w 寬街道；數字為街道中心距基地西南角。"""
    s = _site()
    ring = box(OX - 20, OY - 20 if south_road else OY, OX + W + 20, OY + H + 20).difference(s)
    h = w / 2
    parts = [ring]
    parts += [box(OX + u - h, OY + H, OX + u + h, OY + H + 150) for u in north]
    parts += [box(OX + u - h, OY - 150, OX + u + h, OY - 20) for u in south]
    parts += [box(OX - 150, OY + v - h, OX, OY + v + h) for v in west]
    parts += [box(OX + W, OY + v - h, OX + W + 150, OY + v + h) for v in east]
    return unary_union(parts)


def _pos(line):
    return line.c - (OX if line.axis == "u" else OY)


@pytest.mark.parametrize("deg", [0, 8.9, 33, -27])
def test_隔著邊界道路的街口找得到且位置正確(deg):
    s, r = _site(), _roads()
    o = s.centroid
    site, roads = affinity.rotate(s, deg, origin=o), affinity.rotate(r, deg, origin=o)
    sks, mouths, ang = generate_skeletons(site, roads)
    assert ang == pytest.approx(deg, abs=0.05)
    assert sorted(m.side for m in mouths) == ["E", "N", "N", "S", "S", "W"]
    # 街口寬度量到的是街道寬 10 m，不是邊界道路寬 20 m
    assert all(m.width == pytest.approx(10, abs=0.5) for m in mouths)
    got = sorted((k.axis, round(_pos(k))) for k in sks[0].lines)
    assert got == [("u", 120), ("u", 240), ("v", 80)]
    assert sks[0].connected == 6


def test_沿掃描線走的邊界道路不會被當成街口():
    assert find_mouths(_site(), _roads(north=(), south=(), west=(), east=())) == []


def test_面積閉合_道路街廓畸零地加總等於基地():
    site = affinity.rotate(_site(), 17, origin="centroid")
    sks, _, _ = generate_skeletons(site, affinity.rotate(_roads(), 17, origin=_site().centroid))
    assert len(sks) >= 3
    for k in sks:
        total = k.roads.area + sum(p.area for p in k.blocks + k.leftovers)
        assert total == pytest.approx(site.area, rel=1e-4)


def test_南側無道路時縱路收在橫路不留斷頭():
    sks, _, _ = generate_skeletons(_site(), _roads(south=(), south_road=False))
    k = sks[0]
    assert [round(_pos(q)) for q in k.lines if q.axis == "v"] == [80]
    # 橫路以南不應有縱路：南半部是一整塊
    assert k.roads.intersection(box(OX, OY, OX + W, OY + 70)).area == pytest.approx(0, abs=1)
    assert not any("斷頭" in w for w in k.warnings)


def test_對側街口錯開列警示_五公尺內視為同一條():
    near, _, _ = generate_skeletons(_site(), _roads(east=(84,)))
    assert max(len(q.mouths) for q in near[0].lines if q.axis == "v") == 2
    assert not near[0].warnings
    far, _, _ = generate_skeletons(_site(), _roads(east=(98,)))
    # 橫路接了其中一側街口，就一定與另一側錯開 18 m
    single = [k for k in far if [len(q.mouths) for q in k.lines if q.axis == "v"] == [1]]
    assert single and all(any("錯開 18 m" in w for w in k.warnings) for k in single)


def test_住宅型態改變街廓深度():
    site = box(OX, OY, OX + 360, OY + 300)
    none = box(OX - 20, OY - 20, OX + 380, OY + 320).difference(site)

    def depth(kind):
        k = generate_skeletons(site, none, kind)[0][0]
        return min(min(b.bounds[2] - b.bounds[0], b.bounds[3] - b.bounds[1]) for b in k.blocks)

    assert 60 <= depth("集合住宅") <= 90 * 1.1
    assert 35 <= depth("透天") <= 50 * 1.1


def test_尖角歸公共設施_不當成住宅街廓():
    # 東南側切成三角
    site = Polygon([(OX, OY + 90), (OX, OY + 170), (OX + 360, OY + 170), (OX + 360, OY), (OX + 240, OY)])
    k = generate_skeletons(site, box(OX - 20, OY - 20, OX + 380, OY + 190).difference(site))[0][0]
    for p in k.blocks:
        assert p.area / p.minimum_rotated_rectangle.area >= 0.7


def test_凹角列為候選線():
    site = box(OX, OY, OX + 360, OY + 200).difference(box(OX - 1, OY - 1, OX + 130, OY + 90))
    sks, _, _ = generate_skeletons(site, box(OX - 20, OY - 20, OX + 380, OY + 220).difference(site))
    notch = [q for k in sks for q in k.lines if q.origin == "凹角"]
    assert {(q.axis, round(_pos(q))) for q in notch} <= {("u", 130), ("v", 90)}
    assert notch


def test_未知住宅型態報錯():
    with pytest.raises(ValueError, match="住宅型態"):
        generate_skeletons(_site(), _roads(), "別墅")


def test_格網角度取主導邊而非平均():
    # 長邊 0 度、短斜邊 30 度
    s = Polygon([(0, 0), (300, 0), (300, 100), (87, 100), (0, 50)])
    assert abs(grid_angle(s)) < 0.5
    assert math.isfinite(grid_angle(s))


# ── 以下由突變檢查補上（第一輪 5 個突變沒有被抓到）──


def test_寬於上限的開口不當成街口():
    # 北側接一塊 60 m 寬的廣場式路面，不是一條街
    assert find_mouths(_site(), _roads(north=(180,), south=(), west=(), east=(), w=60.0)) == []


def test_三角基地_大塊尖角也留給公設且面積閉合():
    site = Polygon([(OX, OY), (OX + 260, OY), (OX, OY + 260)])
    around = site.buffer(20, join_style=2).difference(site)
    sks = generate_skeletons(site, around)[0]
    # 確認真的有「夠寬但填滿率不足」的尖角進到這條判斷，否則本測試等於沒測
    big = [p for k in sks for p in k.leftovers if p.minimum_rotated_rectangle.area > 42 * 42 and p.area > 1500]
    assert big
    for k in sks:
        assert all(p.area / p.minimum_rotated_rectangle.area >= 0.7 for p in k.blocks)
        assert k.roads.area + sum(p.area for p in k.blocks + k.leftovers) == pytest.approx(site.area, rel=1e-4)


@pytest.mark.parametrize("flip", [False, True])
def test_凹角只取內凹頂點_與頂點順序無關(flip):
    xy = [(130, 0), (360, 0), (360, 200), (0, 200), (0, 90), (130, 90)]
    assert _reflex_vertices(Polygon(xy[::-1] if flip else xy)) == [(130, 90)]


def test_有街口可接時願意多切一條路():
    m = tuple(Mouth(side, 75.0, 10.0, 0.0, (75.0, 0.0)) for side in "NS")
    # 150 m 寬在長度上限一成內，沒有街口就不必切；有對接街口才切
    assert _axis_options([Line("u", 75.0, m)], 0, 150, "u", (80, 140), 10, 1)[0][1]
    assert not _axis_options([], 0, 150, "u", (80, 140), 10, 1)[0][1]


# ── 第一輪盲測後新增的機制（2026-12-23）──


def test_沒有既有道路的筆直側可沿界內側開路_彎折側不可():
    s = _site()
    east = box(OX + W, OY - 50, OX + W + 10, OY + H + 50)
    got = _open_sides(s, east, 10)
    assert set(got) == {"W", "N", "S"}
    assert got["W"].area == pytest.approx(10 * H, rel=1e-6)  # 在界內、寬 10 m
    bent = Polygon([(OX, OY), (OX + W, OY), (OX + W, OY + H), (OX + W / 2, OY + H - 90), (OX, OY + H)])
    assert "N" not in _open_sides(bent, east, 10)


def test_單側臨路的深基地會排滿_不留大塊空地():
    """仁德工五型：只有東側有路。第一版把路收在最後一個橫交，西半部全空著。"""
    site = box(OX, OY, OX + 260, OY + 300)
    east = [box(OX + 260, OY - 80, OX + 270, OY + 380)] + [box(OX + 270, OY + v - 5, OX + 400, OY + v + 5) for v in (90, 210)]
    k = generate_skeletons(site, unary_union(east), "透天")[0][0]
    assert k.perimeter  # 有沿界開路
    assert sum(p.area for p in k.leftovers) / site.area < 0.15
    assert not any("斷頭" in w for w in k.warnings)


def test_剩餘地深過一個街廓時路不可收掉():
    site = box(OX, OY, OX + 400, OY + 100)
    west = box(OX - 10, OY - 50, OX, OY + 150)
    k = _build(site, west, [Line("u", OX + 100)], [Line("v", OY + 50)], 10, (35, 50))
    # 橫路以東還有 300 m，不能收在 u=100；必須通到東界並列警示
    assert k.roads.bounds[2] == pytest.approx(OX + 400)
    assert any("斷頭" in w for w in k.warnings)
    short = _build(box(OX, OY, OX + 150, OY + 100), west, [Line("u", OX + 100)], [Line("v", OY + 50)], 10, (35, 50))
    assert short.roads.bounds[2] == pytest.approx(OX + 105)


def test_與區外不相連的路網列警示():
    k = _build(_site(), box(OX - 60, OY, OX - 40, OY + H), [Line("u", OX + 100)], [Line("v", OY + 80)], 10, (60, 90))
    assert any("未與區外道路相連" in w for w in k.warnings)


def test_斜向街道有一組方案順著街道方向_且路寬與面積不失真():
    """北側三條街都偏 15 度，南側無街口：應有一案的縱路順著街道。"""
    site = _site()
    ring = box(OX - 20, OY - 20, OX + W + 20, OY + H + 20).difference(site)
    lean = [affinity.rotate(box(OX + u - 5, OY + H, OX + u + 5, OY + H + 150), 15, origin=(OX + u, OY + H)) for u in (90, 180, 270)]
    sks, mouths, _ = generate_skeletons(site, unary_union([ring, *lean]))
    assert len(mouths) == 3
    slant = [k for k in sks if k.skew]
    assert slant and slant[0].skew == pytest.approx(15, abs=1.5)
    k = slant[0]
    assert k.connected == 3
    assert k.roads.area + sum(p.area for p in k.blocks + k.leftovers) == pytest.approx(site.area, rel=1e-4)
    # 斜路的實際路寬仍是 10 m，且方向與街道相同
    ribs = k.roads.difference(unary_union([b.buffer(0) for b in [box(OX, OY + q.c - OY - 5.6, OX + W, OY + q.c - OY + 5.6) for q in k.lines if q.axis == "v"]]))
    part = max(ribs.geoms, key=lambda g: g.area)
    e = list(part.minimum_rotated_rectangle.exterior.coords)
    a, b = sorted((math.dist(e[0], e[1]), math.dist(e[1], e[2])))
    assert part.area / b < 10.5
    assert part.buffer(-4.7).area > 0 and part.buffer(-5.3).is_empty
    i = 0 if math.dist(e[0], e[1]) == b else 1
    ang = math.degrees(math.atan2(e[i + 1][1] - e[i][1], e[i + 1][0] - e[i][0])) % 180
    assert ang == pytest.approx(105, abs=4)


def test_扣分_剩餘地過多與道路過量():
    def sk(waste, ratio, blocks=((80, 80),) * 4):
        return SimpleNamespace(blocks=[box(0, 0, a, b) for a, b in blocks], leftovers=[box(0, 0, waste, 1)], road_ratio=ratio)

    base = _layout_penalty(sk(100, 0.20), 1000, 90)
    assert base == pytest.approx(0.3)  # 一成剩餘地、道路兩成：只有輕扣
    assert _layout_penalty(sk(400, 0.20), 1000, 90) > base + 4
    assert _layout_penalty(sk(100, 0.34), 1000, 90) > base + 2.5
    assert _layout_penalty(sk(100, 0.24), 1000, 90) == pytest.approx(base)
    deep = _layout_penalty(sk(0, 0.2, ((200, 200),) * 2), 80000, 90)
    assert deep > 3


def test_端出的方案彼此路面差異達三成():
    sks, _, _ = generate_skeletons(_site(), _roads())
    assert len(sks) == 4
    for i, a in enumerate(sks):
        for b in sks[:i]:
            assert a.roads.symmetric_difference(b.roads).area > 0.3 * max(a.roads.area, b.roads.area)


def test_方位跟周邊多數街道_單一斜街不帶動格網():
    """善化高中：東側一條街歪 11 度，其餘皆平行；使用者指出順它排的方案與周邊方位差太多。"""
    def m(side, deg):
        a = math.radians(deg + (90 if side in "NS" else 0))
        return Mouth(side, 0.0, 10.0, abs(deg), (0.0, 0.0), (math.cos(a), math.sin(a)))

    assert _directions([m("W", 0), m("W", 0), m("E", 0.6), m("E", 11.4), m("N", 0), m("N", 0)]) == [(0.0, 0.0)]
    # 周邊多數都斜時，只給順著街道的方位，不再端出正交案
    assert _directions([m("N", 19), m("N", 21), m("N", 23), m("E", 1)]) == [(21.0, 0.0)]
    # 兩組街道同數才並列；單一條斜街不成一組（使用者 2026-12-31 同意修正）
    assert _directions([m("N", 0), m("S", 0), m("N", 15), m("S", 15)]) == [(0.0, 0.0), (15.0, 0.0)]
    assert _directions([m("N", 0), m("S", 15)]) == [(0.0, 0.0)]
    assert _directions([]) == [(0.0, 0.0)]


def test_單一斜街的基地所有方案都與周邊同方位():
    r = _roads(east=())
    slant = affinity.rotate(box(OX + W, OY + 55, OX + W + 150, OY + 65), 12, origin=(OX + W, OY + 60))
    more = [box(OX - 150, OY + 125, OX, OY + 135)]
    sks, mouths, _ = generate_skeletons(_site(), unary_union([r, slant, *more]))
    assert any(m.side == "E" and m.skew > 8 for m in mouths)  # 斜街確實有被偵測到
    assert all(k.skew == 0 for k in sks)


# ── 使用者確認的兩項（2026-12-24）：街廓尺度跟鄰區相近、大路上路口不要太密 ──


def _around(bw, bh, gap=10.0):
    """基地四周鋪滿 bw×bh 街廓，回傳道路面。"""
    s = _site()
    land = [box(OX + i * (bw + gap), OY + H + 20 + j * (bh + gap), OX + i * (bw + gap) + bw, OY + H + 20 + j * (bh + gap) + bh) for i in range(-4, 9) for j in range(6)]
    return s.buffer(400, join_style=2).difference(unary_union([s, *land]))


def test_鄰區街廓面積由周邊道路量得_被範圍切到的不算():
    assert neighbour_block_area(_site(), _around(80, 50)) == pytest.approx(80 * 50, rel=0.05)
    assert neighbour_block_area(_site(), _roads()) is None  # 周邊沒有圍起來的街廓就不比


def test_街廓與鄰區尺度愈接近扣分愈少():
    sk = SimpleNamespace(blocks=[box(0, 0, 80, 100)] * 4, leftovers=[], road_ratio=0.2)
    same, twice, half = (_layout_penalty(sk, 40000, 90, a) for a in (8000, 16000, 4000))
    assert same == pytest.approx(_layout_penalty(sk, 40000, 90))
    assert twice == pytest.approx(half) and twice > same + 1


def test_大路上路口太密才警示_小路與轉角不算():
    s = _site()

    def roads_at(*us):
        return unary_union([box(OX + u - 5, OY, OX + u + 5, OY + H) for u in us])

    wide = box(OX - 20, OY + H, OX + W + 20, OY + H + 20)
    lane = box(OX - 20, OY - 8, OX + W + 20, OY)
    assert _dense_junctions(roads_at(100, 165), s, wide) == ["大路上兩個路口只隔 65 m"]
    assert _dense_junctions(roads_at(100, 181), s, wide) == []
    at = [Mouth("N", OX + u, 10.0, 0.0, (OX + u, OY + H)) for u in (100, 165)]
    assert _dense_junctions(roads_at(100, 165), s, wide, at) == []  # 兩個都接既有街道
    assert _dense_junctions(roads_at(100, 165), s, wide, at[:1])  # 只有一個是既有的，仍要警示
    assert _dense_junctions(roads_at(100, 165), s, lane) == []
    # 路口正好落在邊界折點上，仍是一個路口
    bent = Polygon([(OX, OY), (OX + W, OY), (OX + W, OY + H), (OX + 180, OY + H + 2), (OX, OY + H)])
    assert _dense_junctions(box(OX + 175, OY, OX + 185, OY + H + 5).intersection(bent), bent, bent.buffer(20, join_style=2).difference(bent)) == []
    corner = unary_union([box(OX + W - 45, OY + 100, OX + W - 35, OY + H), box(OX + W - 45, OY + 100, OX + W, OY + 110)])
    ring = s.buffer(20, join_style=2).difference(s)
    assert _dense_junctions(corner, s, ring) == []


def test_產生器對路口過密的方案列警示():
    site = box(OX, OY, OX + 330, OY + 110)
    sks, _, _ = generate_skeletons(site, site.buffer(20, join_style=2).difference(site), "透天")
    found = [w for k in sks for w in k.warnings if "大路上" in w]
    many = [k for k in sks if len([q for q in k.lines if q.axis == "u"]) >= 4]
    assert many and all(any("大路上" in w for w in k.warnings) for k in many) and found


def test_旋轉基地的路口不會因浮點誤差漏算():
    miss = []
    for deg in range(0, 90, 6):
        s = affinity.rotate(_site(), deg, origin=(OX, OY))
        wide = affinity.rotate(box(OX - 20, OY + H, OX + W + 20, OY + H + 20), deg, origin=(OX, OY))
        rd = affinity.rotate(unary_union([box(OX + u - 5, OY + 60, OX + u + 5, OY + H + 9) for u in (100, 165)]), deg, origin=(OX, OY)).intersection(s)
        rd = affinity.rotate(affinity.rotate(rd, 7.3, origin=(OX, OY)), -7.3, origin=(OX, OY))  # 模擬座標來回轉換
        if len(_dense_junctions(rd, s, wide)) != 1:
            miss.append(deg)
    assert miss == []


def test_產生器會跟著鄰區街廓尺度改變():
    def first(bw, bh):
        site = box(OX, OY, OX + W, OY + H)
        k = generate_skeletons(site, _around(bw, bh), "透天")[0][0]
        return sum(b.area for b in k.blocks) / len(k.blocks)

    assert first(150, 80) > first(60, 45) * 1.2


def test_鄰區街廓_範圍邊緣的殘塊不拉低中位數():
    assert neighbour_block_area(_site(), _around(150, 90)) == pytest.approx(150 * 90, rel=0.05)


def test_鄰區街廓_延伸到量測範圍外的長條地不計():
    s = _site()
    small = [box(OX + i * 90, OY + H + 20, OX + i * 90 + 80, OY + H + 70) for i in range(3)]
    # 五條長地伸出 250 m 範圍，切下來約 2.3 公頃，混進去會把中位數拉到 2 公頃以上
    long = [box(OX - 100 + i * 110, OY - 600, OX + i * 110, OY - 20) for i in range(5)]
    roads = s.buffer(700, join_style=2).difference(unary_union([s, *small, *long]))
    assert neighbour_block_area(s, roads) == pytest.approx(4000, rel=0.05)


# ── 三案練習查出的缺點（2026-12-31 修）──


def _notched(deg=0.0):
    """凹口把橫路切成東西兩段，凹口內緊貼東段有既有道路；西段東端沒有路可接。"""
    site = box(OX, OY, OX + 400, OY + 200).difference(box(OX + 150, OY + 60, OX + 250, OY + 201))
    roads = unary_union([box(OX - 10, OY - 50, OX, OY + 250), box(OX + 240, OY + 60, OX + 250, OY + 250), box(OX - 10, OY - 10, OX + 410, OY)])
    return [affinity.rotate(g, deg, origin=(OX, OY)) for g in (site, roads)]


def test_凹形基地_一段的延伸不得把另一段的斷頭補回來():
    site, roads = _notched()
    k = _build(site, roads, [Line("u", OX + 75), Line("u", OX + 325)], [Line("v", OY + 120)], 10, (60, 90))
    # 西段收在 u=75 的路口，路口以東到凹口之間不得有路
    assert k.roads.intersection(box(OX + 81, OY + 100, OX + 150, OY + 140)).area == pytest.approx(0, abs=1)
    # 東段照樣要接到凹口內的既有道路
    assert k.roads.intersection(box(OX + 250, OY + 115, OX + 320, OY + 125)).area == pytest.approx(700, abs=1)
    assert not any("斷頭" in w for w in k.warnings)


def test_凹口只切掉部分路寬時也不得把斷頭補回來():
    site, roads = _notched()
    site = site.union(box(OX + 150, OY + 60, OX + 250, OY + 119))  # 凹口底在路中線下 1 m，路面下緣 4 m 仍相連
    k = _build(site, roads, [Line("u", OX + 75), Line("u", OX + 325)], [Line("v", OY + 120)], 10, (60, 90))
    assert k.roads.intersection(box(OX + 81, OY + 100, OX + 149, OY + 140)).area == pytest.approx(0, abs=1)


def test_斜的凹口邊不會在另一段留下路面碎片():
    site, roads = _notched()
    site = site.union(Polygon([(OX + 150, OY + 60), (OX + 210, OY + 60), (OX + 150, OY + 200)]))
    k = _build(site, roads, [Line("u", OX + 75), Line("u", OX + 325)], [Line("v", OY + 120)], 10, (60, 90))
    assert k.roads.intersection(box(OX + 81, OY + 100, OX + 230, OY + 140)).area == pytest.approx(0, abs=0.1)


def test_凹形基地_斜邊界上的路仍然鋪滿到界():
    """延伸是為了補滿斜邊界的三角缺口；限制延伸後缺口不得出現。"""
    site = Polygon([(OX, OY), (OX + 400, OY), (OX + 340, OY + 200), (OX + 250, OY + 200), (OX + 220, OY + 60), (OX + 150, OY + 60), (OX + 120, OY + 200), (OX, OY + 200)])
    roads = site.buffer(12, join_style=2).difference(site)
    k = _build(site, roads, [Line("u", OX + 75), Line("u", OX + 320)], [Line("v", OY + 120)], 10, (60, 90))
    want = box(OX - 9, OY + 115, OX + 409, OY + 125).intersection(site).area
    assert k.roads.intersection(box(OX - 9, OY + 115, OX + 409, OY + 125)).area == pytest.approx(want, rel=1e-6)


def _m(side, deg):
    a = math.radians(deg + (90 if side in "NS" else 0))
    return Mouth(side, 0.0, 10.0, abs(deg), (0.0, 0.0), (math.cos(a), math.sin(a)))


def test_某軸只有一條斜街時不得帶動格網():
    assert _directions([_m("W", 0), _m("E", 1), _m("N", 15)]) == [(0.0, 0.0)]
    assert _directions([_m("N", 15)]) == [(0.0, 0.0)]
    assert _directions([_m("N", 0), _m("S", 0), _m("N", 1), _m("N", 15), _m("S", 15)]) == [(0.0, 0.0)]  # 兩條斜的仍是少數
    # 另一向也有同方位的街道，就不是單一條斜街，而是周邊紋理整個轉了方向
    assert _directions([_m("N", 15), _m("W", 14), _m("E", 16)]) == [(15.0, 15.0)]


def test_產生器_某軸只有一條斜街時四張草案都不歪():
    s = _site()
    ring = s.buffer(20, join_style=2).difference(s)
    lean = affinity.rotate(box(OX + 175, OY + H, OX + 185, OY + H + 150), 15, origin=(OX + 180, OY + H))
    west = box(OX - 150, OY + 75, OX, OY + 85)
    sks, mouths, _ = generate_skeletons(s, unary_union([ring, lean, west]))
    assert [m.side for m in mouths if m.skew > 8] == ["N"]  # 斜街確實有被偵測到
    assert sks and all(k.skew == 0 for k in sks)
    assert any(q.mouths and q.axis == "u" for k in sks for q in k.lines)  # 格網不歪，街口仍可接


def test_接不到半數街口才扣_差愈多扣愈多():
    assert _miss_penalty(7, 7) == 0 and _miss_penalty(0, 0) == 0  # 周邊沒有街口時不扣
    assert _miss_penalty(1, 7) > _miss_penalty(2, 7) > 0
    assert _miss_penalty(1, 2) == _miss_penalty(5, 7) == 0  # 接到半數以上不扣，留給街廓尺度決定


def test_周邊街口多時首選方案至少接到半數():
    """仿九六：找到的街口多，舊評分的首選只接 2 個。"""
    site = box(OX, OY, OX + 234, OY + 166).difference(box(OX + 178, OY + 119, OX + 235, OY + 167))
    parts = [site.envelope.buffer(12, join_style=2).difference(site)]
    parts += [box(OX + u - 4, OY + 166, OX + u + 4, OY + 316) for u in (112, 162)]
    parts += [box(OX + u - 4, OY - 150, OX + u + 4, OY) for u in (46, 167)]
    parts += [box(OX - 150, OY + 121, OX, OY + 129), box(OX + 234, OY + 72, OX + 384, OY + 80)]
    roads = unary_union(parts)
    sks, mouths, _ = generate_skeletons(site, roads)
    assert len(mouths) == 6
    assert sks[0].connected >= 3
