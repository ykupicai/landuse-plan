import sys
from 出圖 import *
from pyproj import Transformer
from PIL import Image
D=''
T=Transformer.from_crs(4326,3826,always_xy=True)
im=Image.open(D+'底圖_正射影像.jpg').convert('RGB'); j=json.load(open(D+'底圖_正射影像.json')); K=256*2**j['z']
def loc(px,py):
    lon=(px+j['x0'])/K*360-180; lat=math.degrees(math.atan(math.sinh(math.pi*(1-2*(py+j['y0'])/K))))
    x,y=T.transform(lon,lat); return x-O[0],y-O[1]
w,h=im.size; A,Bx,Cc=loc(0,0),loc(w,0),loc(0,h)
from matplotlib.transforms import Affine2D
M=Affine2D(np.array([[(Bx[0]-A[0])/w,(Cc[0]-A[0])/h,A[0]],[(Bx[1]-A[1])/w,(Cc[1]-A[1])/h,A[1]],[0,0,1]]))
fig,axs=plt.subplots(2,2,figsize=(15,16.4))
for ax,k in zip(axs.flat,S):
    ax.imshow(np.asarray(im),extent=(0,w,h,0),transform=M+ax.transData)
    use,band,cl,sec=build(k)
    draw(ax,use['道路'],fc='#ffe45c',ec='k',lw=.8,alpha=.75); draw(ax,use['滯洪池'],fc='#3a8fd0',ec='w',lw=.8,alpha=.55); draw(ax,use['綠地'],fc='#4fbf3f',ec='none',alpha=.4)
    for q in use['產業用地']: draw(ax,q,fc='none',ec='w',lw=1)
    draw(ax,sec.difference(SITE),fc='#ff5050',ec='w',lw=.6,alpha=.8); draw(ax,SITE,fc='none',ec='r',lw=2)
    ax.set_xlim(-155,545); ax.set_ylim(-170,520); ax.set_aspect('equal'); ax.set_xticks([]); ax.set_yticks([]); ax.set_title(f'{k}案　{S[k]["名"]}',fontsize=14)
fig.suptitle('草案套正射影像（底圖：國土測繪中心，浮水印標示 2023）',fontsize=15,y=.99); fig.tight_layout(rect=(0,0,1,.98)); fig.savefig('四案套空照.png',dpi=100)
