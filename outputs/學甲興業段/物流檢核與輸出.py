import ezdxf
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from 物流配置 import *
f=TOTAL/SITE.area; R={}
for k in Q:
    d=build2(k); u=d['use']; t,b=table(u,d['iso']); p=lambda x:f'{x/TOTAL:.1%}'; L=unary_union(d['lots'])
    miss=BAND.difference(unary_union([u['綠地'],u['道路'],u['滯洪池'],u['停車場'],d['iso']]).buffer(.05)).area
    m10=SITE.difference(SITE.buffer(-9.9,join_style=2)).difference(unary_union([u['綠地'],u['道路']]).buffer(.05)).area
    gaps=SITE.difference(SITE.buffer(-9.9,join_style=2)).intersection(u['道路']).difference(FR.buffer(40)).area
    gfa=sum(x.area for _,x in d['bld']); net=t['產業用地']-b; cars=math.ceil((gfa-500)/350)
    gap=abs(d['mouth'][0]-d['mouth'][1])-13.5
    touch=[round(l.buffer(.5).intersection(u['道路']).area/.5) for l in d['lots']]
    over=[(n,round(x.difference(L).area,1),round(x.intersection(d['iso']).area,1)) for n,x in d['bld']]
    yo=[round(y.difference(L).area,1) for y in d['yard']]; by=[round(x.intersection(y).area,1) for _,x in d['bld'] for y in d['yard']]
    print(k,'隔離缺',round(miss,1),'綠帶缺',round(m10,1),'北側以外綠帶被路切',round(gaps,1),'兩口淨距',round(gap,1),'坵塊',[round(l.area*f) for l in d['lots']],'臨路',touch,'倉',over,'場',yo,'倉場重疊',max(by),'樓地板',round(gfa),'車位',cars,p(t['產業用地']),p(b),p(t['產業用地']-b), {a:p(v) for a,v in t.items()})
    R[k]=dict(d=d,t=t,b=b,rows=[
     ('行業能否進駐','產業園區各種用地用途及使用規範辦法§3','倉儲業（含儲配運輸物流）可用產業用地（一）','全部產業用地（一）','符合；若以汽車貨運業登記，改屬產業用地（二），上限為產業用地30%'),
     ('產業用地','產業創新條例§39','≥60%',p(t['產業用地']),'符合' if t['產業用地']/TOTAL>=.6 else '不符'),
     ('　隔離空地若改成綠地','（敏感度，非法定項目）','60%',p(t['產業用地']-b),'低於60%'),
     ('公共設施','產業創新條例§39；用地用途辦法§6','≥20%',p(TOTAL-t['產業用地']),'符合'),
     ('綠地（不含滯洪池）','用地用途辦法§6；審議作業規範第9編17點','≥10%',p(t['綠地']),'符合'),
     ('兩條獨立聯絡道路','審議作業規範第8編8點','主要≥15 m、緊急≥7 m','主15 m、副12 m，都接台19線','寬度符合；兩口接同一條路是否算「獨立」待審查認定'),
     ('出入口開口寬度','使用者指定','≥10 m',f'15 m／12 m，兩口淨距約 {gap:.0f} m','符合'),
     ('加減速轉彎車道','審議作業規範第9編9點','≥60 m，設於基地','臨路側留60 m長、3.75 m寬','已留；與台19線間隔2地號水利地，須加蓋或改道才能用'),
     ('大門多車道與暫停空間','審議作業規範第9編9點','多車道大門＋暫停空間',f'入口旁停車與待車區 {t["停車場"]:,.0f} ㎡','空間已留；車道數與長度待交通量計算'),
     ('主要運貨道路車道寬','審議作業規範第9編10點','每車道≥3.75 m','主路可配3車道11.25 m；副路2車道7.5 m','符合（橫斷面待設計）'),
     ('轉彎半徑','審議作業規範第9編10點','依最大車輛設計','草案路口內角採15 m（假設）','無法判定（車型未定）'),
     ('區內道路與人行道','審議作業規範第9編11、12點','主要≥12 m、次要≥10 m；逾10 m設人行道合計≥1.5 m','15 m／12 m','寬度符合；人行道可容納'),
     ('周邊隔離20 m','審議作業規範第8編7點','≥20 m',f'缺口 {miss:.0f} ㎡','待認定（綠帶＋道路或空地湊足）' if miss<5 else '有缺口'),
     ('附設停車位','建築技術規則設計施工編§59','倉庫逾500㎡部分每350㎡一輛（都市計畫外）',f'單層量體 {gfa:,.0f} ㎡約需 {cars} 輛','停得下，待配置；樓層增加須重算'),
     ('園區環評面積門檻','環評認定標準§4','非都市土地≥10公頃','8.21公頃','未達；其他區位條件未查'),
     ('貨櫃集散站','審議作業規範第7編1～3點','聯絡道路≥20 m','15 m','如果實際經營貨櫃集散站，主路要加寬到20 m'),
     ('透水、綠覆、出流管制','審議作業規範第9編15、16點；出流管制','30%、60%、依核定計畫','－','無法判定')])
    doc=ezdxf.new('R2000'); doc.units=6; m=doc.modelspace()
    def put(g,l,c):
        if l not in doc.layers: doc.layers.add(l,color=c)
        for q in polys(g):
            for ring in [q.exterior,*q.interiors]: m.add_lwpolyline([(x+O[0],y+O[1]) for x,y in ring.coords[:-1]],close=True,dxfattribs={'layer':l})
    put(SITE,'基地範圍',1)
    for n in P:
        if n not in('3','19'): put(P[n],'鄰地地籍',8)
    for n,c in {'產業用地':6,'道路':8,'綠地':3,'滯洪池':5,'停車場':9,'公用設備用地':30}.items():
        for q in (u[n] if isinstance(u[n],list) else [u[n]]): put(q,n,c)
    put(d['iso'],'隔離空地',200); put(d['lane'],'加減速車道',2)
    for _,x in d['bld']: put(x,'倉庫量體',210)
    for y in d['yard']: put(y,'卸貨場',211)
    doc.layers.add('道路中心線',color=2)
    for _,l in d['cl']: m.add_lwpolyline([(x+O[0],y+O[1]) for x,y in l.coords],dxfattribs={'layer':'道路中心線'})
    doc.saveas(f'物流_{k}案.dxf')
