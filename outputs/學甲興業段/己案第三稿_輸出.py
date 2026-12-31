import ezdxf
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill
from 己案第三稿 import *
d=detail(); f=TOTAL/SITE.area; u=d['use']; t,b=table(u,d['iso']); p=lambda x:f'{x/TOTAL:.1%}'
fr=max(d['lots'],key=lambda q:q.centroid.y); i2=fr.area*f; i2r=i2/t['產業用地']
wb=Workbook(); w=wb.active; w.title='面積'; w.append(['用地','面積（㎡）','比例'])
for n in ('產業用地','道路','綠地','滯洪池','停車場'): w.append([n,round(t[n],2),t[n]/TOTAL])
w.append(['合計',round(sum(t.values()),2),1]); w.append(['其中隔離空地（不計容積）',round(b,2),b/TOTAL]); w.append(['其中產業用地（二）（貨運業）',round(i2,2),i2/TOTAL])
x=wb.create_sheet('倉儲坵塊'); x.append(['坵塊','坵塊面積（㎡）','扣隔離空地後（㎡）','倉庫量體（㎡）','量體占比','法定停車（輛）','卸貨場深度（m）'])
info={'A倉':34,'B倉':45,'C倉':34}
rows=[]
for l in d['lots']:
    bs=[(n,q) for n,q in d['bld'] if l.contains(q.centroid)]; net=l.difference(d['iso']).area*f; a=sum(q.area for _,q in bs)
    dep='、'.join({'A倉':'A 34','B倉':'B 43','C倉':'C 34'}.get(n,'調度場 41') for n,_ in bs)
    rows.append(['＋'.join(n[:2] for n,_ in bs),round(l.area*f),round(net),round(a),a/net,sum(d['need'][n] for n,_ in bs),dep])
for r in sorted(rows): x.append(r); print(r)
v=wb.create_sheet('法規檢核'); v.append(['項目','依據','標準','本案','結果'])
for r in [
 ('行業別','產業園區各種用地用途及使用規範辦法§3、§4','倉儲業用產業用地（一）；汽車貨運業屬產業用地（二），≤產業用地30%',f'北段一塊作產業用地（二），占產業用地 {i2r:.1%}','符合；整塊供貨運業使用以這一塊為限'),
 ('同棟混合使用','同辦法§4第3項','支援產業樓地板≤該棟30%','貨運站獨立一棟','不適用；A、B、C倉若分租貨運業，每棟≤30%'),
 ('貨運業車輛與停車場','汽車運輸業審核細則§4及附件','汽車貨運業貨車20輛以上；貨櫃貨運業曳引車15輛、半拖車30輛以上；停車位按車輛數1/8','以較嚴的45輛計，需6格，已排6格（3.5×12 m）','數量符合；車道面積須≥停車場10%，資本額與修車廠由業者備妥'),
 ('貨運停車場出入口','同細則附件第四點','距路口、消防栓、站牌、加油站10 m以上','開向園區內道路','待查消防栓與站牌位置'),
 ('產業用地','產業創新條例§39','≥60%',p(t['產業用地']),'符合'),
 ('公共設施','產業創新條例§39','≥20%',p(TOTAL-t['產業用地']),'符合'),
 ('綠地','用地用途辦法§6；審議作業規範第9編17點','≥10%，不含滯洪池',p(t['綠地']),'符合'),
 ('隔離空地若須改為綠地','（敏感度，非法定項目）','產業用地仍須≥60%',p(t['產業用地']-b),'低於60%，須先取得審查單位同意'),
 ('聯絡道路','審議作業規範第8編8點','兩條以上獨立；主要≥15 m、緊急≥7 m','主出入口15 m；副出入口12 m、副路10 m（雙向）','寬度符合；都接台19線是否算獨立待認定'),
 ('區內道路','審議作業規範第9編11點','主要≥12 m、次要≥10 m','15 m／10 m','符合'),
 ('人行道','審議作業規範第9編12點','寬度逾10 m的道路，合計≥1.5 m','主路1.5 m；副路直線段10 m','符合；副路彎道加寬處與出入口段逾10 m，是否須設人行道待確認'),
 ('運貨車道','審議作業規範第9編10點','每車道≥3.75 m','3.75 m','符合'),
 ('轉彎半徑','審議作業規範第9編10點','依最大車輛設計','以全長約17 m聯結車模擬：兩個方向繞行都未超出路面；副路兩車會車最小間距約1.2 m','可行；倒車靠碼頭與台19線轉入未模擬'),
 ('轉彎車道','審議作業規範第9編9點','≥60 m','臨路側留60 m','須跨2地號水利地才能使用'),
 ('多車道大門與暫停空間','審議作業規範第9編9點','須設置','貨車待車8格','車道數待交通量計算'),
 ('附設停車','建築技術規則設計施工編§59','倉庫逾500㎡部分每350㎡一輛（都市計畫外）',f'以單層量體計 {sum(d["need"].values())} 輛，已在各坵塊排入','符合；增加樓層須重算'),
 ('公共停車場','審議作業規範第9編8點','車輛預估數×0.2',f'{t["停車場"]:,.0f} ㎡','無法判定'),
 ('既有樹木','審議作業規範總編42點','樹高10 m以上，或5 m以上且達500㎡的樹林應原地保存；得於區內移植；經林業主管機關核可才可砍伐','規劃假設全部拆除','須先做樹木調查；達標準者要移植或取得核可'),
 ('公用設備用地','使用者決定','－','不單獨劃設','污水、配電由各坵塊自行處理，待各主管機關與台電確認'),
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
for i,s in enumerate(('面積以登記面積 82,062.93 ㎡ 為準；地籍線由圖磚描繪，非界址成果。','滯洪池6%、停車待車2,600㎡為規劃假設。','聯結車尺寸為假設：車寬2.5 m、曳引車軸距4.0 m、轉盤到後軸10.5 m。')): w.cell(n+i,1,s)
wb.save('己案第三稿_面積與檢核.xlsx')
doc=ezdxf.new('R2000'); doc.units=6; m=doc.modelspace()
def put(g,l,c):
    if l not in doc.layers: doc.layers.add(l,color=c)
    for q in polys(g):
        for ring in [q.exterior,*q.interiors]: m.add_lwpolyline([(a+O[0],e+O[1]) for a,e in ring.coords[:-1]],close=True,dxfattribs={'layer':l})
put(SITE,'基地範圍',1)
for k in P:
    if k not in('3','19'): put(P[k],'鄰地地籍',8)
for k,c in {'產業用地':6,'道路':8,'綠地':3,'滯洪池':5,'停車場':9}.items():
    for q in (u[k] if isinstance(u[k],list) else [u[k]]): put(q,k,c)
put(fr,'產業用地（二）貨運業',230); [put(q,'營業車輛停車位',7) for q in d['fleet']]; put(d['iso'],'隔離空地',200); put(d['lane'],'轉彎車道',2)
for _,q in d['bld']: put(q,'倉庫量體',210)
for q in d['yard']: put(q,'卸貨場',211)
for s in d['car'].values():
    for q in s: put(q,'小車位',7)
for q in d['truck']: put(q,'貨車待車位',7)
put(d['path']['副路進場'][1],'聯結車進場',150); put(d['path']['副路出場'][1],'聯結車出場',30)
doc.layers.add('道路中心線',color=2)
for _,l in d['cl']: m.add_lwpolyline([(a+O[0],e+O[1]) for a,e in l.coords],dxfattribs={'layer':'道路中心線'})
doc.saveas('己案第三稿.dxf'); print('dxf錯誤',len(doc.audit().errors))
