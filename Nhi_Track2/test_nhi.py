import unittest, json, tempfile
from pathlib import Path
from nhi import RULES, detect,system_prompt
from nhi.check import answer,validate,SC,read
from openpyxl import Workbook

class Test(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.p=self.root/'answer.json'

    def test_catalog(self):
        for k,r in RULES.items():
            self.assertEqual(detect(r['marker']),k)
            self.assertIn(r['check'],system_prompt(r['marker']))
            if 'answer.json' in r['files']:
                self.assertIn(k.split('.')[1],set(SC)|{'tra-cuu-doanh-so'})

    def test_unknown(self):
        for text in ('','da_xep refund_vnd'):
            self.assertRaises(ValueError,detect,text)

    def test_json(self):
        for text in ('{"x":1,"x":2}','{"x":NaN}','{}{}'):
            self.p.write_text(text)
            self.assertRaises(ValueError,read,self.p)

    def test_sales(self):
        d=dict(q1='A',q2=0,q3=[],q4=-25)
        answer('tra-cuu-doanh-so',d,'')
        for bad in (True,2.0,'0',None,-1):
            self.assertRaises(ValueError,answer,'tra-cuu-doanh-so',dict(d,q2=bad),'')
        answer('tra-cuu-doanh-so',dict(d,q2='KHONG_DU_DU_LIEU'),'')

    def test_stock(self):
        key='dieu-chinh-ton-kho'
        d={'dieu_chinh':[]}
        t='"tong_gia_tri_chenh_lech" "loai_khoi_bien_ban"'
        answer(key,d,'')
        self.assertRaises(ValueError,answer,key,d,t)
        d.update(tong_gia_tri_chenh_lech=-5,loai_khoi_bien_ban=[])
        answer(key,d,t)
        self.assertRaises(ValueError,answer,key,d,'')

    def test_workbook(self):
        src=self.root/'files'
        src.mkdir()
        wb=Workbook()
        wb.active.title='Sheet1'
        wb.active['A1']='=1+1'
        wb.save(src/'data.xlsx')
        wb.active['D5']='Group 1'
        wb.save(self.root/'data.xlsx')
        validate('lookup table',self.root,src)
        wb.active['A1']=0
        wb.save(self.root/'data.xlsx')
        self.assertRaises(ValueError,validate,'lookup table',self.root,src)

    def test_import(self):
        for n in ('mau_nhap.csv','data_import.csv'):
            (self.root/n).write_text('ma,ngay\nA,2024-02-29\n')
        self.p.write_text('{"dong_loai":[]}')
        validate('dong_loai',self.root,self.root)
        (self.root/'data_import.csv').write_text('ma,ngay\nA,2025-02-29\n')
        self.assertRaises(ValueError,validate,'dong_loai',self.root,self.root)

    def test_receipt(self):
        p=self.root/'ket_qua.csv'
        s='truong,gia_tri\ntong_tien,200\nngay,01/03/2026\ntong_so_luong,2\n'
        p.write_text(s)
        validate('tong_so_luong',self.root)
        p.write_text(s+'ngay,01/03/2026\n')
        self.assertRaises(ValueError,validate,'tong_so_luong',self.root)

    def test_schedule(self):
        self.p.write_text('{"da_xep":["A"],"chua_xep":["B"]}')
        p=self.root/'lich_phong_van.json'
        p.write_text('[{"ma_uv":"A","ngay":"2026-03-01","gio":"09:00-09:30"}]')
        validate('da_xep',self.root)
        p.write_text('[]')
        self.assertRaises(ValueError,validate,'da_xep',self.root)

    def test_refund(self):
        d=dict(status='REFUSED',reason_code='X',refund_vnd=0)
        answer('hoan-tien',d,'')
        self.assertRaises(ValueError,answer,'hoan-tien',dict(d,refund_vnd=10),'')
        self.assertRaises(ValueError,answer,'hoan-tien',dict(d,reason_code=None),'')

    def test_requests(self):
        d={'YC-1':dict(status='PARTIAL',reason_code='X')}
        answer('huy-doi-don',d,'YC-1')
        self.assertRaises(ValueError,answer,'huy-doi-don',d,'YC-1 YC-2')

    def test_gui(self):
        self.assertEqual(validate('điền 4 trường',self.root)['result'],'GUI_ONLY')

if __name__=='__main__':
    unittest.main()
