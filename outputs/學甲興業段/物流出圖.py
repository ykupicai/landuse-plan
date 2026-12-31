from 出圖 import *
from 物流配置 import *
def planq(ax,k,photo=False):
    d=build2(k); use=d['use']; t,b=table(use,d['iso'])
    for n in P:
        if n not in('3','19'): draw(ax,P[n],fc='none',ec='#bbbbbb',lw=.5)
    for n,g in use.items():
        for q in (g if isinstance(g,list) else [g]): draw(ax,q,fc=C[n],ec='#555',lw=.6)
    draw(ax,d['iso'],fc='none',ec='#7a4b86',lw=0,hatch='////',alpha=.45)
    draw(ax,d['lane'],fc='#ffd54a',ec='#555',lw=.6)
    for y in d['yard']: draw(ax,y,fc='#efe4f2',ec='#777',lw=.6,ls=':'); p=y.centroid; ax.text(p.x,p.y,'卸貨場',ha='center',va='center',fontsize=9)
    for n,p in d['bld']:
        draw(ax,p,fc='#8d6a99',ec='k',lw=.8); c=p.centroid; ax.text(c.x,c.y,f'{n}\n{p.area:,.0f}㎡',ha='center',va='center',fontsize=9,color='w')
    for (w,l),nm in zip(d['cl'],('主','副')):
        draw(ax,LineString(l.coords[:2]).buffer(w/2,cap_style=2).difference(SITE),fc='#fbe3b5',ec='#c77f00',lw=1,ls='--')
    for n,s in(('滯洪池','滯洪池'),('停車場','停車與\n貨車待車'),('公用設備用地','公用設備')):
        p=use[n].representative_point(); ax.text(p.x,p.y,s,ha='center',va='center',fontsize=8)
    draw(ax,SITE,fc='none',ec='#d00000',lw=2); ax.set_aspect('equal'); ax.set_xticks([]); ax.set_yticks([])
    return d,t,b
if __name__=='__main__':
    fig,axs=plt.subplots(1,2,figsize=(16,11.5))
    for ax,k in zip(axs,Q):
        d,t,b=planq(ax,k); ax.set_xlim(-35,350); ax.set_ylim(-35,500)
        ax.set_title(f'{k}案　{Q[k]["名"]}\n{Q[k]["說"]}',fontsize=12.5)
        ax.text(205,400,'\n'.join(f'{n} {v/TOTAL:.1%}' for n,v in t.items())+f'\n（其中隔離空地 {b/TOTAL:.1%}）',fontsize=11,va='center')
        ax.text(16,470,'台19線',fontsize=10,rotation=33); ax.annotate('主出入口 15 m',(54,464),(100,480),fontsize=10,arrowprops=dict(arrowstyle='->')); ax.annotate('副出入口 12 m',(7,424),(-32,450),fontsize=10,arrowprops=dict(arrowstyle='->'))
        ax.plot([-25,75],[-22,-22],'k',lw=2); ax.text(25,-18,'100 m',ha='center',fontsize=9); ax.annotate('N',(335,490),(335,455),ha='center',arrowprops=dict(arrowstyle='->'))
    fig.legend(handles=[Patch(fc=c,ec='#555',label=n) for n,c in C.items()]+[Patch(fc='#8d6a99',ec='k',label='倉庫量體（示意）'),Patch(fc='#efe4f2',ec='#777',ls=':',label='卸貨場（示意）'),Patch(fc='#ffd54a',ec='#555',label='加減速轉彎車道 60 m'),Patch(fc='w',ec='#7a4b86',hatch='////',label='隔離空地（不計容積）'),Patch(fc='#fbe3b5',ec='#c77f00',ls='--',label='跨2地號水利地')],loc='lower center',ncol=6,fontsize=11)
    fig.suptitle('學甲區興業段3、19地號　倉儲物流配置第二稿（兩出入口皆在北側臨路側）',fontsize=16,y=.985); fig.tight_layout(rect=(0,.07,1,.97)); fig.savefig('物流二案比較.png',dpi=115)
