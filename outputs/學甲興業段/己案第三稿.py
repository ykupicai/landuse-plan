# 己案第三稿：副路雙向（彎道加寬會車）、不留公用設備用地、北段一塊供貨運業（產業用地（二））
from 物流配置 import *
from shapely.ops import substring
PAR['公用設備'] = 0
Q['己']['roads'] = [(15, EAST + [bl(42.2, 197), bl(42.2, 104)], 35),
    (10, [(3, 429), (13.2, 417.8), (22.5, 395), (24.8, 356), (56, 283), (53.6, 262), (53, 245), (57.5, 207), bl(-45, 104), bl(42.2, 104)], 22)]
Q['己']['口寬'] = 12
Q['己']['bld'][1] = ('B倉', [(98, 24), (180, 24), (180, 170), (98, 170)])
Q['己']['yard'][1] = [(55, 62), (98, 62), (98, 170), (55, 170)]
Q['己']['yard'][0] = [(0, 119), (34, 119), (34, 190), (0, 190)]
Un = np.array([-.8924, -.4512]); E0 = np.array([61.5, 452.])
CUT2 = 166
Q['己']['cut'] = [[bl(44, 104), bl(51.5, 94), bl(51.5, 60), bl(93, 60), bl(93, -5)]]
def un(u, n): return tuple(E0 + U*u + Un*n)            # 北段座標：u 沿主路往南、n 離主路中心往西
# 設計車輛（假設，近似 WB-15 半聯結車；法定車長上限 18 m 以內）
VEH = dict(寬=2.5, 曳引軸距=4.0, 前懸=1.2, 轉盤到後軸=10.5, 後懸=2.0)
def sweep(pts, r, back=False):
    """前軸中心沿路徑走，回傳整車掃過範圍（曳引車＋拖車）。"""
    L = pts if isinstance(pts, LineString) else fillet(pts, r)
    if back: L = LineString(list(L.coords)[::-1])
    n = int(L.length/.5); P0 = [np.array(L.interpolate(i*.5).coords[0]) for i in range(n+1)]
    d = P0[1]-P0[0]; h1 = h2 = math.atan2(d[1], d[0]); out = []; art = 0
    def rect(o, h, a, b):
        c, s = np.array([math.cos(h), math.sin(h)]), np.array([-math.sin(h), math.cos(h)]); w = VEH['寬']/2
        return Polygon([o+c*a+s*w, o+c*b+s*w, o+c*b-s*w, o+c*a-s*w])
    rear = P0[0]-VEH['曳引軸距']*np.array([math.cos(h1), math.sin(h1)]); ax = rear-VEH['轉盤到後軸']*np.array([math.cos(h2), math.sin(h2)])
    for p in P0:
        v = p-rear; h1 = math.atan2(v[1], v[0]); rear = p-VEH['曳引軸距']*v/np.hypot(*v)     # 後軸被拖著走
        q = rear-ax; h2 = math.atan2(q[1], q[0]); ax = rear-VEH['轉盤到後軸']*q/np.hypot(*q)
        art = max(art, abs((h1-h2+math.pi) % (2*math.pi)-math.pi))
        out += [rect(rear, h1, 0, VEH['曳引軸距']+VEH['前懸']), rect(ax, h2, -VEH['後懸'], VEH['轉盤到後軸']+.5)]
    return L, unary_union(out), math.degrees(art)
def stalls(o, dx, dy, n, w, l):
    o, dx, dy = map(np.array, (o, dx, dy)); return [Polygon([o+dx*w*i, o+dx*w*(i+1), o+dx*w*(i+1)+dy*l, o+dx*w*i+dy*l]) for i in range(n)]
Q['己']['bld'][0] = ('A倉', [(-43, 120), (0, 120), (0, 215), (-43, 215)])
Q['己']['cut'].append([un(CUT2, -20), un(CUT2, 95)])
_w, _p, _r = Q['己']['roads'][1]; MID = fillet(_p, _r)
def smooth(l):                                       # 去除平移後的折點，每公尺取一點
    l = l if l.geom_type == 'LineString' else max(l.geoms, key=lambda q: q.length)
    return LineString([l.interpolate(i).coords[0] for i in np.arange(0, l.length, 1)])
