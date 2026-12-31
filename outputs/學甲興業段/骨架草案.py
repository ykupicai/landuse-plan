# 學甲區興業段 3、19 地號 非都市土地工業區（產業園區）骨架草案
# 只依非都市土地法規；規劃假設集中在 ASSUME。座標為區域座標（公尺），原點 O，EPSG:3826。
import json, math, sys
import numpy as np
from shapely.geometry import shape, Polygon, LineString, Point, box
from shapely.ops import unary_union, split
from shapely.affinity import translate
O = (167451.177, 2571496.511)
REG = {'3': 3630.35, '19': 78432.58}; TOTAL = sum(REG.values())
ASSUME = dict(滯洪池比例=0.06, 停車場=1800, 公用設備=1500)
raw = json.load(open('地籍_圖磚向量化.json'))
P = {k: translate(shape(v), -O[0], -O[1]) for k, v in raw.items()}
SITE = unary_union([P['3'].buffer(.3), P['19'].buffer(.3)]).buffer(-.3).simplify(0.8)
V = np.array([.9742, -.2259]); W = np.array([.2259, .9742])   # 南界方向／其垂直
U = np.array([.4512, -.8924])                                 # 北段東界方向
def big(g):
    return max(getattr(g, 'geoms', [g]), key=lambda q: q.area)
def polys(g):
    return [q for q in getattr(g, 'geoms', [g]) if q.geom_type == 'Polygon']
def fillet(pts, r=30):
    out = [pts[0]]
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        a, b, c = map(np.array, (a, b, c)); p = a - b; q = c - b
        lp, lq = np.hypot(*p), np.hypot(*q); p = p / lp; q = q / lq
        th = math.acos(np.clip(p @ q, -1, 1)); d = min(r / math.tan(th / 2), lp * .48, lq * .48)
        s, e = b + p * d, b + q * d
        out += [tuple((1-t)**2 * s + 2*t*(1-t) * b + t*t * e) for t in np.linspace(0, 1, 13)]
    return LineString(out + [pts[-1]])
# 東北界（220,287)-(313,208)-(333,138) 對側疑為特定農業區：純綠帶 20 m，其餘 10 m
NE = LineString([(204, 290), (220, 287), (313, 208), (327, 173), (333, 145)])
GREEN = SITE.difference(SITE.buffer(-10, join_style=2)).union(SITE.intersection(NE.buffer(20, cap_style=2)))
BAND = SITE.difference(SITE.buffer(-20, join_style=2))
def at(p, v=0, w=0): return tuple(np.array(p) + V * v + W * w)
SW = (88, 48)
def bl(v, w): return at(SW, v, w)          # 南段格網座標：v 沿南界向東、w 離南界
S = {}
S['甲'] = dict(名='中軸丁字', 說='主路走北段正中，到南段接一條橫街，兩側配中型坵塊',
  roads=[(15, [(24, 451), (34, 434), bl(10, 184), bl(10, 118)], 35), (12, [bl(-62, 118), bl(200, 118)], 0)],
  turn=[bl(200, 118)], sec=[bl(-45, 118), (-60, 176)], ex='西', strip=2, util='帶',
  cuts=[[bl(33, 114), bl(33, -5)], [bl(118, 114), bl(118, -5)], [bl(108, 124), bl(108, 190)], [(-5, 285), (110, 342)]], wcut=None)
S['乙'] = dict(名='外環大坵塊', 說='主路貼西界、南界走，兼作隔離設施，中間留一整塊大廠用地',
  roads=[(15, [(24, 452), (36, 434), (26, 372), (57, 280), (53, 222), bl(17.5, 17.5), bl(196, 17.5)], 30)],
  turn=[], sec=[bl(190, 17.5), bl(217, 17.5), (302, -72), (418, -86), (533, -98)], ex='東南', strip=25.3, util='北',
  cuts=[[(30, 246), at((168, 281), 0, 0)]], wcut=None)
S['丙'] = dict(名='口字環路', 說='主路走北段東側、對準南7線路口，南段繞成一圈，配中小坵塊',
  roads=[(15, [(50, 472), (61.5, 452), bl(40, 201), bl(40, 60)], 30),
         (12, [bl(40, 167), bl(180, 167), bl(180, 66), bl(40, 66)], 14)],
  turn=[], sec=[(158, 268), (178, 288), (199, 294), (120, 455), (108, 484)], ex='東北', strip=40, util='帶',
  cuts=[[bl(110, 60), bl(110, -5)], [bl(110, 70), bl(110, 165)], [bl(40, 116.5), bl(178, 116.5)], [bl(33, 121), bl(-90, 121)], [bl(33, 192), bl(-90, 192)], [bl(33, 60), bl(33, -5)], [(-5, 285), (150, 362)]], wcut=None)
