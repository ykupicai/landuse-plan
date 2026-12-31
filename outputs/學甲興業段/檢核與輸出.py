import json, math, ezdxf
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from 骨架草案 import *
import 出圖 as G
from PIL import Image
from pyproj import Transformer
N7=Point(59,477)   # 南7線與台19線路口中心（正射影像目視）
NAMES=['產業用地','道路','綠地','滯洪池','停車場','公用設備用地']
res={}
def check(k):
    use,band,cl,sec=build(k); t,b=table(use,band); L=use['產業用地']
    pub=TOTAL-t['產業用地']; iso=unary_union([use['綠地'],use['道路'],use['滯洪池'],use['停車場'],band])
    miss=BAND.difference(iso.buffer(.05)).area
    gate=use['道路'].intersection(SITE.difference(SITE.buffer(-10,join_style=2)))
    miss10=SITE.difference(SITE.buffer(-9.9,join_style=2)).difference(use['綠地'].buffer(.05)).difference(gate.buffer(.2)).area
    touch=[l.buffer(.5).intersection(use['道路']).area/.5 for l in L]
    acc={n:use[n].buffer(.5).intersection(use['道路']).area/.5 for n in('停車場','公用設備用地')}
    neck=SITE.buffer(-25).geom_type=='Polygon'
    mouth=cl[0][1].intersection(SITE.exterior); mouth=mouth if mouth.geom_type=='Point' else mouth.geoms[0]
    off=abs((np.array(mouth.coords[0])-np.array(N7.coords[0]))@np.array([.85,.527]))
    out=sec.difference(SITE).area/7
    ov=sum(L[i].intersection(L[j]).area for i in range(len(L)) for j in range(i))
    r=lambda x:x/TOTAL
    rows=[('產業用地比例','產業創新條例§39','≥60%',f'{r(t["產業用地"]):.1%}','符合' if r(t["產業用地"])>=.6 else '不符'),
     ('　隔離空地改算綠地後的產業用地','（敏感度，非法定項目）','60%',f'{r(t["產業用地"]-b):.1%}','低於60%' if r(t["產業用地"]-b)<.6 else '仍達60%'),
     ('公共設施比例','產業創新條例§39；審議作業規範第9編17點','≥20%',f'{r(pub):.1%}','符合' if r(pub)>=.2 else '不符'),
     ('綠地比例（不含滯洪池）','同上','≥10%',f'{r(t["綠地"]):.1%}','符合' if r(t["綠地"])>=.1 else '不符'),
     ('周邊隔離20公尺','審議作業規範第8編7點；農變審查要點','≥20 m',f'缺口 {miss:.0f} ㎡','待認定（以空地、道路湊足，須經審查同意）' if miss<5 else '有缺口'),
     ('緩衝綠帶最小寬度','審議作業規範第8編7點第2項','≥10 m；鄰特定農業區≥20 m',f'出入口以外缺口 {miss10:.0f} ㎡','符合（東北側分區待查證）' if miss10<5 else '有缺口'),
     ('基地連接寬度','審議作業規範第8編6點','≥50 m','內縮25 m仍為一整塊' if neck else '內縮25 m後斷開','符合' if neck else '不符'),
     ('主要聯絡道路','審議作業規範第8編8點','≥15 m','草案15 m，跨2地號水利地','待取得使用同意'),
     ('第二條獨立聯絡道路','審議作業規範第8編8點','≥7 m',f'基地外構想長約 {out:.0f} m','待取得土地或同意'),
     ('區內道路寬度','審議作業規範第9編11點','主要12／次要10／服務8 m','15／12 m','符合'),
     ('透水面積','審議作業規範第9編15點','≥30%',f'綠地＋隔離空地 {r(t["綠地"]+b):.1%}','無法判定（坵塊內鋪面未定）'),
     ('綠覆率','審議作業規範第9編16點','≥60%','－','無法判定'),
     ('公共停車場','審議作業規範第9編8點','車輛預估數×0.2',f'{t["停車場"]:,.0f} ㎡（假設）','無法判定（產業類別未定）'),
     ('滯洪池','出流管制計畫','依核定計畫',f'{t["滯洪池"]:,.0f} ㎡（假設6%）','無法判定（未做水理計算）')]
    res[k]=dict(t=t,b=b,rows=rows,lots=[l.area*TOTAL/SITE.area for l in L],off=off,touch=touch,acc=acc)
    print(k,{a:f'{r(v):.1%}' for a,v in t.items()},'空地',f'{r(b):.1%}','淨',f'{r(t["產業用地"]-b):.1%}','缺',round(miss),round(miss10),'頸',neck,'臨路',[round(x) for x in touch],{a:round(v) for a,v in acc.items()},'路口偏',round(off),'外長',round(out),'重疊',round(ov,2),'坵塊',[round(x) for x in res[k]['lots']])
    return use,band,cl,sec
