# 己案第五稿：全部用直線段，不用圓弧；折點即樁位。
from 基地與工具 import *
import shapely
R2 = lambda P: Polygon([(round(x+O[0], 2)-O[0], round(y+O[1], 2)-O[1]) for x, y in P])      # 樁位座標取到公分
SITE = R2(SITE.exterior.coords[:-1]); _c = SITE.exterior.coords
F0, F1, F2 = _c[0], _c[1], _c[2]; FR = LineString([F0, F1, F2])
IN10 = big(SITE.buffer(-10.02, join_style=2))
def X(p, q, a, b):                                   # 兩直線交點
    p, q, a, b = map(np.array, (p, q, a, b)); d, e = q-p, b-a
    return tuple(p + d*((a-p)[0]*e[1]-(a-p)[1]*e[0])/(d[0]*e[1]-d[1]*e[0]))
def straight(nom, K, start, end, off, step=3, longest=130, short=8, pen=.02):
    """在允許範圍 K 內，用最少的直線段取代曲線 nom；pen 為偏離 nom 的代價（每公尺）。"""
    n = max(2, int(nom.length/step)); C = [(0, 0, start)]
    for i in range(1, n):
        s = nom.length*i/n; a = np.array(nom.interpolate(s-.5).coords[0]); b = np.array(nom.interpolate(s+.5).coords[0]); t = (b-a)/np.hypot(*(b-a))
        C += [(s, o, tuple((a+b)/2+np.array([-t[1], t[0]])*o)) for o in off]
    C.append((nom.length, 0, end)); xy = np.array([c[2] for c in C]); st = np.array([c[0] for c in C]); of = np.abs([c[1] for c in C])
    cost = np.full(len(C), 1e9); cost[0] = 0; prev = [None]*len(C); shapely.prepare(K)
    for i in range(len(C)):
        if cost[i] > 1e8: continue
        J = np.where((st > st[i]) & (st-st[i] < longest))[0]; J = J[np.hypot(*(xy[J]-xy[i]).T) >= short]
        if not len(J): continue
        ok = shapely.covers(K, shapely.linestrings(np.stack([np.broadcast_to(xy[i], (len(J), 2)), xy[J]], 1)))
        c = cost[i]+1+pen*of[J]
        for j, o, q in zip(J, ok, c):
            if o and q < cost[j]: cost[j] = q; prev[j] = i
    assert cost[-1] < 1e8, '找不到直線解'
    k = len(C)-1; out = []
    while k is not None: out.append(tuple(xy[k])); k = prev[k]
    return out[::-1]
SH, IP, IL = .45, .3, -2 # 副路中心往東移，讓西側有餘裕走直線
MID = fillet([(3, 429), (13.2, 417.8), (22.5+SH*.6, 395), (24.8+SH, 356), (56+SH, 283), (53.6+SH, 262), (53+SH, 245), (57.5+SH, 207), bl(-45+SH, 104), bl(42.2, 104)], 22)
S_IN, S_OUT = sweep(smooth(MID.offset_curve(-OFF)), 0), sweep(smooth(MID.offset_curve(OFF)), 0, back=True)
LOOP = [(61.05, 452.89), bl(42.2, 197), bl(42.2, 104)]
import functools
@functools.lru_cache(None)
def plan():
    fr = lambda s: tuple(FR.interpolate(s).coords[0])
    # ---- 主路 15 m：東緣、西緣各只有一個折點 ----
    e1, e2 = un(0, -7.5), un(100, -7.5); w1, w2 = un(0, 7.5), un(100, 7.5)
    Eb = X(e1, e2, bl(49.7, 0), bl(49.7, 9)); Wb = X(w1, w2, bl(34.7, 0), bl(34.7, 9))
    En = X(e1, e2, F1, F2); Wn = X(w1, w2, F1, F2); SEc = bl(49.7, 99)
    trucks = unary_union([S_IN[1], S_OUT[1]]).intersection(WESTV).buffer(.2, join_style=2)
    # ---- 副路外緣（西、南） ----
    J0 = fr(9.5); C1 = bl(-36, 99)
    west = MID.parallel_offset(5.3, 'right') if MID.offset_curve(-5.3).is_empty else MID.offset_curve(-5.3)
    west = smooth(west); a = west.project(Point(J0)); b = west.project(Point(C1)); west = substring(west, a, b)
    K = IN10.union(FR.buffer(24).intersection(SITE)).buffer(.02).difference(trucks).intersection(west.buffer(3)).union(Point(J0).buffer(1)).union(Point(C1).buffer(1))
    Wedge = straight(west, K, J0, C1, np.arange(-1.6, 1.7, .4))
    # ---- 副路內緣（坵塊側），離外緣至少 10 m ----
    outer = LineString(Wedge + [SEc])
    J1 = fr(23.4); P9 = bl(34.7-CH, 109); PA = bl(-13, 109); P8 = bl(34.7, 109+CH)
    inn = smooth(MID.offset_curve(5.6)); inn = substring(inn, inn.project(Point(J1)), inn.project(Point(PA)))
    K2 = SITE.difference(trucks).difference(outer.buffer(9.99)).intersection(inn.buffer(4)).buffer(.01).union(Point(J1).buffer(1.2)).union(Point(PA).buffer(1))
    Iedge = straight(inn, K2, J1, PA, np.arange(IL, 3.3, .3), pen=IP)
    return dict(Eb=Eb, Wb=Wb, En=En, Wn=Wn, SEc=SEc, west=Wedge, inner=Iedge+[P9], P8=P8, C1=C1)
