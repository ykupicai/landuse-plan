import json, math
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import PathPatch, Patch
from matplotlib.path import Path
import numpy as np
import os
fp='/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'
if not os.path.exists(fp): fp='C:/Windows/Fonts/msjh.ttc'
fm.fontManager.addfont(fp); plt.rcParams['font.family']=fm.FontProperties(fname=fp).get_name(); plt.rcParams['axes.unicode_minus']=False
C={'產業用地':'#c9a3cf','道路':'#ffffff','綠地':'#8cc276','滯洪池':'#7db7de','停車場':'#c9c9c9'}
def draw(ax,g,**kw):
    for q in polys(g):
        vs,cs=[],[]
        for r in [q.exterior,*q.interiors]:
            xy=list(r.coords); vs+=xy; cs+=[Path.MOVETO]+[Path.LINETO]*(len(xy)-2)+[Path.CLOSEPOLY]
        ax.add_patch(PathPatch(Path(vs,cs),**kw))
from 己案第五稿 import *
from matplotlib.patches import Rectangle
d=detail(); use=d['use']; t,b=table(use,d['iso']); f=TOTAL/SITE.area
fig=plt.figure(figsize=(17,15.2)); ax=fig.add_axes([.01,.03,.66,.92])
for n in P:
    if n not in('3','19'): draw(ax,P[n],fc='none',ec='#bbb',lw=.5)
for n,g in use.items():
    for q in (g if isinstance(g,list) else [g]): draw(ax,q,fc=C[n],ec='#555',lw=.7)
draw(ax,d['iso'],fc='none',ec='#7a4b86',lw=0,hatch='////',alpha=.45); draw(ax,d['lane'],fc='#ffd54a',ec='#555',lw=.6)
fr=max(d['lots'],key=lambda q:q.centroid.y); draw(ax,fr,fc='#f0b7c4',ec='#555',lw=.7)
for y in d['yard']: draw(ax,y,fc='#efe4f2',ec='#777',lw=.6,ls=':')
for n,p in d['bld']: draw(ax,p,fc='#8d6a99',ec='k',lw=.9); c=p.centroid; ax.text(c.x,c.y,f'{n.replace(" ",chr(10))}\n{p.area:,.0f}㎡',ha='center',va='center',fontsize=9.5 if p.area>2000 else 8,color='w')
for s in d['car'].values():
    for q in s: draw(ax,q,fc='w',ec='#333',lw=.4)
for q in d['fleet']: draw(ax,q,fc='#fff6d6',ec='#333',lw=.6)
for q in d['truck']: draw(ax,q,fc='#eee',ec='#333',lw=.6)
for k,c in (('副路進場','#2b7bba'),('副路出場','#d9822b')):
    ln,sw,_=d['path'][k]; draw(ax,sw.intersection(use['道路'].buffer(.3)),fc=c,ec='none',alpha=.38)
    for i in (90,190,300):
        a0,c0=ln.interpolate(i).coords[0],ln.interpolate(i+9).coords[0]; ax.annotate('',c0,a0,arrowprops=dict(arrowstyle='-|>',color=c,lw=1.7))
for (w,ln),pt in zip(d['cl'],(None,None)): draw(ax,LineString(ln.coords[:2]).buffer((15 if w==15 else 13.9)/2,cap_style=2).difference(SITE),fc='#fbe3b5',ec='#c77f00',lw=1,ls='--')
ax.annotate('主出入口 15 m',(54,464),(95,482),fontsize=10.5,arrowprops=dict(arrowstyle='->')); ax.annotate('副出入口 13.9 m',(7,424),(-33,446),fontsize=10.5,arrowprops=dict(arrowstyle='->')); ax.text(16,468,'台19線',fontsize=11,rotation=33)
def lab(x,y,s,fs=9,**k): ax.text(x,y,s,ha='center',va='center',fontsize=fs,**k)
for w,(v0,v1,ww,s) in enumerate([(0,34,150,'A卸貨場\n深34 m'),(55,98,115,'B卸貨場\n深43 m'),(-22,43.5,76,'C卸貨場\n深34 m')]): lab(*bl((v0+v1)/2,ww),s)
lab(*un(97.5,24),'貨運站\n調度場',9); ax.annotate('營業車輛 6 格',un(79.5,48),(-34,300),fontsize=9.5,arrowprops=dict(arrowstyle='->'))
for n,s in(('滯洪池','滯洪池'),): p=use[n].representative_point(); lab(p.x,p.y,s)
p=use['停車場'].centroid; ax.annotate('貨車待車 8 格',(p.x-6,p.y),(-33,p.y-8),fontsize=9.5,arrowprops=dict(arrowstyle='->'))
lab(*un(150,0),'主路 15 m',8.5,rotation=-63); lab(*bl(0,104),'副路 10 m（雙向）',8.5,rotation=-13)
ax.plot([-28,72],[-22,-22],'k',lw=2); lab(22,-17,'100 m'); ax.annotate('N',(335,490),(335,460),ha='center',fontsize=12,arrowprops=dict(arrowstyle='->'))
draw(ax,SITE,fc='none',ec='#d00000',lw=2.2); ax.set_xlim(-37,350); ax.set_ylim(-35,500); ax.set_aspect('equal'); ax.set_xticks([]); ax.set_yticks([])
ax.set_title('學甲區興業段3、19地號　倉儲物流配置（己案第五稿）',fontsize=16)
bx=fig.add_axes([.69,.62,.3,.33]); bx.axis('off')
ind2=fr.area*f; rows=[[n,f'{v:,.0f}',f'{v/TOTAL:.1%}'] for n,v in t.items()]+[['　其中產業用地（二）',f'{ind2:,.0f}',f'{ind2/TOTAL:.1%}'],['合計',f'{TOTAL:,.0f}','100%'],['　其中隔離空地',f'{b:,.0f}',f'{b/TOTAL:.1%}']]
tb=bx.table(cellText=rows,colLabels=['用地','㎡','比例'],loc='upper center',colWidths=[.46,.28,.22],cellLoc='right'); tb.auto_set_font_size(False); tb.set_fontsize(11); tb.scale(1,1.75)
for (i,j),c in tb.get_celld().items(): c.set_edgecolor('#bbb'); (c.set_facecolor('#dde6ee') if i==0 else None); (c.set_text_props(ha='left') if j==0 else None)
def sect(y,title,parts):
    sx=fig.add_axes([.69,y,.3,.12]); x=0
    for n,w,c in parts:
        sx.add_patch(Rectangle((x,0),w,1,fc=c,ec='#333')); sx.text(x+w/2,.5,f'{n}\n{w:g}',ha='center',va='center',fontsize=8); x+=w
    sx.set_xlim(-.3,15.3); sx.set_ylim(-.1,1.1); sx.axis('off'); sx.set_title(title+f'（合計 {x:g} m）',fontsize=11,loc='left')
