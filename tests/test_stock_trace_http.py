"""Independent V2 chronology, revision and V1 workspace checks through the real CLI."""

import hashlib
import json

from stock_qa_support import ManagedStock, ROOT, StockCase
from test_stock_ledger_http import D1, D2, D3, D4, D5, NAME, SECOND, SKU, cli, motion, product, read_stock, snapshot

NEVER="DEMO-EMPTY"
BEFORE="2030-12-28"


def cross_year(case):
    for sku,name in ((SKU,NAME),(SECOND,"Другой товар"),(NEVER,"Ещё нет движений")):
        product(case,sku,name,threshold=0)
    motion(case,"receipt",12,D2,"R-DEC",note="Учебная поставка")
    motion(case,"sale",5,D3,"S-JAN")
    motion(case,"customer_return",2,D4,"U-JAN")
    motion(case,"correction",-3,D5,"C-JAN",note="Учебный пересчёт")
    motion(case,"receipt",34,D2,"OTHER-SKU",sku=SECOND,note="Заметка другого товара")
    motion(case,"receipt",1,D1,"LATE-DEC",note="Учебная запись задним числом")
    motion(case,"sale",1,D3,"LATE-SAME-DAY")
    return case.state()


def trace(case, sku=SKU, *, revision=None, expected=200, **opts):
    return case.apply("POST","/api/trace",{"sku":sku,**opts},revision=revision,status=expected)