CH = 9                                               # A 坵塊東南角截角
def foot(p, a, b):                                   # p 到直線 ab 的垂足
    p, a, b = map(np.array, (p, a, b)); d = (b-a)/np.hypot(*(b-a)); return tuple(a+d*((p-a)@d))
def hit(p, d, line):                                 # 由 p 沿 d 方向碰到折線的最近點
    p, d = np.array(p), np.array(d); g = LineString([p, p+d*300]).intersection(LineString(line))
    return min((q.coords[0] for q in getattr(g, 'geoms', [g])), key=lambda c: np.hypot(*(np.array(c)-p)))
def perp(p, line):                                   # 由 p 垂直接到折線
    segs = list(zip(line, line[1:])); c = [(foot(p, a, b), a, b) for a, b in segs]
    c = [f for f, a, b in c if LineString([a, b]).distance(Point(f)) < 1e-6]; return min(c, key=lambda f: np.hypot(*(np.array(f)-p)))
def lay(w0, um):
    p = plan(); I, We = p['inner'], p['west']; t = [np.array(z) for z in (F0, F1, F2)]
    def off(k):                                      # 臨路界線往內 k 公尺：西段、東段、折點
        r = []
        for a, b in ((t[0], t[1]), (t[1], t[2])):
            d = (b-a)/np.hypot(*(b-a)); n = np.array([d[1], -d[0]])*k; r.append((a+n, b+n))
        return r+[X(*r[0], *r[1])]
    Wl, l0 = [p['Wn'], p['Wb']], off(3.75); a1, a2, am = X(*l0[0], I[0], I[1]), X(*l0[1], *Wl), l0[2]
    b = off(14.2)[2]; pW, pE = perp(b, I), foot(b, *Wl)
    s1, s2 = un(um, 7.5), un(um, 50); s3 = perp(s2, I)
    m1, m2 = un(155.5, 7.5), un(155.5, 60); m3 = perp(m2, I)
    def ring(q, r):                                  # 內緣上 q 到 r 之間的折點
        L = LineString(I); a, c = L.project(Point(q)), L.project(Point(r)); return [z for z in I if a+.01 < L.project(Point(z)) < c-.01]
    front = [a1, am, a2, pE, b, pW]
    def cham(P, i, k):                               # 頂點 i 截角 k 公尺
        q = np.array(P[i]); u = [np.array(P[(i+j) % len(P)])-q for j in (-1, 1)]; return P[:i]+[tuple(q+z/np.hypot(*z)*k) for z in u]+P[i+1:]
    front = cham(cham(front, 2, 5), 0, 3)            # 兩側截角
    park = [pW, b, pE, s1, s2, s3]+ring(pW, s3)[::-1]
    D = [s3, s2, s1, m1, m2, m3]+ring(s3, m3)[::-1]
    A = [m3, m2, m1, p['Wb'], p['P8']]+[I[-1]]+ring(m3, I[-1])[::-1]
    N1, N2 = ne20()
    r1 = un(213.5, -7.5); r3 = X(*inset(NEV[0], NEV[1]), *N1); y = next(v for v in np.arange(273, 262, -.1) if LineString([(176, v), r3]).distance(Point(NEV[0])) >= 20.03); r2 = X(r1, tuple(np.array(r1)-Un), (176, y), r3); r4 = X(bl(163, 0), bl(163, 9), *N1)
    e1, e2, f = bl(163, w0), X(bl(0, w0), bl(9, w0), *N2[0]), bl(49.7, w0)
    pond = [r1, r2, r3, r4, e1, f, p['Eb']]
    c1, c2, c3, c4 = bl(49.7, 60), bl(93, 60), X(bl(93, 0), bl(93, 9), *SOUTH), p['SEc']
    B = [f, e1, e2]+EASTN+[c3, c2, c1, c4]
    C = [p['C1'], c4, c1, c2, c3]+WESTN
    hull = [p['west'][0], F1, p['En'], p['Eb'], c4]+We[::-1][:-1]
    return node({k: R2(v) for k, v in dict(外框=hull, 前綠=front, 停車場=park, D=D, A=A, 滯洪池=pond, B=B, C=C, 基地=list(SITE.exterior.coords[:-1])).items()}), p

