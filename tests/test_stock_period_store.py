"""Private UTC-free period boundaries, CSV parity and revision guards."""
import csv
import io
import unittest

from stock_qa_support import StockCase


FIELDS=("opening","received","sold","returned","correctionIn","correctionOut","closing","movementCount")
SCOPE={"fromDate":"2026-12-31","toDate":"2027-01-04"}


class PeriodStoreAcceptance(StockCase):
    def workshop(self):
        for sku,name in [("WRAP-B","Вымышленная упаковка"),("NOTE-A","Альбом"),("EMPTY","Сводка пустой полки")]:
            self.apply("PUT","/api/products",{"sku":sku,"name":name,"reorderAt":4})
        entries=[
            ("NOTE-A","2026-12-30","receipt",12),
            ("WRAP-B","2026-12-30","receipt",5),
            ("NOTE-A","2026-12-31","sale",5),
            ("NOTE-A","2027-01-02","customer_return",2),
            ("NOTE-A","2027-01-04","correction",-3),
            ("NOTE-A","2027-01-04","correction",1),
            ("WRAP-B","2027-01-04","sale",1),
            ("WRAP-B","2027-01-04","customer_return",1),
            ("NOTE-A","2027-01-05","receipt",25),
            ("NOTE-A","2026-12-29","receipt",1),
        ]
        for number,(sku,date,kind,quantity) in enumerate(entries):
            self.apply("POST","/api/movements",{"sku":sku,"date":date,"kind":kind,"quantity":quantity,
                                               "reference":f"Только локальный источник {number}",
                                               "note":"Только внутренняя причина движения"})
        return self.state()

    def test_inclusive_cross_year_magnitudes_balance_and_entire_csv(self):
        state=self.workshop()
        raw=self.app.checkpoint()
        reply=self.apply("POST","/api/period",SCOPE)
        report=reply["period"]
        self.assertEqual((reply["revision"],report["fromDate"],report["toDate"],report["sku"]),
                         (state["revision"],SCOPE["fromDate"],SCOPE["toDate"],None))
        self.assertEqual([x["sku"] for x in report["rows"]],["EMPTY","NOTE-A","WRAP-B"])
        self.assertEqual([tuple(row[key] for key in FIELDS) for row in report["rows"]],
                         [(0,0,0,0,0,0,0,0),(13,0,5,2,1,3,8,4),(5,0,1,1,0,0,5,2)])
        self.assertEqual(tuple(report["totals"][key] for key in FIELDS),(18,0,6,3,1,3,13,6))
        for row in [*report["rows"],report["totals"]]:
            self.assertEqual(row["opening"]+row["received"]-row["sold"]+row["returned"]
                             +row["correctionIn"]-row["correctionOut"],row["closing"])
        check=self.apply("POST","/api/snapshot",{"date":SCOPE["toDate"]})
        self.assertEqual([x["onHand"] for x in check["snapshot"]["rows"]],[x["closing"] for x in report["rows"]])
        self.assertNotIn("Только локальный источник",str(report))
        self.assertNotIn("Только внутренняя причина",str(report))
        self.assertNotIn(state["movements"][0]["id"],str(report))
        status,headers,payload=self.app.request("POST","/api/period",{"revision":state["revision"],**SCOPE,"format":"csv"})
        self.assertEqual(status,200)
        self.assertEqual(headers["content-disposition"],'attachment; filename="stockroom-period.csv"')
        self.assertTrue(payload.startswith(b"\xef\xbb\xbf"))
        reader=csv.DictReader(io.StringIO(payload.decode("utf-8-sig"),newline=""))
        self.assertEqual(tuple(reader.fieldnames),("fromDate","toDate","sku","name",*FIELDS))
        reported=list(reader)
        self.assertEqual(len(reported),3)
        for actual,expected in zip(reported,report["rows"]):
            self.assertEqual(actual,{**SCOPE,**{key:str(value) for key,value in expected.items()}})
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),raw)

    def test_one_day_one_sku_span_edges_and_stale_csv_never_write(self):
        state=self.workshop()
        raw=self.app.checkpoint()
        single=self.apply("POST","/api/period",{"fromDate":"2027-01-04","toDate":"2027-01-04","sku":"note-a"})["period"]
        self.assertEqual(single["sku"],"NOTE-A")
        self.assertEqual(tuple(single["rows"][0][key] for key in FIELDS),(10,0,0,0,1,3,8,2))
        full=self.apply("POST","/api/period",{"fromDate":"0001-01-01","toDate":"9999-12-31","sku":None})["period"]
        self.assertEqual([row["opening"] for row in full["rows"]],[0,0,0])
        self.assertEqual([row["closing"] for row in full["rows"]],[0,33,5])
        self.assertEqual(full["totals"]["movementCount"],10)
        for extra in ({"sku":""},{"sku":"UNKNOWN"},{"fromDate":"2027-01-05"},{"toDate":"2027-02-29"},
                      {"toDate":None},{"format":None},{"format":"xml"}):
            with self.subTest(extra=extra):
                response=self.apply("POST","/api/period",{**SCOPE,**extra},status=400)
                self.assertEqual(response["error"],"invalid")
        status,headers,payload=self.app.request("POST","/api/period",
            {"revision":state["revision"]-1,**SCOPE,"format":"csv"})
        self.assertEqual(status,409)
        self.assertNotIn("content-disposition",headers)
        self.assertIn(b'"error":"stale"',payload)
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),raw)

    def test_empty_new_workspace_reports_empty_without_creating_data(self):
        self.assertIsNone(self.app.checkpoint())
        report=self.apply("POST","/api/period",SCOPE)["period"]
        self.assertEqual(report["rows"],[])
        self.assertEqual(report["totals"],dict.fromkeys(FIELDS,0))
        self.assertIsNone(self.app.checkpoint())


if __name__=="__main__":
    unittest.main()
