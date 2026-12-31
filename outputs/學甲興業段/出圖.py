import json, math
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import PathPatch, Patch
from matplotlib.path import Path
import numpy as np
from 骨架草案 import *
fp='/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'; fm.fontManager.addfont(fp); plt.rcParams['font.family']=fm.FontProperties(fname=fp).get_name(); plt.rcParams['axes.unicode_minus']=False
C={'產業用地':'#c9a3cf','道路':'#ffffff','綠地':'#8cc276','滯洪池':'#7db7de','停車場':'#c9c9c9','公用設備用地':'#e0a35c'}
def draw(ax,g,**kw):
    for q in polys(g):
        vs,cs=[],[]
        for r in [q.exterior,*q.interiors]:
            xy=list(r.coords); vs+=xy; cs+=[Path.MOVETO]+[Path.LINETO]*(len(xy)-2)+[Path.CLOSEPOLY]
        ax.add_patch(PathPatch(Path(vs,cs),**kw))
def plan(ax,k,label=True):
    use,band,cl,sec=build(k); t,b=table(use,band)
    for n in P:
        if n not in('3','19'): draw(ax,P[n],fc='none',ec='#bbbbbb',lw=.5)
    for n,g in use.items():
        for q in (g if isinstance(g,list) else [g]): draw(ax,q,fc=C[n],ec='#555555',lw=.6)
    draw(ax,band,fc='none',ec='#7a4b86',lw=0,hatch='////',alpha=.45)
    draw(ax,sec.difference(SITE),fc='#f4c7c7',ec='#c0392b',lw=1,ls='--')
    l0=cl[0][1]
    draw(ax,LineString(S[k]['roads'][0][1][:2]).buffer(7.5,cap_style=2).difference(SITE),fc='#fbe3b5',ec='#c77f00',lw=1,ls='--')
    draw(ax,SITE,fc='none',ec='#d00000',lw=2)
    if label:
        for i,q in enumerate(sorted(use['產業用地'],key=lambda q:-q.centroid.y),1):
            p=q.buffer(-6).representative_point() if not q.buffer(-6).is_empty else q.representative_point()
            c=q.centroid if q.buffer(-8).contains(q.centroid) else p
            ax.text(c.x,c.y,f'{i}\n{q.area*TOTAL/SITE.area:,.0f}㎡',ha='center',va='center',fontsize=8)
        for n,s in(('滯洪池','滯洪池'),('停車場','停車場'),('公用設備用地','公用設備')):
            p=use[n].representative_point(); ax.text(p.x,p.y,s,ha='center',va='center',fontsize=7)
    ax.set_aspect('equal'); ax.set_xlim(-95,365); ax.set_ylim(-60,500); ax.set_xticks([]); ax.set_yticks([])
    return t,b
EXT={'西':'第二通路：向西接工業區內道路（他人土地）','東南':'第二通路：東南角接魚塭間通路往南53線（待拓寬）','東北':'第二通路：沿19-1、3-1水利地接台19線（待同意）'}
if __name__=='__main__':
    fig,axs=plt.subplots(2,2,figsize=(15,18.5))
    for ax,k in zip(axs.flat,S):
        t,b=plan(ax,k); ax.set_title(f'{k}案　{S[k]["名"]}\n{EXT[S[k]["ex"]]}',fontsize=13)
        ax.text(230,400,'\n'.join(f'{n} {v/TOTAL:.1%}' for n,v in t.items())+f'\n（其中隔離空地 {b/TOTAL:.1%}）',fontsize=9.5,va='center')
        ax.text(60,488,'台19線',fontsize=9); ax.plot([-90,10],[-45,-45],'k',lw=2); ax.text(-40,-40,'100 m',ha='center',fontsize=8)
        ax.annotate('N',(-80,492),(-80,455),ha='center',arrowprops=dict(arrowstyle='->'),fontsize=10)
    fig.legend(handles=[Patch(fc=c,ec='#555',label=n) for n,c in C.items()]+[Patch(fc='w',ec='#7a4b86',hatch='////',label='隔離空地（不計容積）'),Patch(fc='#f4c7c7',ec='#c0392b',ls='--',label='第二通路構想（基地外）'),Patch(fc='#fbe3b5',ec='#c77f00',ls='--',label='主出入口跨2地號水利地')],loc='lower center',ncol=5,fontsize=11)
    fig.suptitle('學甲區興業段3、19地號　產業園區骨架草案（非都市土地）',fontsize=17,y=.985)
    fig.tight_layout(rect=(0,.045,1,.975)); fig.savefig('四案比較.png',dpi=110)
