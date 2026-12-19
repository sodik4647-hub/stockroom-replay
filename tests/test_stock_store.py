"""Private atomic storage and multi-tab concurrency checks for Stockroom Replay."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from stock_data import StockError
from stock_disk import DiskError
from stock_store import Rejected, StockStore, encode_backup, validate_state


PRODUCT = {"sku":"NOTE-A","name":"Альбом для учебного примера","reorderAt":5}
HEADER = "sku,date,kind,quantity,reference,note\n"
CSV = HEADER + "NOTE-A,2026-12-30,receipt,12,RCPT-001,Учебная поставка\nNOTE-A,2027-01-02,sale,8,SALE-001,\n"


class StockStoreAcceptance(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="stockroom-store-")
        self.addCleanup(directory.cleanup)
        self.path=Path(directory.name)/"Склад мастерской — учебный.json"

    def checkpoint(self):
        return self.path.read_bytes(), self.path.stat().st_mtime_ns

    def test_import_disk_failure_preserves_accepted_plan_and_old_snapshot(self):
        with StockStore(self.path) as store:
            baseline=store.put_product(0,**PRODUCT)
            raw=self.checkpoint()
            first=store.preview_import(1,CSV)
            self.assertEqual((first["preview"]["added"],first["preview"]["duplicates"]),(2,0))
            with patch("stock_disk.os.replace",side_effect=OSError("test I/O failure")):
                with self.assertRaises(DiskError):
                    store.commit_import(1,CSV,first["confirmation"])
            self.assertEqual(store.get(),baseline)
            self.assertEqual(self.checkpoint(),raw)
            committed=store.commit_import(1,CSV,first["confirmation"])
            self.assertEqual((committed["revision"],committed["snapshot"]["rows"][0]["onHand"]),(2,4))
            self.assertEqual([item["sequence"] for item in committed["movements"]],[1,2])
            self.assertEqual(committed["report"],{"total":2,"added":2,"duplicates":0})
            duplicate=store.preview_import(2,CSV)
            raw=self.checkpoint()
            self.assertEqual(duplicate["preview"]["duplicates"],2)
            result=store.commit_import(2,CSV,duplicate["confirmation"])
            self.assertEqual((result["revision"],result["report"]["duplicates"]),(2,2))
            self.assertEqual(self.checkpoint(),raw)
        with StockStore(self.path) as reopened:
            self.assertEqual(reopened.get(),{k:v for k,v in committed.items() if k!="report"})
            with self.assertRaises(Rejected) as refused:
                reopened.commit_import(2,CSV,duplicate["confirmation"])
            self.assertEqual(refused.exception.code,"preview-required")
            self.assertEqual(self.checkpoint(),raw)

    def test_competing_same_day_sales_reject_stale_then_actual_overdraw(self):
        with StockStore(self.path) as store:
            store.put_product(0,**PRODUCT)
            def movement(ref,kind,quantity):
                return {"sku":"NOTE-A","date":"2026-12-30","kind":kind,"quantity":quantity,"reference":ref,"note":""}
            store.movement(1,**movement("Receipt", "receipt", 9))
            start=Barrier(2,timeout=5)
            requests=[movement("Sale-A", "sale", 6),movement("Sale-B", "sale", 6)]
            def sell(payload):
                start.wait()
                try:
                    store.movement(2,**payload)
                except Rejected as exc:
                    self.assertEqual(exc.code,"stale")
                    return payload
                return None
            with ThreadPoolExecutor(max_workers=2) as pool:
                refused=[row for row in pool.map(sell,requests) if row is not None]
            self.assertEqual(len(refused),1)
            saved=store.get()
            self.assertEqual((saved["revision"],saved["snapshot"]["rows"][0]["onHand"]),(3,3))
            self.assertEqual(saved["snapshot"]["rows"][0]["advisoryQuantity"],2)
            raw=self.checkpoint()
            with self.assertRaises(StockError) as failure:
                store.movement(3,**refused[0])
            self.assertEqual(failure.exception.code,"overdraw")
            self.assertEqual(store.get(),saved)
            self.assertEqual(self.checkpoint(),raw)

    def test_bad_historical_prefix_in_backup_is_refused_and_file_preserved(self):
        with StockStore(self.path) as store:
            store.put_product(0,**PRODUCT)
            plan=store.preview_import(1,CSV)
            store.commit_import(1,CSV,plan["confirmation"])
            valid=self.path.read_bytes()
        damaged=json.loads(valid)
        # Operator copied a number from the wrong shelf before importing this copy.
        damaged["movements"][0]["quantity"]=7
        corrupt=encode_backup(damaged)
        self.path.write_bytes(corrupt)
        before=self.checkpoint()
        with self.assertRaises(StockError) as error:
            validate_state(damaged)
        self.assertEqual(error.exception.code,"overdraw")
        with self.assertRaises(DiskError):
            StockStore(self.path)
        self.assertEqual(self.checkpoint(),before)
        self.path.write_bytes(valid)
        with StockStore(self.path) as safe:
            self.assertEqual(safe.get()["snapshot"]["rows"][0]["onHand"],4)

    def test_product_metadata_noop_and_historical_projection_do_not_mutate_log(self):
        with StockStore(self.path) as store:
            baseline=store.put_product(0,**PRODUCT)
            raw=self.checkpoint()
            canonical={**PRODUCT,"sku":"note-a"}
            self.assertEqual(store.put_product(1,**canonical),baseline)
            self.assertEqual(self.checkpoint(),raw)
            staged=store.preview_import(1,CSV)
            accepted=store.commit_import(1,CSV,staged["confirmation"])
            p=store.put_product(2,**(PRODUCT | {"reorderAt":12}))
            self.assertEqual(p["movements"],accepted["movements"])
            raw=self.checkpoint()
            last_year=store.snapshot(3,"2026-12-31")["snapshot"]["rows"][0]
            self.assertEqual((last_year["onHand"],last_year["reorder"],last_year["advisoryQuantity"]),(12,False,0))
            now=store.snapshot(3)["snapshot"]["rows"][0]
            self.assertEqual((now["onHand"],now["reorder"],now["advisoryQuantity"]),(4,True,8))
            self.assertEqual(self.checkpoint(),raw)


if __name__=="__main__":
    unittest.main()
