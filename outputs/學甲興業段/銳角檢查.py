# 列出各用地、倉庫與卸貨場小於 89.5 度的內角（直接量每個折點，沒有圓弧）
from 己案第五稿 import *
def acute(p, lim=89.5): return [(round(float(a), 1), c) for a, c in angles(p) if a < lim]
if __name__ == '__main__':
    d = detail(); print('基地界線', acute(SITE))
    for k, g in d['use'].items():
        for p in (g if isinstance(g, list) else polys(g)): print(k, round(p.area), acute(p))
    for n, p in d['bld']: print(n, acute(p))
    for p in d['yard']: print('卸貨場', acute(p))
