# 己案（使用者選定）細化：副路 10 m、聯結車軌跡、車位與碼頭試排
from 物流配置 import *
from shapely.ops import substring
Q['己']['roads'] = [(15, EAST + [bl(42.2, 197), bl(42.2, 104)], 35),
    (10, [(3, 429), (13.2, 417.8), (21, 396), (23.5, 356), (55, 282), (52, 262), (52, 245), (57, 207), bl(-45, 104), bl(42.2, 104)], 22)]
Q['己']['口寬'] = 12
Q['己']['bld'][1] = ('B倉', [(98, 24), (180, 24), (180, 160), (98, 160)])
Q['己']['yard'][1] = [(53, 62), (98, 62), (98, 160), (53, 160)]
Q['己']['yard'][0] = [(0, 118), (34, 118), (34, 192), (0, 192)]
Un = np.array([-.8924, -.4512]); E0 = np.array([61.5, 452.])
Q['己']['cut'] = [[bl(44, 104), bl(51.5, 94), bl(51.5, 60), bl(93, 60), bl(93, -5)]]
def un(u, n): return tuple(E0 + U*u + Un*n)            # 北段座標：u 沿主路往南、n 離主路中心往西
# 設計車輛（假設，近似 WB-15 半聯結車；法定車長上限 18 m 以內）
VEH = dict(寬=2.5, 曳引軸距=4.0, 前懸=1.2, 轉盤到後軸=10.5, 後懸=2.0)
def sweep(pts, r):
    """前軸中心沿路徑走，回傳整車掃過範圍（曳引車＋拖車）。"""
    L = fillet(pts, r); n = int(L.length/.5); P0 = [np.array(L.interpolate(i*.5).coords[0]) for i in range(n+1)]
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
def detail():
    d = build2('己')
    d['bld'].append(('D棟 理貨／管理', Polygon([un(78, 34), un(146, 34), un(146, 58), un(78, 58)])))
    d['yard'].append(Polygon([un(78, 9), un(146, 9), un(146, 34), un(78, 34)]))
    need = {n: math.ceil(max(p.area-500, 0)/350) for n, p in d['bld']}
    d['need'] = need
    d['car'] = {'B倉': stalls(bl(56, 169.3), V, W, need['B倉'], 2.5, 5.5),
                'C倉': stalls(bl(45, 90), -V, W, need['C倉'], 2.5, 5.5),
                'A倉': stalls(bl(-41, 221), V, W, need['A倉'], 2.5, 5.5),
                'D棟 理貨／管理': stalls(un(148, 36), -np.array(Un)*-1, U, need['D棟 理貨／管理'], 2.5, 5.5)}
    d['truck'] = stalls(un(24, 12), U, Un, 8, 4, 18)
    # 四個動線：順行進主口繞一圈出副口、進 B 場、進 C 場、進 A 場
    loop = [(61.5-.451*1, 452+.89*1), bl(42.2, 197), bl(42.2, 104), bl(-45, 104), (57, 207), (52, 245), (52, 262), (55, 282), (23.5, 356), (21, 396), (13.2, 417.8)]
    d['path'] = {'環行：主口進、副口出': sweep(loop, 22)}
    return d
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