def near(*pts): return [min(IN10.exterior.coords, key=lambda c: math.dist(c, z)) for z in pts]
SOUTH = near((96.2, 55.9), (285.9, 12.4))
def foot_(p, a, b): p, a, b = map(np.array, (p, a, b)); d = (b-a)/np.hypot(*(b-a)); return tuple(a+d*((p-a)@d))
NEV = [min(SITE.exterior.coords, key=lambda c: math.dist(c, z)) for z in ((204.5, 290.2), (219.8, 286.6), (313.3, 208), (326.5, 172.9), (332.7, 138.4))]
def inset(a, b, k=20.03):                            # 界線往內平移 k 公尺
    a, b = np.array(a), np.array(b); d = (b-a)/np.hypot(*(b-a)); n = np.array([d[1], -d[0]])*k; return tuple(a+n), tuple(b+n)
def ne20():                                          # 東北側緊鄰特定農業區（1291～1293 地號）：20 m 純綠帶內緣
    return inset(NEV[1], NEV[2]), [inset(NEV[2], NEV[3])]
EASTN = near((323.9, 130.8), (320.5, 114.8), (289.3, 73.6), (286.4, 62), (288.4, 45.2))
_g = big(SITE.difference(GREEN).simplify(.05)); EASTN = [min(_g.exterior.coords, key=lambda c: math.dist(c, z)) for z in ((307.8, 167.1), (313.4, 140.8), (321.8, 142.6))]+EASTN
_e = inset(NEV[3], NEV[4]); EASTN[0] = X(*inset(NEV[2], NEV[3]), *_e); EASTN[1] = foot_(EASTN[1], *_e)
_f = X(EASTN[1], np.array(EASTN[1])+[-(EASTN[3][1]-EASTN[2][1]), EASTN[3][0]-EASTN[2][0]], EASTN[2], EASTN[3]); EASTN[2] = _f      # 轉折改成直角
EASTN += [X((286, 18), (287, 18), near((288.4, 45.2))[0], SOUTH[1]), X((281, 0), (281, 9), *SOUTH)]
_w = near((96.2, 55.9), (93.1, 70.9), (53.7, 190.3)); WESTN = _w[:2]+[X(bl(-36, 0), bl(-36, 9), _w[1], _w[2])]
def node(G, tol=.03):                                # 相鄰用地共用折點（丁字接點也列為樁位）
    pts = []
    for g in [G['基地']]+[v for k, v in G.items() if k != '基地']:
        for c in g.exterior.coords[:-1]:
            if all(math.dist(c, z) > tol for z in pts): pts.append(c)
    out = {}
    for k, g in G.items():
        r = []
        cs = list(g.exterior.coords)
        for a, b in zip(cs, cs[1:]):
            L = LineString([a, b]); on = [(L.project(Point(z)), z) for z in pts if L.distance(Point(z)) < tol]; r += [z for _, z in sorted(on)]
        r = [z for i, z in enumerate(r) if z != r[i-1]]; out[k] = Polygon(r); assert out[k].is_valid, k
    return out
def bis(fn, lo, hi, target):                         # fn 隨參數遞增
    for _ in range(30):
        m = (lo+hi)/2; lo, hi = (m, hi) if fn(m) < target else (lo, m)
    return round(lo, 1)
UM = bis(lambda m: lay(180, m)[0]['停車場'].area, 40, 90, 2050*(SITE.area/TOTAL))
W0 = bis(lambda m: -lay(m, UM)[0]['滯洪池'].area, 165, 200, -5600.0*(SITE.area/TOTAL))
def build5():
    G, p = lay(W0, UM); S0 = G['基地']; inn = [G[k] for k in ('前綠', '停車場', 'D', 'A')]
    road = G['外框'].difference(unary_union(inn)); lots = [G[k] for k in ('C', 'B', 'A', 'D')]
    rest = S0.difference(unary_union([G[k] for k in G if k != '基地'])); green = unary_union([q for q in polys(rest) if q.area > 1]+[G['前綠']])
    use = {'道路': road, '滯洪池': G['滯洪池'], '停車場': G['停車場'], '綠地': green, '產業用地': lots}
    return use, G, p
