"""CSV all-or-none import and dated snapshot transport on an actual local ledger."""

import csv
import io
import unittest

from stock_qa_support import StockCase
from test_stock_ledger_http import SKU,SECOND,D1,D2,D3,D4,NAME,product,motion,read_stock,snapshot

PREVIEW="/api/import/preview"
COMMIT="/api/import"
FIELDS=("sku","date","kind","quantity","reference","note")


def row(kind,qty,day,ref,note="",sku=SKU):
    return {"sku":sku,"date":day,"kind":kind,"quantity":qty,"reference":ref,"note":note}


def data(rows,columns=FIELDS,bom=False):
    output=io.StringIO(newline="")
    writer=csv.DictWriter(output,fieldnames=columns,extrasaction="ignore")
    writer.writeheader(); writer.writerows(rows)
    return ("\ufeff" if bom else "")+output.getvalue()


class StockImportAcceptance(StockCase):
    def preview(self,csv_text,*,revision=None,status=200):
        return self.apply("POST",PREVIEW,{"csv":csv_text},revision=revision,status=status)

    def commit(self,csv_text,confirmation,*,revision=None,status=200):
        return self.apply("POST",COMMIT,{"csv":csv_text,"confirmation":confirmation},revision=revision,status=status)

    def test_preview_and_confirm_canonical_reordered_bom_batch_skips_exact_repeat(self):
        product(self)
        motion(self,"receipt",5,D2,"CUSTOMER-REF",note="Учебная коробка")
        before=self.state(); raw=self.app.checkpoint()
        rows=[
            row("receipt",5,D2,"customer-ref","Учебная коробка"),
            row("sale",2,D3,"OUT-1","Выдано, учебный пример"),
            row("customer_return",1,D4,"RETURN-1","Вернули, целая упаковка"),
        ]
        reordered=("date","reference","kind","note","quantity","sku")
        batch=data(rows,reordered,bom=True)
        preview=self.preview(batch)
        reported=preview["preview"]
        self.assertIsInstance(preview["confirmation"],str)
        self.assertEqual((reported["total"],reported["added"],reported["duplicates"]),(3,2,1))
        self.assertEqual([x["status"] for x in reported["rows"]],["duplicate","added","added"])
        self.assertFalse(any("id" in x or "sequence" in x for x in reported["rows"]))
        self.assertEqual(self.state(),before)
        self.assertEqual(self.app.checkpoint(),raw)
        post=self.commit(data(rows),preview["confirmation"])
        self.assertEqual(post["report"],{"total":3,"added":2,"duplicates":1})
        self.assertEqual(post["revision"],before["revision"]+1)
        self.assertEqual([r["reference"] for r in post["movements"]],["CUSTOMER-REF","OUT-1","RETURN-1"])
        self.assertEqual([r["sequence"] for r in post["movements"]],[1,2,3])
        self.assertEqual(read_stock(snapshot(self,D4))["onHand"],4)
        settled=self.state(); recorded=self.app.checkpoint()
        replay=self.preview(batch)
        self.assertEqual((replay["preview"]["added"],replay["preview"]["duplicates"]),(0,3))
        again=self.commit(batch,replay["confirmation"])
        self.assertEqual(again["report"],{"total":3,"added":0,"duplicates":3})
        self.assertEqual(self.state(),settled)
        self.assertEqual(self.app.checkpoint(),recorded)

    def test_atomic_conflicting_duplicate_invalid_sku_and_negative_prefix_leave_no_valid_prefix(self):
        product(self)
        motion(self,"receipt",5,D2,"NEW-STOCK")
        before=self.state(); raw=self.app.checkpoint()
        valid=row("receipt",2,D4,"VALID-LATE")
        batches=[
            (data([valid,row("receipt",3,D3,"VALID-LATE")]),409,"duplicate-conflict"),
            (data([valid,row("sale",1,D1,"PAST-SALE")]),409,"overdraw"),
            (data([valid,row("receipt",2,D3,"OTHER",sku="UNREGISTERED")]),400,"invalid"),
            (data([valid,row("receipt","1.0",D3,"FRACTIONAL")]),400,"invalid"),
        ]
        for body,status,reason in batches:
            with self.subTest(reason=reason):
                self.assertEqual(self.preview(body,status=status)["error"],reason)
                self.assertEqual(self.state(),before)
                self.assertEqual(self.app.checkpoint(),raw)

    def test_tokens_are_bound_to_normalized_row_order_revision_and_running_instance(self):
        product(self); product(self,SECOND,"Второй пример",2)
        original=self.state()
        original_rows=[row("receipt",2,D2,"ONE"),row("receipt",1,D2,"TWO")]
        try_me=data(original_rows)
        old=self.preview(try_me)["confirmation"]
        raw=self.app.checkpoint()
        self.assertEqual(self.commit(data(list(reversed(original_rows))),old,status=409)["error"],"preview-required")
        self.assertEqual(self.app.checkpoint(),raw)
        product(self,SECOND,"Переименованный второй пример",3)
        latest=self.state(); marker=self.app.checkpoint()
        self.assertEqual(self.commit(try_me,old,revision=original["revision"],status=409)["error"],"stale")
        valid=self.preview(try_me)["confirmation"]
        self.app.stop(); self.app.start()
        self.assertEqual(self.commit(try_me,valid,status=409)["error"],"preview-required")
        self.assertEqual(self.state(),latest)
        self.assertEqual(self.app.checkpoint(),marker)
        good=self.preview(try_me)["confirmation"]
        committed=self.commit(try_me,good)
        self.assertEqual(committed["report"]["added"],2)
        self.assertEqual(read_stock(snapshot(self,D2))["onHand"],3)

    def test_dated_csv_attachment_contains_authoritative_as_of_stock_and_never_mutates(self):
        product(self)
        motion(self,"receipt",5,D2,"DELIVERY")
        motion(self,"sale",4,D3,"DELIVERED")
        before=self.state(); raw=self.app.checkpoint()
        status,headers,body=self.app.request("POST","/api/snapshot",{"revision":before["revision"],"date":D2,"format":"csv"})
        self.assertEqual(status,200)
        self.assertIn("text/csv",headers["content-type"])
        self.assertIn("stockroom-snapshot.csv",headers["content-disposition"])
        table=list(csv.reader(io.StringIO(body.decode("utf-8-sig"),newline="")))
        self.assertEqual(len(table),2)
        self.assertIn(SKU,table[1]); self.assertIn(NAME,table[1]); self.assertIn("5",table[1])
        self.assertEqual(self.state(),before)
        self.assertEqual(self.app.checkpoint(),raw)


if __name__=="__main__":
    unittest.main()
