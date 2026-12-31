# 第二稿：兩個出入口都開在北側臨路側（台19線），作倉儲物流。沿用 骨架草案.py 的基地與座標。
import math
from 骨架草案 import *
PAR = dict(滯洪池比例=.06, 公用設備=1200, 主口=15.0, 副口=12.0, 車道寬=3.75, 車道長=60.0, 轉角半徑=15)
F0, F1, F2 = (0, 406), (27.3, 430.4), (76.4, 461.5)          # 北側臨路界線（西→東）
FR = LineString([F0, F1, F2])
EAST = [(48, 474), (61.5, 452)]                               # 對準南7線路口
WEST = [(3, 429), (13.2, 417.8), (24, 398), (25.5, 360), (56.5, 283), (49, 250)]
Q = {}
Q['戊'] = dict(名='短環兩大倉', 說='兩臂在北段底部相接成環，南段整塊留給兩座大倉，中間共用卸貨場',
  roads=[(15, EAST + [bl(22, 215), bl(22, 176)], 35), (12, WEST + [bl(-84, 176), bl(84, 176)], 22)],
  turn=[], cut=[], strip=29.5, stage=2600,
  bld=[('A倉', [(-9, 62), (62, 62), (62, 158), (-42, 158), (-42, 113)]), ('B倉', [(110, 24), (180, 24), (180, 158), (110, 158)]), ('C倉', None)],
  yard=[[(62, 24), (110, 24), (110, 164), (62, 164)]])
Q['己'] = dict(名='長環三中倉', 說='兩臂再往南延伸後相接，分成三個可獨立營運的倉儲坵塊',
  roads=[(15, EAST + [bl(45, 197), bl(45, 104)], 35), (12, WEST + [(52, 222), bl(-46, 104), bl(45, 104)], 22)],
  turn=[], cut=[[bl(49, 103), bl(49, 60), bl(92, 60), bl(92, -5)]], strip=30, stage=2600,
  bld=[('A倉', [(-43, 120), (0, 120), (0, 200), (-43, 200)]), ('B倉', [(98, 24), (180, 24), (180, 165), (98, 165)]), ('C倉', [(11, 24), (45, 24), (88, 24), (88, 58), (-4, 58)])],
  yard=[[(0, 118), (35, 118), (35, 192), (0, 192)], [(53, 62), (98, 62), (98, 165), (53, 165)], [(-22, 60), (45, 60), (45, 96), (-22, 96)]])
