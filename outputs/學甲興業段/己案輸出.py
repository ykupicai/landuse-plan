import ezdxf
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from 己案細化 import *
d=detail(); f=TOTAL/SITE.area; u=d['use']; t,b=table(u,d['iso']); p=lambda x:f'{x/TOTAL:.1%}'
wb=Workbook(); w=wb.active; w.title='面積'; w.append(['用地','面積（㎡）','比例','第二稿己案比例'])
old={'產業用地':.6013,'道路':.1147,'綠地':.1781,'滯洪池':.06,'停車場':.0318,'公用設備用地':.0147}
for n in old: w.append([n,round(t[n],2),t[n]/TOTAL])
w.append(['合計',round(sum(t.values()),2),1]); w.append(['其中隔離空地（不計容積）',round(b,2),b/TOTAL]); w.delete_cols(4)
x=wb.create_sheet('倉儲坵塊'); x.append(['坵塊','坵塊面積（㎡）','扣隔離空地後（㎡）','倉庫量體（㎡）','量體占比','法定停車（輛）','卸貨場深度（m）'])
info={'A倉':34,'B倉':45,'C倉':34}
rows=[]
for l in d['lots']:
    bs=[(n,q) for n,q in d['bld'] if l.contains(q.centroid)]; net=l.difference(d['iso']).area*f; a=sum(q.area for _,q in bs)
    dep='、'.join({'A倉':'A 34','B倉':'B 45','C倉':'C 34'}.get(n,'D 25（小貨車）') for n,_ in bs)
    rows.append(['＋'.join(n[:2] for n,_ in bs),round(l.area*f),round(net),round(a),a/net,sum(d['need'][n] for n,_ in bs),dep])
for r in sorted(rows): x.append(r); print(r)
v=wb.create_sheet('法規檢核'); v.append(['項目','依據','標準','本案','結果'])
for r in [
 ('行業別','產業園區各種用地用途及使用規範辦法§3、§4','倉儲業用產業用地（一）；汽車貨運業屬產業用地（二），≤產業用地30%','以倉儲業規劃','符合'),
 ('產業用地','產業創新條例§39','≥60%',p(t['產業用地']),'符合'),
 ('公共設施','產業創新條例§39','≥20%',p(TOTAL-t['產業用地']),'符合'),
 ('綠地','用地用途辦法§6；審議作業規範第9編17點','≥10%，不含滯洪池',p(t['綠地']),'符合'),
 ('隔離空地若須改為綠地','（敏感度，非法定項目）','產業用地仍須≥60%',p(t['產業用地']-b),'低於60%，須先取得審查單位同意'),
 ('聯絡道路','審議作業規範第8編8點','兩條以上獨立；主要≥15 m、緊急≥7 m','主出入口15 m；副出入口12 m、副路10 m','寬度符合；都接台19線是否算獨立待認定'),
 ('區內道路','審議作業規範第9編11點','主要≥12 m、次要≥10 m','15 m／10 m','符合'),
 ('人行道','審議作業規範第9編12點','寬度逾10 m的道路，合計≥1.5 m','主路1.5 m；副路剛好10 m','符合；副出入口加寬段（12 m）須一併設計'),
 ('運貨車道','審議作業規範第9編10點','每車道≥3.75 m','3.75 m','符合'),
 ('轉彎半徑','審議作業規範第9編10點','依最大車輛設計','以全長約17 m聯結車模擬環行一圈，未超出路面','環行可行；倒車靠碼頭與台19線轉入未模擬'),
 ('轉彎車道','審議作業規範第9編9點','≥60 m','臨路側留60 m','須跨2地號水利地才能使用'),
 ('多車道大門與暫停空間','審議作業規範第9編9點','須設置','貨車待車8格','車道數待交通量計算'),
 ('附設停車','建築技術規則設計施工編§59','倉庫逾500㎡部分每350㎡一輛（都市計畫外）',f'以單層量體計 {sum(d["need"].values())} 輛，已在各坵塊排入','符合；增加樓層須重算'),
 ('公共停車場','審議作業規範第9編8點','車輛預估數×0.2',f'{t["停車場"]:,.0f} ㎡','無法判定'),
 ('透水、綠覆、出流管制','審議作業規範第9編15、16點；出流管制','30%、60%、依核定計畫','－','無法判定')]: v.append(r)
for s in wb:
    for c in s[1]: c.font=Font(bold=True); c.fill=PatternFill('solid',fgColor='DDE6EE')
    for c in 'ABCDEFG': s.column_dimensions[c].width=34 if s is v else 22
    for r in s.iter_rows(min_row=2):
        for c in r: c.alignment=Alignment(wrap_text=True,vertical='top')
    s.freeze_panes='B2'
for r in w.iter_rows(min_row=2,max_row=9): r[1].number_format='#,##0.00'; r[2].number_format='0.0%'
for r in x.iter_rows(min_row=2): r[4].number_format='0.0%'; [setattr(c,'number_format','#,##0') for c in r[1:4]]
n=w.max_row+2
for i,s in enumerate(('面積以登記面積 82,062.93 ㎡ 為準；地籍線由圖磚描繪，非界址成果。','滯洪池6%、公用設備1,200㎡、停車待車2,600㎡為規劃假設。','聯結車尺寸為假設：車寬2.5 m、曳引車軸距4.0 m、轉盤到後軸10.5 m。')): w.cell(n+i,1,s)
wb.save('己案細化_面積與檢核.xlsx')
doc=ezdxf.new('R2000'); doc.units=6; m=doc.modelspace()
def put(g,l,c):
    if l not in doc.layers: doc.layers.add(l,color=c)
    for q in polys(g):
        for ring in [q.exterior,*q.interiors]: m.add_lwpolyline([(a+O[0],e+O[1]) for a,e in ring.coords[:-1]],close=True,dxfattribs={'layer':l})
put(SITE,'基地範圍',1)
for k in P:
    if k not in('3','19'): put(P[k],'鄰地地籍',8)
for k,c in {'產業用地':6,'道路':8,'綠地':3,'滯洪池':5,'停車場':9,'公用設備用地':30}.items():
    for q in (u[k] if isinstance(u[k],list) else [u[k]]): put(q,k,c)
put(d['iso'],'隔離空地',200); put(d['lane'],'轉彎車道',2)
for _,q in d['bld']: put(q,'倉庫量體',210)
for q in d['yard']: put(q,'卸貨場',211)
for s in d['car'].values():
    for q in s: put(q,'小車位',7)
for q in d['truck']: put(q,'貨車待車位',7)
for _,s,_a in d['path'].values(): put(s,'聯結車掃過範圍',150)
doc.layers.add('道路中心線',color=2)
for _,l in d['cl']: m.add_lwpolyline([(a+O[0],e+O[1]) for a,e in l.coords],dxfattribs={'layer':'道路中心線'})
doc.saveas('己案細化.dxf'); print('dxf錯誤',len(doc.audit().errors))
