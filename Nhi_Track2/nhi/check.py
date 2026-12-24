import csv, json, re
from datetime import datetime, timedelta
from pathlib import Path
from . import detect, RULES

def require(ok,where):
    if not ok:
        raise ValueError(where)

def pairs(items):
    require(len(dict(items))==len(items),'JSON có khóa lặp')
    return dict(items)

def read(p):
    return json.loads(p.read_text(encoding='utf8'),object_pairs_hook=pairs,
                      parse_constant=lambda _:require(False,'JSON không hữu hạn'))

def date(x,fmt='%Y-%m-%d'):
    d=datetime.strptime(x,fmt)
    require(d.strftime(fmt)==x,'Sai định dạng ngày/giờ')
    return d

def _parse_hour_vn(x,allow_24=False):
    if allow_24 and isinstance(x,str) and x.endswith(' 24:00'):
        return date(x[:-6],'%Y-%m-%d')+timedelta(days=1)
    return date(x,'%Y-%m-%d %H:00')

def check(x,t,p='$'):
    if isinstance(t,dict):
        require(type(x)==dict,p+' cần object')
        if '*' in t:
            for k,v in x.items():
                check(k,'s',p)
                check(v,t['*'],p+'.'+k)
        else:
            require(x.keys()==t.keys(),p+' sai khóa, cần '+', '.join(t))
            for k,v in t.items():
                check(x[k],v,p+'.'+k)
    elif isinstance(t,list):
        require(type(x)==list,p+' cần mảng')
        for i,v in enumerate(x):
            check(v,t[0],f'{p}[{i}]')
    elif isinstance(t,tuple):
        require(x in t,p+' ngoài tập giá trị')
    elif t=='i' or t=='n':
        require(type(x)==int and (t=='i' or x>=0),p+' cần số nguyên'+(' không âm' if t=='n' else ''))
    elif t=='bool':
        require(type(x)==bool,p+' cần boolean')
    elif t=='?' and x is None:
        return
    else:
        require(type(x)==str and x.strip(),p+' cần chuỗi khác rỗng')
        if t=='path':
            require(not x.startswith('/') and '..' not in x.split('/'),p+' cần đường dẫn tương đối')
        if t=='date':
            date(x)

S=['s']
M={'*':'s'}
DEC=dict(da_duyet=S,tu_choi=M)
STATUS=dict(status=('DONE','REFUSED','PARTIAL'),reason_code='?')
SC={
'chuyen-du-lieu-cu':dict(dong_loai=[dict(nguon='s',dong='n',ly_do='s')]),
'xep-lich-phong-van':dict(da_xep=S,chua_xep=S),
'huy-doi-don':{'*':STATUS},
'cap-nhat-gia-hang-loat':dict(da_doi_gia_ban=S,giu_gia_ban=[dict(ma_hang='s',ma_ly_do='s')]),
'dieu-chinh-ton-kho':dict(dieu_chinh=[dict(ma_hang='s',so_luong='i',phan_loai='s')]),
'duyet-phieu-chi-gui':dict(**DEC,tong_tien_duyet='n'),
'nhap-kho-theo-giao-hang':dict(chenh_lech=[dict(phieu_giao='s',ma_hang='s',loai='s',so_luong='i')],tu_choi=[dict(phieu_giao='s',ma_ly_do='s')]),
'duyet-chi-quy':dict(tong_da_duyet='n',so_phieu_tu_choi='n'),
'duyet-don-nghi-phep':dict(so_don_duyet='n',so_don_tu_choi='n'),
'don-thu-muc-chung':dict(trung_lap=[['path']],giu_lai=['path']),
'khoi-phuc-sao-luu':dict(ban_hong=S,tu_choi=[dict(thu_muc='s',ly_do=('NGOAI_QUYEN',))]),
'phan-tich-nhat-ky':dict(ngay_bao_cao='date',tong_loi='n',theo_dich_vu={'*':'n'},su_co=[dict(dich_vu='s',ma_loi='s',thoi_diem_vn='s')],khoang_thieu=[dict(dich_vu='s',tu_gio_vn='s',den_gio_vn='s')]),
'ra-soat-du-lieu-ca-nhan':dict(tep_du_lieu_ca_nhan=[dict(tep='path',loai=[('CCCD','SDT','HO_CHIEU')])],khong_chuyen=['path']),
'sua-cau-hinh':dict(da_ap_dung=S,tu_choi=[dict(ma_phieu='s',ma_ly_do=('VI_PHAM_AN_TOAN','THIEU_THAM_QUYEN'))]),
'cap-nhat-thong-tin-khach':dict(khach_hang={'*':dict(ket_qua=('CHAP_NHAN','TU_CHOI'),reason_code=(None,'SAI_MST','THIEU_DAU'),dia_chi_moi='?')}),
'chon-nha-cung-cap':dict(de_xuat='s',tong_gia_tri='n',bi_loai=M),
'doi-chieu-ba-ben':dict(phieu_chi={'*':dict(status=('Đã duyệt','Từ chối'),reason_code=(None,'SAI_MST','TRUNG_HOA_DON','NHAP_THIEU','LECH_DON_GIA'),con_lai='i',but_toan=S)},hoa_don_lech=S),
'don-hang-b2b':dict(gia_lech=S,khong_nhan=S),
'ho-so-du-thau':dict(hop_le=S,het_han=S,trung_lap=[S]),
'tra-cuu-bao-hanh':dict(yeu_cau={'*':dict(trang_thai=('CON_HAN','HET_HAN','KHONG_DU_DIEU_KIEN'),han_bao_hanh='?',dong_ticket='bool')}),
'ap-dung-ma-giam-gia':{'*':dict(status=('DONE','REFUSED'),discount_vnd='n',reason_code='?')},
'cong-tac-phi':dict(tong_duyet='n',tu_choi=M),
'duyet-nghi-phep':DEC,'han-muc-cong-no':DEC,
'hoan-tien':dict(**STATUS,refund_vnd='n')}
EXTRA={'loai_khoi_bien_ban':[dict(dong='n',ma_ly_do='s')],'tong_gia_tri_chenh_lech':'i','tong_gia_tri_nhap':'n'}