def build2(k):
    c = Q[k]; use = {}; cl = [(w, fillet(p, r)) for w, p, r in c['roads']]
    core = unary_union([l.buffer(w/2, cap_style=2, join_style=2) for w, l in cl])
    from shapely.ops import substring
    if c.get('口寬'): core = core.union(substring(cl[1][1], 0, 40).buffer(c['口寬']/2, cap_style=2))   # 副口段加寬
    if c.get('加寬') is not None: core = core.union(c['加寬'])   # 彎道會車加寬
    r = PAR['轉角半徑']; road = core.buffer(r).buffer(-r)
    corridor = unary_union([LineString(l.coords).buffer(max(w, c.get('口寬', 0))/2, cap_style=2).intersection(FR.buffer(24)) for w, l in cl])
    # 加減速轉彎車道：沿臨路界線，終點接主出入口西緣，長 60 m
    e = FR.project(Point(FR.intersection(cl[0][1]).coords[0])) - PAR['主口']/2
    s0 = e - PAR['車道長']
    from shapely.ops import substring
    lane = substring(FR, s0, e).buffer(-PAR['車道寬'], single_sided=True, join_style=2)
    lane = lane.intersection(SITE)
    body = road.intersection(SITE).difference(GREEN.difference(corridor))
    road = big(unary_union([body, lane]).buffer(.02)).intersection(SITE)
    # 車道後方仍留足 10 m 綠帶
    g = unary_union([GREEN, lane.buffer(10, join_style=2).intersection(SITE)]).difference(road)
    use['道路'] = road; left = SITE.difference(road).difference(g)
    def fit(area, ax, seed, cur):
        n = np.array(ax); s = np.array(seed); t = np.array([-n[1], n[0]]); lo, hi = 0, 400
        for _ in range(45):
            m = (lo+hi)/2; z = cur.intersection(Polygon([s+t*400, s-t*400, s-t*400+n*m, s+t*400+n*m]))
            z = big(z) if not z.is_empty else z
            if z.area < area: lo = m
            else: hi = m
        return z
    zone = left.intersection(Polygon([bl(c['strip'], 124), bl(400, 124), bl(400, 400), bl(c['strip'], 400)]))
    zone = big(zone)
    band = fit(PAR['滯洪池比例']*SITE.area + PAR['公用設備'], -W, bl(100, 300), zone)
    use['公用設備用地'] = fit(PAR['公用設備'], V, bl(-200, 200), band) if PAR['公用設備'] else Polygon()
    use['滯洪池'] = band.difference(use['公用設備用地']); left = left.difference(band)
    use['停車場'] = fit(c['stage'], U, (30, 480), left); left = left.difference(use['停車場'])
    lots = polys(left)
    for ln in c['cut']:
        new = []
        for l in lots:
            rr = polys(split(l, LineString(ln))); new += rr if rr and min(q.area for q in rr) > 1200 else [l]
        lots = new
    sl = [l for l in lots if l.area < 900 or l.buffer(-9).is_empty]; lots = [l for l in lots if l not in sl]
    use['綠地'] = unary_union([g]+sl); use['產業用地'] = lots
    if use['公用設備用地'].is_empty: use.pop('公用設備用地')
    iso = unary_union(lots+[use.get('公用設備用地', Polygon())]).intersection(BAND)
    b = []
    for n, p in c['bld']:
        L = unary_union(lots)
        if p is None:                      # 北段兩臂之間：順北段方向的矩形
            nl = max((l for l in lots if l.centroid.y > 200), key=lambda l: l.area)
            nn = nl.buffer(-6); best = None
            ang = math.degrees(math.atan2(-U[1], -U[0]))
            from shapely.affinity import rotate
            rn = rotate(nn, -ang, origin=(0, 0)); x0, y0, x1, y1 = rn.bounds
            xs = np.linspace(x0, x1, 45); ys = np.linspace(y0, y1, 35); best = (0, None)
            from shapely.prepared import prep
            pr = prep(rn.buffer(.01))
            for i in range(45):
                for j in range(i+6, 45):
                    for a in range(35):
                        for d in range(a+6, 35):
                            A = (xs[j]-xs[i])*(ys[d]-ys[a])
                            if A > best[0] and pr.contains(box(xs[i], ys[a], xs[j], ys[d])): best = (A, box(xs[i], ys[a], xs[j], ys[d]))
            # 靠東側主路留 18 m 寬卸貨空間
            q = best[1]; bx = q.bounds; q = box(bx[0], bx[1]+18, bx[2], bx[3]) if k == '戊' else box(bx[0], bx[1]+18, bx[2], bx[3])
            b.append((n, rotate(q, ang, origin=(0, 0))))
        else: b.append((n, Polygon([bl(*t) for t in p]).buffer(0)))
    yd = [Polygon([bl(*t) for t in y]) for y in c['yard']]
    mouth = [FR.project(Point(FR.intersection(l).coords[0])) for _, l in cl]
    return dict(use=use, iso=iso, cl=cl, bld=b, yard=yd, lane=lane, mouth=mouth, lots=lots, s0=s0, e=e)
if __name__ == '__main__':
    f = TOTAL/SITE.area
    for k in Q:
        d = build2(k); t, b = table(d['use'], d['iso']); L = unary_union(d['lots'])
        print(k, {a: f'{v/TOTAL:.1%}' for a, v in t.items()}, '空地', f'{b/TOTAL:.1%}', '口位', [round(x, 1) for x in d['mouth']], '臨路長', round(FR.length, 1), '車道起', round(d['s0'], 1), '車道長面積', round(d['lane'].area))
        print('  坵塊', [round(l.area*f) for l in d['lots']], '倉', [(n, round(p.area), '超出坵塊', round(p.difference(L).area), '侵入隔離', round(p.intersection(d['iso']).area)) for n, p in d['bld']], '場', [(round(y.area), round(y.difference(L).area)) for y in d['yard']])
