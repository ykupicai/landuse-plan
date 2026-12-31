# 學甲區興業段 3、19 地號：基地、格網座標、綠帶範圍與聯結車軌跡工具（第五稿用）
# 只依非都市土地法規。座標為區域座標（公尺），原點 O，EPSG:3826。
import json, math
import numpy as np
from shapely.geometry import shape, Polygon, LineString, Point, box
from shapely.ops import unary_union, split, substring
from shapely.affinity import translate
O = (167451.177, 2571496.511)
REG = {'3': 3630.35, '19': 78432.58}; TOTAL = sum(REG.values())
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
Un = np.array([-.8924, -.4512]); E0 = np.array([61.5, 452.])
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
def smooth(l):                                       # 去除平移後的折點，每公尺取一點
    l = l if l.geom_type == 'LineString' else max(l.geoms, key=lambda q: q.length)
    return LineString([l.interpolate(i).coords[0] for i in np.arange(0, l.length, 1)])
OFF = 3.2                                            # 兩向車輛各偏離中心線
FR0 = LineString([(0, 406), (27.3, 430.4), (76.4, 461.5)])   # 北側臨路界線（近似）
WESTV = Polygon([bl(-400, -50), bl(36, -50), bl(36, 480), bl(-400, 480)]).union(FR0.buffer(60))   # 只算副路，不含與主路相接處
