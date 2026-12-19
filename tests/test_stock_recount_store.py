"""Store-side recount CAS, transaction recovery and unchanged history."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from stock_data import StockError
from stock_disk import DiskError
from stock_store import Rejected, StockStore


class RecountStoreAcceptance(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory(prefix="stockroom-recount-store-")
        self.addCleanup(directory.cleanup)
        self.file=Path(directory.name)/"Учебная опись мастерской.json"

    def checkpoint(self):
        return self.file.read_bytes(),self.file.stat().st_mtime_ns

    def sample(self,store):
        store.put_product(0,sku="NOTE-A",name="Учебный альбом",reorderAt=7)
        store.put_product(1,sku="WRAP-B",name="Учебная бумага",reorderAt=0)
        for rev,(sku,day,kind,count,ref,note) in enumerate([
            ("NOTE-A","2026-12-30","receipt",12,"RCPT",""),
            ("NOTE-A","2026-12-31","sale",5,"SAFE-SALE",""),
            ("NOTE-A","2027-01-02","customer_return",2,"RETURNED",""),
            ("NOTE-A","2027-01-04","correction",-3,"CORRECTED","Уточнение физического наличия."),
            ("WRAP-B","2026-12-29","receipt",5,"USED-WRAP",""),
        ],2):
            store.movement(rev,sku=sku,date=day,kind=kind,quantity=count,reference=ref,note=note)
        return store.get()

    def payload(self,date="2027-01-04", *, note_qty=5, wrap=5, ref="COUNT-FINAL"):
        return {"date":date,"reference":ref,"note":"Физически пересчитано в учебной мастерской.",
                "items":[{"sku":"NOTE-A","counted":note_qty},{"sku":"WRAP-B","counted":wrap}]}

    def test_preview_then_commit_appends_only_changed_row_old_count_unchanged(self):
        with StockStore(self.file) as store:
            before=self.sample(store)
            base=self.checkpoint()
            args=self.payload()
            draft=store.preview_count(7,**args)
            plan=draft["preview"]
            self.assertEqual((plan["total"],plan["adjusted"],plan["unchanged"]),(2,1,1))
            self.assertEqual([(x["expected"],x["counted"],x["delta"],x["currentBefore"],x["currentAfter"])
                              for x in plan["rows"]],[(6,5,-1,6,5),(5,5,0,5,5)])
            self.assertEqual(self.checkpoint(),base)
            self.assertEqual(store.get(),before)
            saved=store.commit_count(7,draft["confirmation"],**args)
            self.assertEqual((saved["schema"],saved["revision"],len(saved["movements"])),(1,8,6))
            self.assertEqual(saved["report"],{"total":2,"adjusted":1,"unchanged":1})
            self.assertEqual(saved["movements"][:-1],before["movements"])
            change=saved["movements"][-1]
            self.assertEqual((change["kind"],change["quantity"],change["reference"],change["note"],change["sequence"]),
                             ("correction",-1,args["reference"],args["note"],6))
            log=store.inventory_trace(8,"NOTE-A","2027-01-04")["trace"]
            self.assertEqual((log["rows"][-1]["id"],log["rows"][-1]["before"],log["rows"][-1]["after"]),(change["id"],6,5))
            raw=self.checkpoint()
            with self.assertRaises(Rejected) as previous:
                store.commit_count(7,draft["confirmation"],**args)
            self.assertEqual(previous.exception.code,"stale")
            same=store.preview_count(8,**args)
            self.assertEqual(same["preview"]["adjusted"],0)
            self.assertEqual(store.commit_count(8,same["confirmation"],**args)["revision"],8)
            self.assertEqual(self.checkpoint(),raw)
        with StockStore(self.file) as reopened:
            self.assertEqual(reopened.get(),{k:v for k,v in saved.items() if k!="report"})
            self.assertEqual(self.checkpoint(),raw)

    def test_dated_negative_future_conflict_blocks_otherwise_valid_part_of_batch(self):
        with StockStore(self.file) as store:
            old=self.sample(store)
            raw=self.checkpoint()
            args=self.payload("2026-12-30",note_qty=3,wrap=7)
            args["items"].reverse()
            with self.assertRaises(StockError) as refused:
                store.preview_count(7,**args)
            self.assertEqual(refused.exception.code,"overdraw")
            self.assertIn("2026-12-31",str(refused.exception))
            self.assertEqual(store.get(),old)
            self.assertEqual(self.checkpoint(),raw)
            for invalid in (self.payload(ref="corrected"),self.payload(note_qty=100007)):
                with self.subTest(input=invalid),self.assertRaises(StockError):
                    store.preview_count(7,**invalid)
                self.assertEqual(store.get(),old)
                self.assertEqual(self.checkpoint(),raw)

    def test_domain_preview_order_and_io_failure_do_not_admit_partial_recount(self):
        with StockStore(self.file) as store:
            old=self.sample(store)
            initial=self.checkpoint()
            params=self.payload(note_qty=8,wrap=6)
            plan=store.preview_count(7,**params)
            prefix="sku,date,kind,quantity,reference,note\n"
            csv_plan=store.preview_import(7,prefix+"NOTE-A,2027-01-04,receipt,1,OFFLINE,\n")
            for token,args in ((csv_plan["confirmation"],params),
                               (plan["confirmation"],{**params,"items":list(reversed(params["items"]))})):
                with self.assertRaises(Rejected) as refused:
                    store.commit_count(7,token,**args)
                self.assertEqual(refused.exception.code,"preview-required")
            with patch("stock_disk.os.replace",side_effect=OSError("injected synth IO error")):
                with self.assertRaises(DiskError):
                    store.commit_count(7,plan["confirmation"],**params)
            self.assertEqual(store.get(),old)
            self.assertEqual(self.checkpoint(),initial)
            done=store.commit_count(7,plan["confirmation"],**params)
            self.assertEqual(done["revision"],8)
            self.assertEqual([x["quantity"] for x in done["movements"][-2:]],[2,1])
            self.assertEqual([x["onHand"] for x in done["snapshot"]["rows"]],[8,6])


if __name__=="__main__":
    unittest.main()