OFF = 3.2                                            # 兩向車輛各偏離中心線
IN_, OUT_ = smooth(MID.offset_curve(OFF)), smooth(MID.offset_curve(-OFF))
# 路線由副口往主路；靠右行駛：進場走右側（中心線右邊），出場反向走其右側
WESTV = Polygon([bl(-400, -50), bl(36, -50), bl(36, 480), bl(-400, 480)]).union(FR.buffer(60))   # 只算副路，不含與主路相接處
S_IN, S_OUT = sweep(OUT_, 0), sweep(IN_, 0, back=True)
CORE10 = MID.buffer(5, cap_style=2)
need_ = unary_union([S_IN[1], S_OUT[1]]).buffer(.5, join_style=2)
Q['己']['加寬'] = need_.difference(CORE10).difference(GREEN).intersection(WESTV).intersection(SITE).buffer(-.05).buffer(.05)
def detail():
    d = build2('己')
    d['bld'].append(('D棟 貨運站', Polygon([un(136, 12), un(160, 12), un(160, 56), un(136, 56)])))
    d['yard'].append(Polygon([un(68, 9), un(136, 9), un(136, 50), un(68, 50)]))
    d['need'] = {n: math.ceil(max(p.area-500, 0)/350) for n, p in d['bld']}
    nd = d['need']
    d['car'] = {'B倉': stalls(bl(56, BS), V, W, nd['B倉'], 2.5, 5.5), 'C倉': stalls(bl(45, 88), -V, W, nd['C倉'], 2.5, 5.5),
                'A倉': stalls(bl(-39, 221), V, W, nd['A倉'], 2.5, 5.5), 'D棟 貨運站': stalls(un(128, 51), U, Un, nd['D棟 貨運站'], 2.5, 5.5)}
    d['truck'] = stalls(un(24, 12), U, Un, 8, 4, 18)
    d['fleet'] = stalls(un(68, 38), U, Un, 6, 3.5, 12)      # 貨運業營業車輛停車位（以最嚴的貨櫃貨運業 45 輛×1/8）
    loop = [(61.05, 452.89), bl(42.2, 197), bl(42.2, 104), bl(-45, 104), (57, 207), (52, 245), (52, 262), (55, 282), (23.5, 356), (21, 396), (13.2, 417.8)]
    d['path'] = {'環行：主口進、副口出': sweep(loop, 22), '反向環行：副口進、主口出': sweep(loop[::-1], 22), '副路進場': (S_IN[0], S_IN[1].intersection(WESTV), S_IN[2]), '副路出場': (S_OUT[0], S_OUT[1].intersection(WESTV), S_OUT[2])}
    return d
BS = 179.8
if __name__ == '__main__':
    d = detail(); f = TOTAL/SITE.area; t, b = table(d['use'], d['iso']); road = d['use']['道路']; L = unary_union(d['lots'])
    core = unary_union([l.buffer(w/2, cap_style=2) for w, l in d['cl']]).intersection(SITE)
    print({a: f'{v/TOTAL:.2%}' for a, v in t.items()}, '空地', f'{b/TOTAL:.2%}', '路面被綠帶削掉', round(core.difference(road).area, 1), '坵塊', [round(l.area*f) for l in d['lots']])
    for n, p in d['bld']: print(n, round(p.area), '出界', round(p.difference(L).area, 1), '壓空地', round(p.intersection(d['iso']).area, 1), '車位', d['need'][n])
    for y in d['yard']: print('場', round(y.area), '出界', round(y.difference(L).area, 1), '壓倉', round(sum(y.intersection(p).area for _, p in d['bld']), 1))
    for n, s in d['car'].items():
        u = unary_union(s); print('車', n, len(s), '出界', round(u.difference(L).area, 1), '壓倉', round(sum(u.intersection(p).area for _, p in d['bld']), 1), '壓空地', round(u.intersection(d['iso']).area, 1))
    u = unary_union(d['truck']); print('貨車位', len(d['truck']), '出停車場', round(u.difference(d['use']['停車場']).area, 1))
    for n, (l, s, a) in d['path'].items():
        ins = s.intersection(SITE); o = [q for q in polys(ins.difference(road.buffer(.05))) if q.area > .2]
        wd = max(ins.intersection(LineString([np.array(l.interpolate(i).coords[0])+np.array(z)*15 for z in (-m, m)])).length for i in range(25, int(l.length)-15, 3) for m in [np.array([-(l.interpolate(i+1).y-l.interpolate(i).y), l.interpolate(i+1).x-l.interpolate(i).x])])
        print(n, round(l.length), '折角', round(a), '超出路面', [round(q.area, 1) for q in o], '最大掃過寬', round(wd, 1), '離路緣最近', round(min(road.exterior.distance(Point(p)) for p in ins.intersection(SITE.buffer(-12)).exterior.coords), 1))
    print('兩向掃過範圍重疊', round(S_IN[1].intersection(S_OUT[1]).intersection(SITE).area, 1), '最小間距', round(S_IN[1].distance(S_OUT[1]), 2), '加寬面積', round(Q['己']['加寬'].area))
    print('疊到綠帶', round(unary_union([S_IN[1], S_OUT[1]]).intersection(d['use']['綠地']).area, 1))
    for q in polys(Q['己']['加寬']):
        if q.area > 5: print('  加寬段', [round(x) for x in q.bounds], round(q.area))
    ind = t['產業用地']; print('各坵塊占產業用地', [f'{l.area*f/ind:.1%}' for l in d['lots']], '占全區', [f'{l.area*f/TOTAL:.1%}' for l in d['lots']])
    h = np.array(d['use']['滯洪池'].exterior.coords); print('滯洪池下緣 w', round(min((c-SW)@W for c in h), 1))
    for n in ('fleet',): u = unary_union(d[n]); print(n, '出界', round(u.difference(L).area, 1), '壓倉', round(sum(u.intersection(p).area for _, p in d['bld']), 1))
    rd = road.buffer(0); ws = []
    for i in range(45, int(MID.length)-30, 2):
        a, c = np.array(MID.interpolate(i).coords[0]), np.array(MID.interpolate(i+1).coords[0]); v = c-a; m = np.array([-v[1], v[0]])
        ws.append(rd.intersection(LineString([a-m*12, a+m*12])).length)
    print('副路寬 最小／最大', round(min(ws), 1), round(max(ws), 1))
    lo = [(i, round(x, 2)) for i, x in zip(range(45, 999, 2), ws) if x < 10]; print('窄於10 m處', lo[:3], [tuple(round(c) for c in MID.interpolate(i).coords[0]) for i, _ in lo[:3]])
