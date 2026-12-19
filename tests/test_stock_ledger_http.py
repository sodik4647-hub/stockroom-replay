"""Actual Stockroom Replay CLI and HTTP acceptance with disposable synthetic stock."""

import json
from pathlib import Path
import subprocess
import sys
import unittest

from stock_qa_support import ManagedStock, ROOT, StockCase

SKU="DEMO-A"
SECOND="DEMO-B"
D1="2030-12-29"
D2="2030-12-31"
D3="2031-01-01"
D4="2031-01-02"
D5="2031-01-05"
NAME="Фиктивный товар А"


def product(case,sku=SKU,name=NAME,threshold=2):
    return case.apply("PUT","/api/products",{"sku":sku,"name":name,"reorderAt":threshold})


def motion(case,kind,quantity,date,reference,*,sku=SKU,note="",revision=None,status=200):
    return case.apply("POST","/api/movements",{
        "sku":sku,"date":date,"kind":kind,"quantity":quantity,"reference":reference,"note":note
    },revision=revision,status=status)


def snapshot(case,date=None,**changes):
    values=dict(changes)
    if date is not None:
        values["date"]=date
    return case.apply("POST","/api/snapshot",values)["snapshot"]


def read_stock(snapshot,sku=SKU):
    return next(row for row in snapshot["rows"] if row["sku"]==sku)


def cli(cwd,*args):
    return subprocess.run([sys.executable,"-B",str(ROOT/"server.py"),*map(str,args)],
        cwd=cwd,capture_output=True,encoding="utf-8",timeout=10)