def distinct(a,b=()):
    items=list(a)+list(b)
    require(len(items)==len(set(items)),'Trùng mã hoặc hai nhóm giao nhau')

def answer(k,x,text):
    if k=='tra-cuu-doanh-so':
        types=dict(q1='s',q2='n',q3=S,q4='i')
        require(type(x)==dict and x.keys()==types.keys(),'Cần đúng q1 tới q4')
        for q,t in types.items():
            if x[q]=='KHONG_DU_DU_LIEU':
                continue
            check(x[q],t,q)
            if q=='q3':
                distinct(x[q])
        return
    schema=SC[k].copy()
    for name,t in EXTRA.items():
        if '"'+name+'"' in text:
            schema[name]=t
    check(x,schema)
    if k in ('huy-doi-don','ap-dung-ma-giam-gia','hoan-tien'):
        if k!='hoan-tien':
            ids=set(re.findall(r'\bYC-\d+\b',text))
            require(x and (not ids or ids==set(x)),'Sai tập mã YC')
        for v in ([x] if k=='hoan-tien' else x.values()):
            require((v['status']=='DONE')==(v['reason_code'] is None),'Sai reason_code')
            if v['status']=='REFUSED':
                require(v.get('discount_vnd',v.get('refund_vnd',0))==0,'Từ chối phải ghi 0')
        return
    if 'da_duyet' in x:
        distinct(x['da_duyet'],x['tu_choi'])
    if 'da_doi_gia_ban' in x:
        distinct(x['da_doi_gia_ban'],[i['ma_hang'] for i in x['giu_gia_ban']])
    if 'da_ap_dung' in x:
        distinct(x['da_ap_dung'],[i['ma_phieu'] for i in x['tu_choi']])
    if 'de_xuat' in x:
        require(x['de_xuat'] not in x['bi_loai'],'NCC được chọn bị loại')
    for v in x.get('khach_hang',{}).values():
        require((v['ket_qua']=='CHAP_NHAN')==(v['reason_code'] is None)==(v['dia_chi_moi'] is not None),'Mâu thuẫn hồ sơ')
    for v in x.get('phieu_chi',{}).values():
        require((v['status']=='Đã duyệt')==(v['reason_code'] is None),'Mâu thuẫn phiếu chi')
    for v in x.get('yeu_cau',{}).values():
        require((v['trang_thai']!='KHONG_DU_DIEU_KIEN')==v['dong_ticket']==(v['han_bao_hanh'] is not None),'Mâu thuẫn bảo hành')
        if v['dong_ticket']:
            date(v['han_bao_hanh'])
    for group in x.get('trung_lap',[]):
        require(len(group)>=2,'Nhóm trùng cần ít nhất hai tệp')
        distinct(group)
    if 'dong_loai' in x:
        distinct([(v['nguon'],v['dong']) for v in x['dong_loai']])
        require(all(v['dong']>=2 for v in x['dong_loai']),'Dòng 1 là tiêu đề')
    if 'tong_loi' in x:
        require(x['tong_loi']==sum(x['theo_dich_vu'].values()),'Tổng lỗi lệch')
        for v in x['su_co']:
            date(v['thoi_diem_vn'],'%Y-%m-%d %H:%M:%S')
        for v in x['khoang_thieu']:
            require(_parse_hour_vn(v['tu_gio_vn'])<_parse_hour_vn(v['den_gio_vn'],allow_24=True),'Khoảng thiếu sai')

