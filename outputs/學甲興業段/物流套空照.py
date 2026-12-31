import re
src=open('套空照.py').read(); exec(src[:src.index('fig,axs')])
from 物流配置 import *
fig,axs=plt.subplots(1,2,figsize=(16,11.4))
for ax,k in zip(axs,Q):
    ax.imshow(np.asarray(im),extent=(0,w,h,0),transform=M+ax.transData); d=build2(k); u=d['use']
    draw(ax,u['道路'],fc='#ffe45c',ec='k',lw=.8,alpha=.8); draw(ax,u['滯洪池'],fc='#3a8fd0',ec='w',alpha=.55); draw(ax,u['綠地'],fc='#4fbf3f',ec='none',alpha=.4); draw(ax,u['停車場'],fc='#ddd',ec='w',alpha=.6)
    for _,l in d['cl']: draw(ax,LineString(l.coords[:2]).buffer(_/2,cap_style=2).difference(SITE),fc='#ff9d2e',ec='k',lw=.8,alpha=.85)
    draw(ax,d['lane'],fc='#ff9d2e',ec='k',lw=.5)
    for _,b in d['bld']: draw(ax,b,fc='#7b5a88',ec='w',lw=1,alpha=.75)
    draw(ax,SITE,fc='none',ec='r',lw=2); ax.set_xlim(-60,370); ax.set_ylim(-40,530); ax.set_aspect('equal'); ax.set_xticks([]); ax.set_yticks([]); ax.set_title(f'{k}案　{Q[k]["名"]}',fontsize=14)
fig.suptitle('倉儲物流配置套正射影像（底圖：國土測繪中心，浮水印標示 2023）',fontsize=15,y=.99); fig.tight_layout(rect=(0,0,1,.97)); fig.savefig('物流二案套空照.png',dpi=100)