class StockLedgerAcceptance(StockCase):
    def test_initial_read_is_empty_without_writing_a_workspace_and_static_assets_stay_local(self):
        state=self.state()
        self.assertEqual(state["schema"],1)
        self.assertEqual(state["revision"],0)
        self.assertEqual(state["products"],[])
        self.assertEqual(state["movements"],[])
        self.assertEqual(state["snapshot"]["rows"],[])
        self.assertIsNone(self.app.checkpoint())
        http,headers,html=self.app.request("GET","/")
        self.assertEqual(http,200)
        self.assertIn("no-store",headers["cache-control"])
        self.assertIn("connect-src 'self'",headers["content-security-policy"])
        self.assertNotRegex(html,rb'(?:href|src)=["\']https?://')
        self.assertIsNone(self.app.checkpoint())

    def test_readonly_cross_year_as_of_reports_receipt_sale_return_and_signed_correction(self):
        product(self); product(self,SECOND,"Фиктивный товар Б",0)
        receipt=motion(self,"receipt",5,D2,"R-001")
        motion(self,"sale",3,D3,"S-001")
        motion(self,"customer_return",2,D4,"RETURN-01",note="Учебный возврат покупателя")
        motion(self,"correction",-2,D5,"C-001",note="Коррекция после учебного пересчёта")
        before=self.state(); raw=self.app.checkpoint()
        self.assertEqual(len(before["movements"]),4)
        checks=((D1,0,True,2),(D2,5,False,0),(D3,2,False,0),(D4,4,False,0),(D5,2,False,0))
        for day,on_hand,reorder,advice in checks:
            with self.subTest(day=day):
                view=snapshot(self,day)
                self.assertEqual(view["date"],day)
                row=read_stock(view)
                self.assertEqual((row["onHand"],row["reorder"],row["advisoryQuantity"]),(on_hand,reorder,advice))
                unstocked=read_stock(view,SECOND)
                self.assertEqual((unstocked["onHand"],unstocked["reorder"],unstocked["advisoryQuantity"]),(0,False,0))
        self.assertEqual(read_stock(before["snapshot"])["onHand"],2)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.app.checkpoint(),raw)
        self.assertEqual(receipt["movements"][0],before["movements"][0])

    def test_backdate_prefix_stock_and_same_day_append_order_never_go_negative(self):
        product(self)
        motion(self,"receipt",5,D2,"DELIVERY")
        motion(self,"sale",4,D3,"OUT-NEXT-DAY")
        first=self.state(); marker=self.app.checkpoint()
        motion(self,"sale",1,D1,"BEFORE-DELIVERY",status=409)
        motion(self,"sale",2,D2,"PREFIX-OVERDRAW",status=409)
        self.assertEqual(self.state(),first)
        self.assertEqual(self.app.checkpoint(),marker)
        motion(self,"sale",1,D2,"AFTER-DELIVERY")
        motion(self,"receipt",1,D1,"PREVIOUS-DAY")
        self.assertEqual([read_stock(snapshot(self,day))["onHand"] for day in (D1,D2,D3)],[1,5,1])
        after=self.state(); preserved=self.app.checkpoint()
        self.assertEqual((read_stock(after["snapshot"])["reorder"],read_stock(after["snapshot"])["advisoryQuantity"]),(True,1))
        self.app.stop(); self.app.start()
        self.assertEqual(self.state(),after)
        self.assertEqual(self.app.checkpoint(),preserved)

    def test_reference_exact_retry_is_noop_conflicting_same_sku_reference_and_stale_fail(self):
        product(self); product(self,SECOND,"Приёмка второго товара",0)
        empty=self.state()
        motion(self,"receipt",5,D2,"REF-1",note="Коробка тестового товара")
        saved=self.state(); raw=self.app.checkpoint()
        motion(self,"receipt",5,D2,"REF-1",note="Коробка тестового товара")
        motion(self,"receipt",6,D2,"ref-1",note="Иной объём",status=409)
        motion(self,"receipt",2,D2,"Другой ключ",revision=empty["revision"],status=409)
        self.assertEqual(self.state(),saved)
        self.assertEqual(self.app.checkpoint(),raw)
        motion(self,"receipt",2,D2,"REF-1",sku=SECOND)
        after=self.state()
        self.assertEqual([read_stock(after["snapshot"],sku)["onHand"] for sku in (SKU,SECOND)],[5,2])
        self.assertEqual(len(after["movements"]),2)

    def test_invalid_integer_dates_and_correction_reason_never_modify_movements(self):
        product(self)
        motion(self,"receipt",3,D2,"FIRST")
        original=self.state(); raw=self.app.checkpoint()
        for kind,qty,day,note in (
            ("sale",-1,D3,""),("receipt",0,D3,""),("receipt",1.25,D3,""),
            ("receipt",True,D3,""),("sale",1,"2031-02-29",""),
            ("correction",0,D3,"Демонстрационная проверка"),("correction",-1,D3,""),
        ):
            with self.subTest(kind=kind,qty=qty,day=day,note=note):
                motion(self,kind,qty,day,"BAD-INPUT",note=note,status=400)
        motion(self,"correction",-4,D3,"TOO-MUCH",note="Учебное списание",status=409)
        self.assertEqual(self.state(),original)
        self.assertEqual(self.app.checkpoint(),raw)

    def test_backup_exact_roundtrip_independent_copy_refuses_corrupt_or_overwrite(self):
        product(self); motion(self,"receipt",4,D2,"IN"); motion(self,"sale",2,D4,"OUT")
        before=self.state(); raw=self.app.checkpoint()
        status,headers,body=self.app.request("GET","/api/backup")
        self.assertEqual(status,200)
        self.assertIn("application/json",headers["content-type"])
        self.assertIn("attachment",headers["content-disposition"])
        payload=json.loads(body)
        self.assertEqual(payload,{k:before[k] for k in ("schema","revision","products","movements")})
        source=self.scratch/"Копия склада.json"; source.write_bytes(body)
        old=self.scratch/"Отдельный склад.json"
        inspected=cli(self.scratch,"inspect-backup",source)
        self.assertEqual(inspected.returncode,0,(inspected.stdout,inspected.stderr))
        self.assertEqual(json.loads(inspected.stdout)["revision"],before["revision"])
        restored=cli(self.scratch,"restore-backup",source,"--db",old)
        self.assertEqual(restored.returncode,0,(restored.stdout,restored.stderr))
        self.assertEqual(old.read_bytes(),body)
        self.assertNotEqual(cli(self.scratch,"restore-backup",source,"--db",old).returncode,0)
        self.assertEqual(old.read_bytes(),body)
        check=ManagedStock(self.scratch,old.name)
        self.addCleanup(check.stop); check.start()
        self.assertEqual(check.json_call("GET","/api/state"),(200,before))
        bad=self.scratch/"Некорректный склад.json"
        payload["movements"][-1]["quantity"]=99; bad.write_text(json.dumps(payload),encoding="utf-8")
        refused=self.scratch/"Не должно появиться.json"; bad_bytes=bad.read_bytes()
        denied=cli(self.scratch,"restore-backup",bad,"--db",refused)
        self.assertNotEqual(denied.returncode,0,(denied.stdout,denied.stderr))
        self.assertNotIn("Traceback",denied.stderr)
        self.assertFalse(refused.exists())
        self.assertEqual(bad.read_bytes(),bad_bytes)
        self.assertEqual(source.read_bytes(),body)
        self.assertEqual(self.app.checkpoint(),raw)

if __name__=="__main__":
    unittest.main()