def table(use, band):                                # 以取整後的基地面積換算登記面積
    f = TOTAL/SITE.area; t = {a: sum(q.area for q in (v if isinstance(v, list) else [v]))*f for a, v in use.items()}
    assert abs(sum(t.values())-TOTAL) < .01; return t, band.area*f
def stakes(use):                                     # 樁位：各用地折點，去重複
    r = {}
    for k, g in use.items():
        for q in (g if isinstance(g, list) else polys(g)):
            for ring in [q.exterior, *q.interiors]:
                for c in ring.coords[:-1]: r.setdefault((round(c[0]+O[0], 2), round(c[1]+O[1], 2)), set()).add(k)
    return sorted(r.items(), key=lambda t: (-t[0][1], t[0][0]))
def detail():
    use, G, p = build5(); R = lambda *q: Polygon([bl(*c) for c in q])
    d = {'bld': [('A倉', None), ('B倉', R((98, 24), (180, 24), (180, 170), (98, 170))), ('C倉', R((11, 24), (88, 24), (88, 58), (11, 58))),
                 ('D棟 貨運站', Polygon([un(125.5, 12), un(149.5, 12), un(149.5, 56), un(125.5, 56)]))],
         'yard': [R((0, 119), (34, 119), (34, 190), (0, 190)), R((55, 62), (98, 62), (98, 170), (55, 170)), None, Polygon([un(60.5, 9), un(125.5, 9), un(125.5, 50), un(60.5, 50)])]}
    d['bld'][0] = ('A倉', R((-43, 122), (0, 122), (0, 217), (-43, 217)))
    d['need'] = nd = {n: math.ceil(max(q.area-500, 0)/350) for n, q in d['bld']}      # 建技§59：逾500㎡部分每350㎡一輛
    d['car'] = {'B倉': None, 'C倉': None, 'A倉': stalls(bl(-39, 221), V, W, nd['A倉'], 2.5, 5.5), 'D棟 貨運站': stalls(un(117.5, 51), U, Un, nd['D棟 貨運站'], 2.5, 5.5)}
    d['truck'] = stalls(un(24, 12), U, Un, 8, 4, 18)
    d['fleet'] = stalls(un(61.5, 38), U, Un, 6, 3.5, 12)      # 貨運業營業車輛停車位（以最嚴的貨櫃貨運業 45 輛×1/8）
    d['use'], d['lots'] = use, use['產業用地']; d['iso'] = unary_union(d['lots']).intersection(BAND)
    t = [np.array(z) for z in (F0, F1, F2)]; a, b = FR.interpolate(9.5).coords[0], FR.interpolate(69.5).coords[0]
    d['lane'] = Polygon([a, tuple(F1), b]+[tuple(z) for z in lane_in()])
    d['cl'] = [(15, LineString([(48, 474), un(0, 0), X(un(0, 0), un(9, 0), bl(42.2, 0), bl(42.2, 9)), bl(42.2, 99)])),
               (12, LineString([(3, 429), tuple((np.array(p['west'][0])+np.array(p['inner'][0]))/2)]+[tuple(MID.interpolate(MID.project(Point(z))).coords[0]) for z in p['west'][2:-1]]+[bl(-36, 104), bl(42.2, 104)]))]
    loop = [un(0, 0), bl(42.2, 197), bl(42.2, 104), bl(-44, 104), (58.5, 207), (54, 245), (54.6, 262), (57, 283), (25.8, 356), (23.1, 395), (13.2, 417.8)]
    d['path'] = {'環行：主口進、副口出': sweep(loop, 22), '反向環行：副口進、主口出': sweep(loop[::-1], 22), '副路進場': (S_IN[0], S_IN[1].intersection(WESTV), S_IN[2]), '副路出場': (S_OUT[0], S_OUT[1].intersection(WESTV), S_OUT[2])}
    d['yard'][2] = Polygon([bl(-22, 59), bl(43.5, 59), bl(43.5, 93), bl(-22, 93)]); d['car']['C倉'] = stalls(bl(49.2, 62), W, -V, d['need']['C倉'], 2.5, 5.5)      # 小車位移出卸貨場
    n = d['need']; d['car']['B倉'] = stalls(bl(56, W0-6), V, W, n['B倉'], 2.5, 5.5)
    return d
