"""Private trace transport/read-only end-to-end checks against the local ledger."""
import unittest

from stock_qa_support import StockCase


class StockChronologicalExplanation(StockCase):
    def sample(self):
        self.apply("PUT","/api/products",{"sku":"NOTE-A","name":"Блокнот","reorderAt":8})
        self.apply("PUT","/api/products",{"sku":"WRAP-B","name":"Упаковка","reorderAt":0})
        self.apply("PUT","/api/products",{"sku":"EMPTY","name":"Складская полка без записей","reorderAt":0})
        movements = [
            ("NOTE-A","2026-12-30","receipt",12,"RCPT", ""),
            ("NOTE-A","2026-12-31","sale",5,"SALE", ""),
            ("WRAP-B","2026-12-31","receipt",99,"OTHER", "Исключительно соседний артикул"),
            ("NOTE-A","2027-01-02","customer_return",2,"RET", ""),
            ("NOTE-A","2027-01-04","correction",-3,"ADJ", "Уточнение пересчёта"),
            ("NOTE-A","2026-12-29","receipt",1,"LATE", "Поздно записанный приход"),
        ]
        for sku,date,kind,quantity,reference,note in movements:
            self.apply("POST","/api/movements",{"sku":sku,"date":date,"kind":kind,"quantity":quantity,
                                               "reference":reference,"note":note})
        return self.state()

    def test_late_receipt_reorders_explanation_not_workspace_and_later_pages_keep_balance(self):
        source=self.sample()
        raw=self.app.checkpoint()
        date="2027-01-02"
        result=self.apply("POST","/api/trace",{"sku":"note-a","date":date})["trace"]
        self.assertEqual({key:result[key] for key in ("sku","name","date","onHand","total","offset","limit")},
                         {"sku":"NOTE-A","name":"Блокнот","date":date,"onHand":10,"total":4,"offset":0,"limit":25})
        self.assertEqual([(row["sequence"],row["before"],row["delta"],row["after"]) for row in result["rows"]],
                         [(6,0,1,1),(1,1,12,13),(2,13,-5,8),(4,8,2,10)])
        self.assertEqual([row["id"] for row in result["rows"]],
                         [source["movements"][sequence-1]["id"] for sequence in (6,1,2,4)])
        self.assertEqual(result["rows"][0]["note"],"Поздно записанный приход")
        self.assertNotIn("Исключительно соседний артикул",str(result))
        dated=self.apply("POST","/api/snapshot",{"date":date})["snapshot"]
        self.assertEqual(next(row for row in dated["rows"] if row["sku"]=="NOTE-A")["onHand"],10)
        page=self.apply("POST","/api/trace",{"sku":"NOTE-A","date":date,"offset":2,"limit":1})["trace"]
        self.assertEqual(page["rows"],result["rows"][2:3])
        self.assertEqual((page["total"],page["onHand"]),(4,10))
        all_dates=self.apply("POST","/api/trace",{"sku":"NOTE-A","date":None})["trace"]
        self.assertEqual((all_dates["onHand"],all_dates["total"]),(7,5))
        self.assertEqual((all_dates["rows"][-1]["before"],all_dates["rows"][-1]["after"]),(10,7))
        self.assertEqual(all_dates["rows"][-1]["note"],"Уточнение пересчёта")
        old_page=self.apply("POST","/api/trace",{"sku":"NOTE-A","date":date,"offset":5000,"limit":100})["trace"]
        self.assertEqual((old_page["rows"],old_page["total"],old_page["onHand"]),([],4,10))
        self.assertEqual(self.state(),source)
        self.assertEqual(self.app.checkpoint(),raw)

    def test_empty_sku_or_cutoff_stay_empty_and_validation_never_writes(self):
        known=self.sample()
        raw=self.app.checkpoint()
        empty=self.apply("POST","/api/trace",{"sku":"EMPTY"})["trace"]
        old=self.apply("POST","/api/trace",{"sku":"NOTE-A","date":"2026-12-28"})["trace"]
        for selection in (empty,old):
            self.assertEqual((selection["rows"],selection["total"],selection["onHand"]),([],0,0))
        for arguments in ({"sku":"missing"},{"sku":"NOTE-A","offset":5001},{"sku":"NOTE-A","offset":-1},
                          {"sku":"NOTE-A","limit":True},{"sku":"NOTE-A","limit":101},
                          {"sku":"NOTE-A","date":"2027-02-29"},{"sku":"NOTE-A","width":25}):
            with self.subTest(arguments=arguments):
                fault=self.apply("POST","/api/trace",arguments,status=400)
                self.assertEqual(fault["error"],"invalid")
        stale=self.apply("POST","/api/trace",{"sku":"NOTE-A"},revision=known["revision"]-1,status=409)
        self.assertEqual(stale["error"],"stale")
        self.assertEqual(self.state(),known)
        self.assertEqual(self.app.checkpoint(),raw)


if __name__=="__main__":
    unittest.main()