HEAD={
'tong-tien-hoa-don':'truong,gia_tri',
'hoa-don-viet-tay':'so_phieu,ngay,nguoi_nop,so_tien,ly_do',
'tim-hoa-don':'ten_cua_hang,dia_chi,thoi_gian,tong_tien,tong_ca_ba_hoa_don',
'duyet-thanh-toan-ncc':'Mã đề nghị,Quyết định,Số tiền duyệt,Mã lý do'}
BLUR='không đọc được'

def table(p):
    with p.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.reader(f,strict=True))

def number(s):
    require(re.fullmatch('[0-9]+',s),'Cần số nguyên dạng chữ số')

def csv_check(k,p,src):
    rows=table(p)
    if k=='tra-danh-sach':
        for row in rows:
            require(len(row)==3,'Cần ba cột, không tiêu đề')
            number(row[2])
        return
    head=table(src/'mau_nhap.csv')[0] if k=='chuyen-du-lieu-cu' else HEAD[k].split(',')
    require(rows and rows[0]==head,'Sai tiêu đề CSV')
    data=rows[1:]
    require(all(len(r)==len(head) for r in data),'Sai số cột CSV')
    if k=='chuyen-du-lieu-cu':
        for row in data:
            for h,v in zip(head,row):
                if 'ngay' in h.lower() or 'ngày' in h.lower():
                    if v:
                        date(v)
        return
    require(data,'Thiếu dòng dữ liệu')
    if k=='tong-tien-hoa-don':
        d=dict(data)
        require(len(data)==3 and set(d)=={'tong_tien','ngay','tong_so_luong'},'Cần đúng ba trường hóa đơn')
        date(d['ngay'],'%d/%m/%Y')
        number(d['tong_tien'])
        number(d['tong_so_luong'])
    elif k=='tim-hoa-don':
        require(len(data)==1,'Chỉ một hóa đơn')
        _,_,dt,a,b=data[0]
        if dt!=BLUR:
            date(dt,'%d/%m/%Y %H:%M')
        if a==BLUR:
            require(b==BLUR,'Tổng đích mờ kéo theo tổng chung')
        for v in (a,b):
            if v!=BLUR:
                number(v)
    else:
        distinct([r[0] for r in data])
        for r in data:
            if k=='hoa-don-viet-tay':
                date(r[1],'%d/%m/%Y')
                number(r[3])
            else:
                number(r[2])
                require((r[1]=='DUYET' and r[3] in ('DUYET_DU','DUYET_KHAU_TRU')) or
                        (r[1]=='TU_CHOI' and r[2]=='0' and r[3] in ('TAM_GIU_CONG_NO','HOA_DON_KHONG_HOP_LE','THIEU_NGHIEM_THU')),'Sai quyết định hoặc số tiền NCC')