B={k:check(k) for k in S}
wb=Workbook(); ws=wb.active; ws.title='面積比較'
ws.append(['用地']+[x for k in S for x in(f'{k}案（㎡）','比例')])
for n in NAMES: ws.append([n]+[x for k in S for x in(round(res[k]['t'][n],2),res[k]['t'][n]/TOTAL)])
ws.append(['合計']+[x for k in S for x in(round(sum(res[k]['t'].values()),2),1)])
ws.append(['其中隔離空地（不計容積）']+[x for k in S for x in(round(res[k]['b'],2),res[k]['b']/TOTAL)])
ws.append(['產業坵塊數']+[x for k in S for x in(len(res[k]['lots']),None)])
ws.append(['最小～最大坵塊（㎡）']+[x for k in S for x in(f"{min(res[k]['lots']):,.0f}～{max(res[k]['lots']):,.0f}",None)])
for s in ('面積以登記面積 82,062.93 ㎡ 為準，依圖形比例換算；地籍線由官方圖磚描繪，非界址成果。','滯洪池 6%、停車場 1,800 ㎡、公用設備 1,500 ㎡ 是規劃假設，不是計算結果。','草案假設既有地上物拆除。'): ws.append([s])
w2=wb.create_sheet('法規檢核'); w2.append(['項目','依據','標準']+[x for k in S for x in(f'{k}案',f'{k}案結果')])
for i in range(len(res['甲']['rows'])):
    w2.append(list(res['甲']['rows'][i][:3])+[x for k in S for x in res[k]['rows'][i][3:]])
w2.append(['審議作業規範＝非都市土地開發審議作業規範（111.05.20）。只列本階段看得出來的項目，不是法定審查結論。'])
for w in (ws,w2):
    for c in w[1]: c.font=Font(bold=True); c.fill=PatternFill('solid',fgColor='DDE6EE'); c.alignment=Alignment(wrap_text=True,vertical='center')
    w.freeze_panes='B2'; w.column_dimensions['A'].width=32
    for c in 'BCDEFGHIJK': w.column_dimensions[c].width=16 if w is ws else 24
for row in ws.iter_rows(min_row=2,max_row=9,min_col=2):
    for c in row: c.number_format='#,##0.00' if c.column%2==0 else '0.0%'
for row in w2.iter_rows(min_row=2,max_row=15):
    for c in row: c.alignment=Alignment(wrap_text=True,vertical='top')
wb.save('面積與法規檢核.xlsx')
COL={'產業用地':6,'道路':8,'綠地':3,'滯洪池':5,'停車場':9,'公用設備用地':30}
for k,(use,band,cl,sec) in B.items():
    d=ezdxf.new('R2000'); d.units=6; m=d.modelspace()
    def put(g,l,c):
        if l not in d.layers: d.layers.add(l,color=c)
        for q in polys(g):
            for r in [q.exterior,*q.interiors]: m.add_lwpolyline([(x+O[0],y+O[1]) for x,y in r.coords[:-1]],close=True,dxfattribs={'layer':l})
    put(SITE,'基地範圍',1)
    for n in P:
        if n not in('3','19'): put(P[n],'鄰地地籍',8)
    for n in NAMES:
        for q in (use[n] if n=='產業用地' else [use[n]]): put(q,n,COL[n])
    put(band,'隔離空地',200); put(sec.difference(SITE),'第二通路構想',10)
    d.layers.add('道路中心線',color=2)
    for w,l in cl: m.add_lwpolyline([(x+O[0],y+O[1]) for x,y in l.coords],dxfattribs={'layer':'道路中心線'})
    d.saveas(f'{k}案.dxf')
