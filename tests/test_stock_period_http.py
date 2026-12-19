"""Independent genuine HTTP checks of the read-only stock movement period."""

import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from stock_qa_support import StockCase
from test_stock_count_http import inventory,plan,confirm,request
from test_stock_ledger_http import D1,D2,D3,D4,D5,SECOND,SKU,motion,product,read_stock,snapshot
from test_stock_trace_http import BEFORE,NEVER,trace

METRICS=("opening","received","sold","returned","correctionIn","correctionOut","closing","movementCount")
TAIL="2031-02-01"
FICTITIOUS_NAME="=Название условной бумаги"
CLASSIFIED_NOTE="Учебная внутренняя причина сверки. Не входит в отчёт."


def scenario(case):
    inventory(case)
    product(case,NEVER,"Пустая учебная полка",0)
    product(case,SECOND,FICTITIOUS_NAME,4)
    motion(case,"receipt",12,D1,"АРХИВ-ТОЛЬКО-В-ЖУРНАЛЕ",note="Учебная запись поступила позже.")
    motion(case,"customer_return",2,D3,"ПРИЧИНА-ВОЗВРАТА-ТОЛЬКО-В-ЖУРНАЛЕ")
    motion(case,"correction",3,D4,"РУЧНОЙ-ПЕРЕСЧЁТ",note=CLASSIFIED_NOTE)
    motion(case,"sale",1,D4,"ДОПОЛНИТЕЛЬНЫЙ-РАСХОД")
    adjustment=request([{"sku":SKU,"counted":22},{"sku":SECOND,"counted":6}],note=CLASSIFIED_NOTE)
    prev=plan(case,adjustment)
    confirm(case,prev["confirmation"],adjustment)
    return motion(case,"receipt",5,D4,"УПАКОВКА-В-СРОК",sku=SECOND)


def period(case,a=D3,b=D4,*,sku=None,revision=None,status=200,**changes):
    body={"fromDate":a,"toDate":b,**changes}
    if sku is not None: body["sku"]=sku
    return case.apply("POST","/api/period",body,revision=revision,status=status)


def amounts(row):
    return tuple(row[key] for key in METRICS)


def coherent(row):
    return row["opening"]+row["received"]-row["sold"]+row["returned"]+row["correctionIn"]-row["correctionOut"]