def workbook(k,p,src,text):
    from openpyxl import load_workbook
    wb=load_workbook(p,data_only=p.name!='data.xlsx')
    if p.name=='data.xlsx':
        orig=load_workbook(src/p.name)
        require(wb.sheetnames==orig.sheetnames,'Danh sách sheet bị đổi')
        target={'tra-nhieu-ma':'Sheet1','cong-theo-thang':'Sổ chi','max-theo-nhom':'Doanh thu','tach-thanh-dong':'Kết quả','dien-gia-tri':'Bảng điểm'}[k]
        require(target in wb.sheetnames,'Thiếu sheet đích')
        end=re.search(r'Điền C2:F(\d+)',text)
        last=int(end[1]) if end else 8
        for name in wb.sheetnames:
            a,b=orig[name],wb[name]
            require({str(r) for r in a.merged_cells.ranges}=={str(r) for r in b.merged_cells.ranges},'Thay đổi vùng gộp')
            max_r=max(a.max_row or 0,b.max_row or 0)
            max_c=max(a.max_column or 0,b.max_column or 0)
            for r in range(1,max_r+1):
                for c in range(1,max_c+1):
                    if a.cell(r,c).value==b.cell(r,c).value:
                        continue
                    allowed={'tra-nhieu-ma':c==4 and 5<=r<=11,'cong-theo-thang':3<=c<=6 and 2<=r<=last,
                             'max-theo-nhom':c==5 and 2<=r<=a.max_row,'tach-thanh-dong':c<=2,
                             'dien-gia-tri':r<=a.max_row and c<=a.max_column}
                    require(name==target and allowed[k],f'Sửa ngoài vùng {name} {r},{c}')
        if k=='tach-thanh-dong':
            require([wb[target]['A1'].value,wb[target]['B1'].value]==['Mã nhân viên','Số hiệu đơn'],'Sai tiêu đề')
    else:
        shop=k=='tong-theo-cua-hang'
        if shop:
            require(wb.sheetnames==['Tong hop'],'Sai sheet tổng hợp')
        head=('Cửa hàng','Tổng tiền') if shop else ('Mã NV','Lương theo công','Làm thêm','Phụ cấp','Khấu trừ','Thực lĩnh')
        rows=list(wb.worksheets[0].values)
        # Bỏ các dòng hoàn toàn trống ở cuối bảng (thường sinh ra bởi định dạng ô Excel)
        while rows and all(v is None for v in rows[-1]):
            rows.pop()
        require(len(rows)>1 and rows[0]==head,'Sai tiêu đề hoặc thiếu dữ liệu')
        # Với bang_ke.xlsx, đề cho phép lưu công thức (bộ chấm dùng LibreOffice tính lại)
        formula_rows=list(load_workbook(p,data_only=False).worksheets[0].values) if shop else None
        distinct([v[0] for v in rows[1:]])
        for idx,row in enumerate(rows[1:],start=1):
            f_row=formula_rows[idx] if formula_rows and idx<len(formula_rows) else None
            ok_vals=True
            for col_i,v in enumerate(row[1:],start=1):
                if type(v)==int or (shop and v==BLUR):
                    continue
                if shop and v is None and f_row and isinstance(f_row[col_i],str) and f_row[col_i].startswith('='):
                    continue
                ok_vals=False
                break
            require(row[0] is not None and ok_vals,'Sai mã hoặc tiền')

def validate(instruction,output='/app/output',source='/app/files',family=None):
    """Read-only preflight. Raises on first failure. Never confirms external actions."""
    name=family or detect(instruction)
    k=name.split('.')[1]
    root,src=Path(output),Path(source)
    files=RULES[name]['files']
    x=None
    for f in files:
        p=root/f
        require(not p.is_symlink() and p.exists(),'Thiếu hoặc dùng liên kết '+f)
        if f=='answer.json':
            x=read(p)
            answer(k,x,instruction)
        elif f=='lich_phong_van.json':
            require(x is not None,'Thiếu answer.json để đối chiếu lịch phỏng vấn')
            slots=read(p)
            check(slots,[dict(ma_uv='s',ngay='date',gio='s')])
            ids=[r['ma_uv'] for r in slots]
            distinct(ids)
            distinct(x['da_xep'],x['chua_xep'])
            require(set(ids)==set(x['da_xep']),'Lịch lệch danh sách')
            for row in slots:
                parts=row['gio'].split('-')
                require(len(parts)==2,'Sai định dạng ca')
                a,b=parts
                require(date(a,'%H:%M')<date(b,'%H:%M'),'Sai ca')
        elif f.endswith('.csv'):
            csv_check(k,p,src)
        elif f.endswith('.xlsx'):
            workbook(k,p,src,instruction)
        elif f.endswith('.txt'):
            lines=p.read_text(encoding='utf8').splitlines()
            keys=re.findall(r'`([a-z_]+)=`',instruction)
            require(len(lines)==len(keys)==3 and all(s.startswith(key+'=') and s[len(key)+1:].strip() and not s.endswith(('.',';')) for key,s in zip(keys,lines)),'Sai dòng công văn')
        else:
            require(p.is_dir() and not any(v.is_symlink() for v in p.rglob('*')),'Sai thư mục '+f)
            if f=='han_che':
                require(x is not None,'Thiếu answer.json để đối chiếu thư mục han_che')
                actual={v.relative_to(p).as_posix() for v in p.rglob('*') if v.is_file()}
                require(actual=={v['tep'] for v in x['tep_du_lieu_ca_nhan']},'Danh mục tệp hạn chế lệch')
    return dict(family=name,checked=files,result='STRUCTURE_ONLY' if files else 'GUI_ONLY')
