"""Independent physical-count tests against the real append-only local server."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from stock_qa_support import StockCase
from test_stock_import_http import data,row
from test_stock_ledger_http import D1,D2,D3,D4,D5,SECOND,SKU,motion,product,read_stock,snapshot
from test_stock_trace_http import NEVER,trace

REFERENCE="ПЕРЕСЧЁТ ЯНВАРЬ 1"
NOTE="Проверка вымышленной полки после закрытия."
TWO=[{"sku":SKU,"counted":7},{"sku":SECOND,"counted":6}]


def inventory(case, second=True, tail_receipt=False):
    product(case,SKU,"Блокнот",5)
    motion(case,"receipt",10,D2,"BOOK-DELIVERY")
    motion(case,"sale",6,D4,"BOOK-OUT")
    if tail_receipt:
        motion(case,"receipt",100,D5,"BOOK-LAST-POSITIVE")
    if second:
        product(case,SECOND,"Упаковка",4)
        motion(case,"receipt",4,D2,"PACK-DELIVERY",sku=SECOND)
        motion(case,"customer_return",3,D5,"PACK-RETURN",sku=SECOND)
    return case.state()


def request(items=None,**changes):
    return {"date":D3,"reference":REFERENCE,"note":NOTE,"items":TWO if items is None else items,**changes}


def plan(case,body=None, *, revision=None,status=200):
    return case.apply("POST","/api/count/preview",request() if body is None else body,revision=revision,status=status)


def confirm(case,token,body=None, *, revision=None,status=200):
    return case.apply("POST","/api/count",{**(request() if body is None else body),"confirmation":token},revision=revision,status=status)


class StockPhysicalCountAcceptance(StockCase):
    def test_atomic_end_of_day_count_creates_only_mismatches_and_keeps_normal_trace(self):
        inventory(self); product(self,NEVER,"Третья без движений",0)
        initial=self.state(); disk=self.app.checkpoint(); rev=initial["revision"]
        body=request(TWO+[{"sku":NEVER,"counted":0}])
        shown=plan(self,body,revision=rev); view=shown["preview"]
        self.assertEqual((shown["revision"],view["date"],view["reference"],view["total"],view["adjusted"],view["unchanged"]),
                         (rev,D3,REFERENCE,3,2,1))
        self.assertEqual(set(view["rows"][0]),{"sku","name","expected","counted","delta","currentBefore","currentAfter"})
        rows={r["sku"]:r for r in view["rows"]}
        self.assertEqual([[rows[s][k] for k in ("expected","counted","delta","currentBefore","currentAfter")]
                          for s in (SKU,SECOND,NEVER)],[[10,7,-3,4,1],[4,6,2,7,9],[0,0,0,0,0]])
        self.assertEqual(self.state(),initial)
        self.assertEqual(self.app.checkpoint(),disk)
        final=confirm(self,shown["confirmation"],body,revision=rev)
        self.assertEqual((final["revision"],final["report"]),(rev+1,{"total":3,"adjusted":2,"unchanged":1}))
        self.assertEqual(final["movements"][:len(initial["movements"])],initial["movements"])
        appended=final["movements"][len(initial["movements"]):]
        self.assertEqual({(r["sku"],r["kind"],r["quantity"],r["date"],r["reference"],r["note"]) for r in appended},
                         {(SKU,"correction",-3,D3,REFERENCE,NOTE),(SECOND,"correction",2,D3,REFERENCE,NOTE)})
        self.assertEqual([r["sequence"] for r in appended],[5,6])
        self.assertEqual([read_stock(snapshot(self,D3),s)["onHand"] for s in (SKU,SECOND,NEVER)],[7,6,0])
        self.assertEqual([read_stock(final["snapshot"],s)["onHand"] for s in (SKU,SECOND,NEVER)],[1,9,0])
        for sku,expected in ((SKU,[(10,7),(7,1)]),(SECOND,[(4,6),(6,9)])):
            movement=trace(self,sku)["trace"]["rows"]
            self.assertEqual([(r["before"],r["after"]) for r in movement[-2:]],expected)
        _,_,saved=self.app.request("GET","/api/backup")
        self.assertEqual(self.app.checkpoint()[0],saved)
        stored=self.app.checkpoint(); current=self.state()
        self.app.stop(); self.app.start()
        self.assertEqual(self.state(),current)
        self.assertEqual(self.app.checkpoint(),stored)

    def test_backdate_cannot_cut_later_sale_prefix_despite_final_stock_and_second_valid_sku(self):
        initial=inventory(self,tail_receipt=True); disk=self.app.checkpoint()
        # End of the full ledger would remain 97, but 3 counted cannot cover a prior recorded future sale of 6.
        body=request([{"sku":SECOND,"counted":8},{"sku":SKU,"counted":3}])
        denied=plan(self,body,status=409)
        self.assertEqual(denied["error"],"overdraw")
        self.assertIn(D4,denied["message"])
        self.assertNotIn("confirmation",denied)
        self.assertEqual(read_stock(snapshot(self))["onHand"],104)
        self.assertEqual(self.state(),initial)
        self.assertEqual(self.app.checkpoint(),disk)
        corrected=request([{"sku":SECOND,"counted":8},{"sku":SKU,"counted":6}])
        fixed=plan(self,corrected); end=confirm(self,fixed["confirmation"],corrected)
        by_sku={r["sku"]:r for r in end["snapshot"]["rows"]}
        self.assertEqual((by_sku[SKU]["onHand"],by_sku[SECOND]["onHand"]),(100,11))
        self.assertEqual(len(end["movements"]),len(initial["movements"])+2)

    def test_token_exact_content_same_revision_stale_and_restart_never_write(self):
        initial=inventory(self); rev=initial["revision"]; disk=self.app.checkpoint()
        shown=plan(self,revision=rev); token=shown["confirmation"]
        edits=(
            request(note="Изменена причина."),
            request(reference="ДРУГОЙ ПЕРЕСЧЁТ"),
            request(date=D2),
            request([{"sku":SKU,"counted":8},{"sku":SECOND,"counted":6}]),
            request(list(reversed(TWO))),
        )
        for altered in edits:
            with self.subTest(altered=altered):
                self.assertEqual(confirm(self,token,altered,revision=rev,status=409)["error"],"preview-required")
        csv_token=self.apply("POST","/api/import/preview",{"csv":data([row("receipt",1,D3,"OTHER-TOKEN")])})["confirmation"]
        self.assertEqual(confirm(self,csv_token,status=409)["error"],"preview-required")
        self.assertEqual(self.app.checkpoint(),disk)
        self.app.stop(); self.app.start()
        self.assertEqual(confirm(self,token,status=409)["error"],"preview-required")
        self.assertEqual(self.app.checkpoint(),disk)
        actual=plan(self); refreshed=actual["confirmation"]
        moved=motion(self,"receipt",1,D1,"SECOND-CASHIER"); updated=self.app.checkpoint()
        self.assertEqual(confirm(self,refreshed,revision=rev,status=409)["error"],"stale")
        self.assertEqual(self.state(),moved)
        self.assertEqual(self.app.checkpoint(),updated)
        new=plan(self)
        self.assertEqual([r["delta"] for r in new["preview"]["rows"] if r["sku"]==SKU],[-4])
        final=confirm(self,new["confirmation"])
        self.assertEqual(final["revision"],moved["revision"]+1)
        self.assertEqual(read_stock(final["snapshot"])["onHand"],1)

    def test_equal_counts_have_no_history_even_after_a_real_count_and_id_reuses_safe(self):
        inventory(self); initial=self.state(); disk=self.app.checkpoint()
        unchanged=request([{"sku":SKU,"counted":10},{"sku":SECOND,"counted":4}])
        draft=plan(self,unchanged); same=confirm(self,draft["confirmation"],unchanged)
        self.assertEqual((same["revision"],same["report"]),(initial["revision"],{"total":2,"adjusted":0,"unchanged":2}))
        self.assertEqual(self.state(),initial)
        self.assertEqual(self.app.checkpoint(),disk)
        planned=plan(self); modified=confirm(self,planned["confirmation"]); last=self.app.checkpoint()
        retry=plan(self); self.assertEqual(retry["preview"]["adjusted"],0)
        repeated=confirm(self,retry["confirmation"])
        self.assertEqual(repeated["revision"],modified["revision"])
        self.assertEqual(self.state(),{k:v for k,v in modified.items() if k!="report"})
        self.assertEqual(self.app.checkpoint(),last)
        # A same-reference second adjustment would be ambiguous and must not append.
        bad=request([{"sku":SKU,"counted":8},{"sku":SECOND,"counted":6}],reference=REFERENCE.lower())
        self.assertEqual(plan(self,bad,status=409)["error"],"duplicate-conflict")
        self.assertEqual(self.app.checkpoint(),last)

    def test_invalid_zero_floats_dup_sku_unknown_rows_date_and_missing_reason_never_write(self):
        start=inventory(self); before=self.app.checkpoint()
        for body in (
            request([]),request([{"sku":SKU,"counted":True}]),request([{"sku":SKU,"counted":-1}]),
            request([{"sku":SKU,"counted":1.5}]),request([{"sku":SKU,"counted":500000001}]),
            request([{"sku":SKU,"counted":100011}]),
            request([{"sku":SKU,"counted":7},{"sku":SKU.lower(),"counted":8}]),
            request([{"sku":"MISSING","counted":7}]),request([{"sku":SKU,"counted":7,"buy":True}]),
            request(note=" "),request(date="2031-02-29"),
        ):
            with self.subTest(body=body):
                self.assertEqual(plan(self,body,status=400)["error"],"invalid")
        self.assertEqual(self.state(),start)
        self.assertEqual(self.app.checkpoint(),before)


    def test_simultaneous_count_and_normal_receipt_accept_one_whole_order(self):
        initial=inventory(self); rev=initial["revision"]
        token=plan(self,revision=rev)["confirmation"]
        start=Barrier(2)
        ordinary={"revision":rev,"sku":SKU,"date":D1,"kind":"receipt","quantity":1,
                  "reference":"Соседний оператор","note":""}
        counted={"revision":rev,**request(),"confirmation":token}
        def dispatch(path,body):
            start.wait(timeout=4)
            return self.app.json_call("POST",path,body)
        with ThreadPoolExecutor(max_workers=2) as pool:
            batch=pool.submit(dispatch,"/api/count",counted)
            single=pool.submit(dispatch,"/api/movements",ordinary)
            outcome=[batch.result(timeout=8),single.result(timeout=8)]
        self.assertEqual(sorted(code for code,_ in outcome),[200,409])
        rejected=next(detail for code,detail in outcome if code==409)
        self.assertEqual(rejected["error"],"stale")
        current=self.state()
        self.assertEqual(current["revision"],rev+1)
        self.assertEqual(current["movements"][:len(initial["movements"])],initial["movements"])
        winner=current["movements"][len(initial["movements"]):]
        if outcome[0][0]==200:
            self.assertEqual([(x["sku"],x["quantity"]) for x in winner],[(SKU,-3),(SECOND,2)])
            self.assertTrue(all(x["reference"]==REFERENCE for x in winner))
        else:
            self.assertEqual(len(winner),1)
            self.assertEqual(winner[0]["reference"],ordinary["reference"])
            renewed=plan(self)
            completion=confirm(self,renewed["confirmation"])
            self.assertEqual(completion["revision"],rev+2)
            self.assertEqual([(x["sku"],x["quantity"]) for x in completion["movements"][-2:]],[(SKU,-4),(SECOND,2)])