wb=Workbook(); w=wb.active; w.title='面積'; w.append(['用地','戊案（㎡）','比例','己案（㎡）','比例'])
for n in ['產業用地','道路','綠地','滯洪池','停車場','公用設備用地']: w.append([n]+[x for k in Q for x in(round(R[k]['t'][n],2),R[k]['t'][n]/TOTAL)])
w.append(['合計']+[x for k in Q for x in(round(sum(R[k]['t'].values()),2),1)]); w.append(['其中隔離空地']+[x for k in Q for x in(round(R[k]['b'],2),R[k]['b']/TOTAL)])
for i in range(3): w.append([f'{"ABC"[i]}倉單層量體']+[x for k in Q for x in(round(R[k]['d']['bld'][i][1].area),None)])
for s in ('面積以登記面積 82,062.93 ㎡ 為準；地籍線由圖磚描繪，非界址成果。','滯洪池6%、公用設備1,200㎡、停車待車2,600㎡、路口半徑15 m 都是規劃假設。','倉庫與卸貨場只用來測試放不放得下，不是建築設計。'): w.append([s])
v=wb.create_sheet('法規檢核'); v.append(['項目','依據','標準','戊案','戊案結果','己案','己案結果'])
for a,c in zip(R['戊']['rows'],R['己']['rows']): v.append(list(a)+list(c[3:]))
v.append(['審議作業規範＝非都市土地開發審議作業規範（111.05.20）。只列本階段看得出來的項目，不是法定審查結論。'])
for s in (w,v):
    for c in s[1]: c.font=Font(bold=True); c.fill=PatternFill('solid',fgColor='DDE6EE')
    for c in 'ABCDEFG': s.column_dimensions[c].width=20 if s is w else 32
    s.freeze_panes='B2'
for row in w.iter_rows(min_row=2,max_row=12,min_col=2,max_col=5):
    for c in row: c.number_format='#,##0.00' if c.column%2==0 else '0.0%'
for row in v.iter_rows(min_row=2,max_row=18):
    for c in row: c.alignment=Alignment(wrap_text=True,vertical='top')
wb.save('物流_面積與法規檢核.xlsx')