class StockTraceAcceptance(StockCase):
    def test_late_event_same_day_order_signed_delta_and_exact_as_of(self):
        current=cross_year(self); disk=self.app.checkpoint(); rev=current["revision"]
        record={row["reference"]:row for row in current["movements"]}
        expected=[
            ("LATE-DEC",1,0,1), ("R-DEC",12,1,13), ("S-JAN",-5,13,8),
            ("LATE-SAME-DAY",-1,8,7), ("U-JAN",2,7,9), ("C-JAN",-3,9,6),
        ]
        for cutoff,total,balance in ((BEFORE,0,0),(D2,2,13),(D4,5,9),(None,6,6)):
            with self.subTest(cutoff=cutoff):
                raw=trace(self,sku=SKU.lower(),revision=rev,date=cutoff)
                self.assertEqual(raw["revision"],rev)
                view=raw["trace"]
                self.assertEqual(set(view),{"sku","name","date","onHand","total","offset","limit","rows"})
                self.assertEqual((view["sku"],view["name"],view["date"],view["total"],view["onHand"],view["offset"],view["limit"]),
                                 (SKU,NAME,cutoff,total,balance,0,25))
                self.assertEqual(view["onHand"],read_stock(snapshot(self,cutoff))["onHand"])
                self.assertEqual([(r["reference"],r["delta"],r["before"],r["after"]) for r in view["rows"]],expected[:total])
                for row in view["rows"]:
                    saved=record[row["reference"]]
                    self.assertEqual(set(row),set(saved)-{"sku"}|{"delta","before","after"})
                    self.assertEqual(dict(saved),{"sku":SKU,**{key:value for key,value in row.items() if key not in {"delta","before","after"}}})
                self.assertNotIn("Заметка другого товара",json.dumps(raw,ensure_ascii=False))
        self.assertEqual(self.state(),current)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_paging_starts_with_running_carry_not_zero_and_never_writes(self):
        current=cross_year(self); rev=current["revision"]; disk=self.app.checkpoint()
        all_rows=trace(self,revision=rev,date=D4)["trace"]["rows"]
        for offset,limit,expected in ((0,2,all_rows[:2]),(2,1,all_rows[2:3]),(2,3,all_rows[2:]),(4,2,all_rows[4:]),(5,25,[]),(5000,100,[])):
            with self.subTest(offset=offset,limit=limit):
                row=trace(self,revision=rev,date=D4,offset=offset,limit=limit)["trace"]
                self.assertEqual((row["offset"],row["limit"],row["total"],row["onHand"],row["rows"]), (offset,limit,5,9,expected))
        self.assertEqual((all_rows[2]["before"],all_rows[2]["after"]),(13,8))
        never=trace(self,NEVER,revision=rev)["trace"]
        self.assertEqual((never["total"],never["onHand"],never["rows"]),(0,0,[]))
        other=trace(self,SECOND,revision=rev)["trace"]
        self.assertEqual((other["total"],other["onHand"],[r["reference"] for r in other["rows"]]),(1,34,["OTHER-SKU"]))
        self.assertEqual(self.state(),current)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_stale_page_needs_fresh_revision_and_comes_from_one_snapshot(self):
        current=cross_year(self); rev=current["revision"]
        first=trace(self,revision=rev,offset=0,limit=1)["trace"]
        self.assertEqual(first["rows"][0]["reference"],"LATE-DEC")
        other=motion(self,"receipt",10,BEFORE,"SECOND-OPERATOR-LATE")
        disk=self.app.checkpoint()
        for offset in (0,1):
            reply=trace(self,revision=rev,offset=offset,limit=1,expected=409)
            self.assertEqual(reply["error"],"stale")
        self.assertEqual(self.app.checkpoint(),disk)
        fresh=trace(self,revision=other["revision"],offset=1,limit=1)["trace"]
        self.assertEqual((fresh["onHand"],fresh["total"]),(16,7))
        self.assertEqual((fresh["rows"][0]["reference"],fresh["rows"][0]["before"],fresh["rows"][0]["after"]),("LATE-DEC",10,11))
        self.assertEqual(self.state(),other)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_shape_and_bound_validation_is_read_only(self):
        current=cross_year(self); rev=current["revision"]; disk=self.app.checkpoint()
        for fields in (
            {"date":"2031-02-29"},{"date":"2030-13-31"},{"date":True},
            {"offset":-1},{"offset":5001},{"offset":False},{"offset":"2"},
            {"limit":0},{"limit":101},{"limit":1.5},{"limit":True},{"unexpected":1},
        ):
            with self.subTest(fields=fields):
                trace(self,revision=rev,expected=400,**fields)
        for sku in (None,"","SKU-MISSING"):
            with self.subTest(sku=sku): trace(self,sku,revision=rev,expected=400)
        self.call("POST","/api/trace",{"revision":rev},status=400)
        self.assertEqual(self.state(),current)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_bundled_v1_backup_restores_exactly_with_computed_trace_not_new_schema(self):
        demo=ROOT/"examples"/"paper-workshop-demo-backup.json"
        # Read-only operator sample shipped by V1; pin digest before using it as legacy data.
        source=demo.read_bytes(); source_checkpoint=(source,demo.stat().st_mtime_ns)
        self.assertEqual(hashlib.sha256(source).hexdigest(),"03d8fbb9fd96ee36218c47952327a5c66005ccfe1842591567fb179f23e29776")
        older=json.loads(source); self.assertEqual(older["schema"],1)
        path=self.scratch/"Отдельная копия V1.json"
        restored=cli(self.scratch,"restore-backup",demo,"--db",path)
        self.assertEqual(restored.returncode,0,restored.stderr)
        old=ManagedStock(self.scratch,path.name); self.addCleanup(old.stop); old.start()
        checkpoint=old.checkpoint()
        self.assertEqual(checkpoint[0],source)
        http,current=old.json_call("GET","/api/state")
        self.assertEqual(http,200)
        self.assertEqual({k:current[k] for k in older},older)
        for row in current["snapshot"]["rows"]:
            req={"revision":current["revision"],"sku":row["sku"]}
            status,response=old.json_call("POST","/api/trace",req)
            self.assertEqual(status,200,response)
            self.assertEqual(response["trace"]["onHand"],row["onHand"])
        self.assertEqual(old.checkpoint(),checkpoint)
        old.stop(); old.start()
        status,_,backup=old.request("GET","/api/backup")
        self.assertEqual((status,backup),(200,source))
        self.assertEqual(old.checkpoint(),checkpoint)
        self.assertEqual((demo.read_bytes(),demo.stat().st_mtime_ns),source_checkpoint)