S['丁'] = dict(名='縱軸卜字', 說='主路走北段東側、對準南7線路口，一路直下南段，兩側配中大型坵塊',
  roads=[(15, [(50, 472), (61.5, 452), bl(60, 177), bl(60, 50)], 35), (12, [bl(-62, 118), bl(60, 118)], 0)],
  turn=[bl(60, 50)], sec=[bl(-45, 118), (-60, 176)], ex='西', strip=30, util='帶',
  cuts=[[bl(67, 98), bl(240, 98)], [bl(60, 45), bl(60, -5)], [(-5, 285), (150, 362)], [bl(53, 192), bl(-90, 192)]], wcut=None)
def build(k):
    c = S[k]; left = SITE; use = {}
    cl = [(w, fillet(p, r) if r else LineString(p)) for w, p, r in c['roads']]
    road = unary_union([l.buffer(w/2, cap_style=2) for w, l in cl] + [Point(p).buffer(13) for p in c['turn']])
    road = road.buffer(8).buffer(-8)
    gate = Point(np.array(cl[0][1].intersection(SITE.exterior).coords[0] if cl[0][1].intersection(SITE.exterior).geom_type == 'Point' else cl[0][1].intersection(SITE.exterior).geoms[0].coords[0])).buffer(26)
    sec7 = LineString(c['sec']).buffer(3.5, cap_style=2, join_style=2)
    road = road.intersection(SITE).difference(GREEN.difference(gate))
    road = big(unary_union([road, sec7.intersection(SITE)]).buffer(.01))
    road = road.intersection(SITE)
    use['道路'] = road; left = left.difference(road)
    g = GREEN.difference(road); left = left.difference(g)
    def fit(area, ax, seed, cur):    # 沿軸向推進到目標面積
        n = np.array(ax); s = np.array(seed); t = np.array([-n[1], n[0]]); lo, hi = 0, 400
        for _ in range(45):
            m = (lo+hi)/2
            z = cur.intersection(Polygon([s+t*400, s-t*400, s-t*400+n*m, s+t*400+n*m]))
            z = big(z) if not z.is_empty else z
            if z.area < area: lo = m
            else: hi = m
        return z
    # 東北側畸零地整段收為滯洪池＋公用設備，界線與南段格網平行，坵塊才方正
    det = ASSUME['滯洪池比例'] * SITE.area; ut = ASSUME['公用設備']
    zone = left.intersection(Polygon([bl(c['strip'], 124), bl(400, 124), bl(400, 400), bl(c['strip'], 400)]))
    zone = zone if zone.geom_type == 'Polygon' else unary_union([q for q in polys(zone) if q.centroid.y > 170])
    band = fit(det + (ut if c['util'] == '帶' else 0), -W, bl(100, 300), zone)
    w0 = min((np.array(p) - SW) @ W for p in band.exterior.coords)
    if c['util'] == '帶':
        use['公用設備用地'] = fit(ut, V, bl(-200, 200), band); use['滯洪池'] = band.difference(use['公用設備用地'])
    else: use['滯洪池'] = band
    left = left.difference(band)
    use['停車場'] = fit(ASSUME['停車場'], U, (40, 480), left); left = left.difference(use['停車場'])
    if c['util'] == '北':
        use['公用設備用地'] = fit(ut, U, (40, 480), left); left = left.difference(use['公用設備用地'])
    lots = polys(left); cuts = list(c['cuts'])
    if c['wcut']: cuts.append([bl(c['wcut'][0]-8, w0), bl(c['wcut'][1], w0)])
    for ln in cuts:
        new = []
        for l in lots:
            r = polys(split(l, LineString(ln))); new += r if min(q.area for q in r) > 1200 else [l]
        lots = new
    sl = [l for l in lots if l.area < 900 or l.buffer(-9).is_empty]
    lots = [l for l in lots if l not in sl]
    use['綠地'] = unary_union([g] + sl)
    use['產業用地'] = lots
    band = unary_union(lots + [use['公用設備用地']]).intersection(BAND)   # 非開放性設施的 10～20 m 一律留空地
    return use, band, cl, sec7
def table(use, band):
    f = TOTAL / SITE.area
    t = {k: (sum(q.area for q in v) if isinstance(v, list) else v.area) * f for k, v in use.items()}
    assert abs(sum(t.values()) - TOTAL) < 1, sum(t.values()) - TOTAL
    return t, band.area * f
if __name__ == '__main__':
    for k in S:
        use, band, cl, _ = build(k); t, b = table(use, band)
        print(k, S[k]['名'], {a: f'{v:.0f} {v/TOTAL:.1%}' for a, v in t.items()}, '隔離空地', round(b), 'lots', [round(l.area) for l in use['產業用地']])