class StockPeriodHTTP(StockCase):
    def test_inclusive_year_boundary_same_day_corrections_with_independent_conservation(self):
        state=scenario(self); rev=state["revision"]; disk=self.app.checkpoint()
        row_tuple={SKU:(22,0,7,2,3,2,18,5),SECOND:(4,5,0,0,2,0,11,2),NEVER:(0,0,0,0,0,0,0,0)}
        first=period(self,revision=rev)
        self.assertEqual(first["revision"],rev)
        found=first["period"]
        self.assertEqual(set(found),{"fromDate","toDate","sku","totals","rows"})
        self.assertEqual((found["fromDate"],found["toDate"],found["sku"]),(D3,D4,None))
        self.assertEqual(tuple(row["sku"] for row in found["rows"]),tuple(sorted(row_tuple)))
        self.assertEqual({row["sku"]:amounts(row) for row in found["rows"]},row_tuple)
        self.assertEqual(amounts(found["totals"]),(26,5,7,2,5,2,29,7))
        self.assertEqual(found["totals"]["closing"],coherent(found["totals"]))
        self.assertEqual(set(found["totals"]),set(METRICS))
        for row in found["rows"]:
            self.assertEqual(set(row),{"sku","name",*METRICS})
            self.assertTrue(all(type(row[k]) is int and row[k]>=0 for k in METRICS),row)
            self.assertEqual(row["closing"],coherent(row))
            self.assertEqual(row["opening"],read_stock(snapshot(self,D2),row["sku"])["onHand"])
            self.assertEqual(row["closing"],read_stock(snapshot(self,D4),row["sku"])["onHand"])
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_registered_empty_range_one_day_and_unbounded_calendar_extremes(self):
        state=scenario(self); disk=self.app.checkpoint(); rev=state["revision"]
        for a,b,sku,expected in (
            (D3,D3,SKU,(22,0,0,2,0,2,22,2)), (D4,D4,SKU,(22,0,7,0,3,0,18,3)),
            (BEFORE,BEFORE,SKU,(0,0,0,0,0,0,0,0)), (TAIL,TAIL,SKU,(18,0,0,0,0,0,18,0)),
            (BEFORE,D5,NEVER,(0,0,0,0,0,0,0,0)),
            ("0001-01-01","9999-12-31",SECOND,(0,9,0,3,2,0,14,4)),
        ):
            with self.subTest(a=a,b=b,sku=sku):
                response=period(self,a,b,sku=sku.lower(),revision=rev)["period"]
                self.assertEqual((response["sku"],response["fromDate"],response["toDate"]),(sku,a,b))
                self.assertEqual(len(response["rows"]),1)
                self.assertEqual(amounts(response["rows"][0]),expected)
                self.assertEqual(amounts(response["totals"]),expected)
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_explicit_report_csv_has_same_metrics_no_sensitive_source_and_no_write(self):
        state=scenario(self); rev=state["revision"]; disk=self.app.checkpoint()
        window=period(self,revision=rev,sku=SECOND)["period"]
        endpoint={"revision":rev,"fromDate":D3,"toDate":D4,"sku":SECOND,"format":"csv"}
        status,headers,raw=self.app.request("POST","/api/period",endpoint)
        self.assertEqual(status,200)
        self.assertTrue(headers["content-type"].startswith("text/csv"),headers)
        self.assertIn("attachment",headers["content-disposition"])
        self.assertIn('filename="stockroom-period.csv"',headers["content-disposition"])
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        payload=raw.decode("utf-8-sig")
        self.assertNotIn(CLASSIFIED_NOTE,payload)
        self.assertNotIn("АРХИВ-ТОЛЬКО-В-ЖУРНАЛЕ",payload)
        self.assertNotIn("УПАКОВКА-В-СРОК",payload)
        self.assertNotIn(SKU,payload)
        reader=csv.DictReader(io.StringIO(payload,newline=""))
        rows=list(reader)
        self.assertEqual(reader.fieldnames,["fromDate","toDate","sku","name",*METRICS])
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["sku"],SECOND)
        self.assertTrue(rows[0]["name"].startswith("'="),rows)
        self.assertEqual(tuple(int(rows[0][field]) for field in METRICS),amounts(window["rows"][0]))
        self.assertEqual((rows[0]["fromDate"],rows[0]["toDate"]),(D3,D4))
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_invalid_and_stale_csv_fail_without_emitting_a_file_or_making_a_change(self):
        previous=scenario(self); disk=self.app.checkpoint(); rev=previous["revision"]
        for a,b,fields in (
            (D4,D3,{}),(None,D4,{}),(D3,None,{}),("2031-02-29",D5,{}),(True,D4,{}),
            (D3,D4,{"sku":""}),(D3,D4,{"sku":"UNKNOWN SKU"}),(D3,D4,{"sku":"UNKNOWN"}),(D3,D4,{"format":"xlsx"}),
            (D3,D4,{"unexpected":1}),
        ):
            with self.subTest(a=a,b=b,extra=fields):
                self.assertEqual(period(self,a,b,revision=rev,status=400,**fields)["error"],"invalid")
        self.assertEqual(self.app.checkpoint(),disk)
        saved=motion(self,"receipt",2,D3,"LATE-OTHER-OPERATOR")
        z=self.app.checkpoint()
        status,headers,raw=self.app.request("POST","/api/period",{"revision":rev,"fromDate":D3,"toDate":D4,"format":"csv"})
        self.assertEqual(status,409)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        self.assertNotIn("content-disposition",headers)
        self.assertEqual(json.loads(raw)["error"],"stale")
        fresh=period(self,revision=saved["revision"],sku=SKU)["period"]
        self.assertEqual(amounts(fresh["totals"]),(22,2,7,2,3,2,20,6))
        self.assertEqual(self.state(),saved)
        self.assertEqual(self.app.checkpoint(),z)

    def test_normal_concurrent_write_never_yields_mixed_revision_or_metrics(self):
        before=scenario(self); rev=before["revision"]
        identify={x["sku"]:x for x in before["snapshot"]["rows"]}
        self.assertEqual(identify[SKU]["onHand"],18)
        barrier=Barrier(2)
        def run(route,request):
            barrier.wait(timeout=4)
            return self.app.json_call("POST",route,{"revision":rev,**request})
        with ThreadPoolExecutor(max_workers=2) as pool:
            report=pool.submit(run,"/api/period",{"fromDate":D3,"toDate":D4,"sku":SKU})
            write=pool.submit(run,"/api/movements",{"sku":SKU,"date":D3,"kind":"receipt","quantity":1,"reference":"SECOND-CHECKOUT","note":""})
            report_status,seen=report.result(timeout=8)
            written_status,after=write.result(timeout=8)
        self.assertEqual(written_status,200)
        self.assertEqual(after["revision"],rev+1)
        self.assertEqual(after["movements"][:-1],before["movements"])
        if report_status==200:
            self.assertEqual(seen["revision"],rev)
            self.assertEqual(amounts(seen["period"]["totals"]),(22,0,7,2,3,2,18,5))
        else:
            self.assertEqual((report_status,seen["error"]),(409,"stale"))
        self.assertEqual(read_stock(snapshot(self,D4))["onHand"],19)
        self.assertEqual(trace(self)["trace"]["onHand"],19)
        final=period(self,sku=SKU)
        self.assertEqual(final["revision"],rev+1)
        self.assertEqual(amounts(final["period"]["totals"]),(22,1,7,2,3,2,19,6))