sect(.44,'主路斷面示意',[('人行',1.5,'#e8d9b8'),('植栽',1.25,'#8cc276'),('車道',3.75,'#ddd'),('車道',3.75,'#ddd'),('車道',3.75,'#ddd'),('路肩',1,'#eee')])
sect(.28,'副路直線段斷面示意',[('路肩',1.25,'#eee'),('車道',3.75,'#ddd'),('車道',3.75,'#ddd'),('路肩',1.25,'#eee')])
fig.text(.69,.2,'各用地界線都是直線段，沒有圓弧\n副路寬 10～13.9 m，彎道供兩輛聯結車會車\n車輛掃過範圍是行車軌跡，不是用地界線',fontsize=10.5)
fig.legend(handles=[Patch(fc=c,ec='#555',label=n) for n,c in C.items()]+[Patch(fc='#f0b7c4',ec='#555',label='產業用地（二）貨運業'),Patch(fc='#8d6a99',ec='k',label='倉庫量體（示意）'),Patch(fc='#efe4f2',ec='#777',ls=':',label='卸貨場（示意）'),Patch(fc='#2b7bba',alpha=.4,label='聯結車進場範圍'),Patch(fc='#d9822b',alpha=.4,label='聯結車出場範圍'),Patch(fc='#ffd54a',ec='#555',label='轉彎車道 60 m'),Patch(fc='w',ec='#7a4b86',hatch='////',label='隔離空地（不計容積）'),Patch(fc='#fbe3b5',ec='#c77f00',ls='--',label='跨2、1-1地號水利地')],loc='lower right',bbox_to_anchor=(.985,.04),ncol=2,fontsize=11)
fig.savefig('己案第五稿_平面圖.png',dpi=110)

# ---- 樁位圖 ----
K=stakes(use); fig,ax=plt.subplots(figsize=(15,18)); 
for n,g in use.items():
    for q in (g if isinstance(g,list) else polys(g)): draw(ax,q,fc=C[n],ec='#333',lw=.9,alpha=.45)
draw(ax,SITE,fc='none',ec='#d00000',lw=1.8); O2=[]
import itertools
xy=[(c[0]-O[0],c[1]-O[1]) for c,_ in K]
for i,(x,y) in enumerate(xy,1):
    ax.plot(x,y,'o',ms=4,color='k')
    best=min(((dx*r,dy*r) for r in (5,8,11) for dx,dy in ((1,0),(-1,0),(0,1),(0,-1),(.8,.8),(-.8,.8),(.8,-.8),(-.8,-.8))),key=lambda o:sum(max(0,8-math.dist((x+o[0],y+o[1]),z))**2 for z in O2)+sum(max(0,5-math.dist((x+o[0],y+o[1]),z))**2 for z in xy)+math.hypot(*o)*.3)
    p=(x+best[0],y+best[1]); O2.append(p); ax.plot([x,p[0]],[y,p[1]],'k',lw=.4); ax.text(*p,str(i),fontsize=8.5,ha='center',va='center',bbox=dict(fc='w',ec='none',pad=.6,alpha=.85))
ax.set_xlim(-15,350); ax.set_ylim(-12,475); ax.set_aspect('equal'); ax.axis('off'); ax.set_title(f'己案第五稿樁位圖（{len(K)} 點，編號同樁位座標表）',fontsize=16)
fig.savefig('己案第五稿_樁位圖.png',dpi=110,bbox_inches='tight')