def lane_in():
    r = []
    for a, b, s in ((F0, F1, 9.5), (F1, F2, 69.5)):
        a, b = np.array(a), np.array(b); e = (b-a)/np.hypot(*(b-a)); n = np.array([e[1], -e[0]])*3.75; r.append((a+n, b+n, np.array(FR.interpolate(s).coords[0])+n))
    return [r[1][2], X(r[0][0], r[0][1], r[1][0], r[1][1]), r[0][2]]
def segs(use):                                       # 所有邊長
    return sorted((math.dist(a, b), tuple(round(z) for z in a)) for g in use.values() for q in (g if isinstance(g, list) else polys(g)) for ring in [q.exterior, *q.interiors] for a, b in zip(ring.coords, ring.coords[1:]))
def angles(p):                                       # 所有內角
    r = []
    for ring, s in [(p.exterior, 1)]+[(i, -1) for i in p.interiors]:
        c = [np.array(z) for z in ring.coords[:-1]]; c = c if ring.is_ccw == (s == 1) else c[::-1]
        for i, q in enumerate(c):
            u, v = c[(i+1) % len(c)]-q, c[i-1]-q; r.append((math.degrees(math.atan2(u[0]*v[1]-u[1]*v[0], u@v)) % 360, tuple(round(float(z)) for z in q)))
    return sorted(r)
SITE = build5()[1]['基地']                          # 界線加入與道路、綠地相接的折點，圖、表、樁位共用
if __name__ == '__main__':
    d = detail(); use = d['use']; f = TOTAL/SITE.area; t, b = table(use, d['iso']); road = use['道路']; L = unary_union(d['lots'])
    print('UM', UM, 'W0', W0, {a: f'{v/TOTAL:.2%}' for a, v in t.items()}, '空地', f'{b/TOTAL:.2%}', '坵塊', [round(l.area*f) for l in d['lots']])
    al = [q for g in use.values() for q in (g if isinstance(g, list) else polys(g))]
    print('重疊', round(sum(q.area for q in al)-unary_union(al).area, 4), '未覆蓋', round(SITE.difference(unary_union(al)).area, 4), '樁位', len(stakes(use)), '最短邊', [(round(x, 2), y) for x, y in segs(use)[:8]])
    for k, g in use.items():
        for q in (g if isinstance(g, list) else polys(g)): print(k, round(q.area), '折點', len(q.exterior.coords)-1+sum(len(i.coords)-1 for i in q.interiors), '最小內角', [(round(a, 1), c) for a, c in angles(q)[:3] if a < 90.05])
    X_ = lambda q, k: round(q.difference(k).area, 1)
    for n, p in d['bld']: print(n, round(p.area), '出界', X_(p, L), '壓空地', round(p.intersection(d['iso']).area, 1), '占淨坵塊', f"{p.area/max(d['lots'], key=lambda q: q.intersection(p).area).difference(d['iso']).area:.0%}", '車位', len(d['car'][n]), '車位出界', X_(unary_union(d['car'][n]), L), '壓倉場', round(unary_union(d['car'][n]).intersection(unary_union([q for _, q in d['bld']]+d['yard'])).area, 1))
    for y in d['yard']: print('場', round(y.area), '出界', X_(y, L), '壓倉', round(sum(y.intersection(p).area for _, p in d['bld']), 1))
    print('貨車位出界', X_(unary_union(d['truck']), use['停車場']), '營業車出界', X_(unary_union(d['fleet']), L))
    for n, (l, s, a) in d['path'].items(): print(n, round(l.length), '折角', round(a), '超出路面', [round(q.area, 1) for q in polys(s.intersection(SITE).difference(road)) if q.area > .05], [tuple(round(z) for z in q.centroid.coords[0]) for q in polys(s.intersection(SITE).difference(road)) if q.area > .05])
    print('兩向重疊', round(S_IN[1].intersection(S_OUT[1]).area, 1), '最小間距', round(S_IN[1].distance(S_OUT[1]), 2))
    ne = LineString(NEV[:4]); z = SITE.intersection(ne.buffer(20)).difference(use['綠地']); print('東北側20 m內非綠地', round(z.area, 2))
    We = LineString(plan()['west']+[plan()['SEc']]); In = LineString(plan()['inner']); print('副路最小寬', round(We.distance(In), 2), '最大', round(max(We.distance(Point(z)) for z in In.coords[:-2]), 2))
    print('綠帶最小寬', round(min(SITE.exterior.distance(q) for q in d['lots']+[use['滯洪池']]), 2), '西側綠帶對副路', round(LineString([z for z in plan()['west'][2:]]).distance(LineString(SITE.exterior.coords[-13:])), 2))
