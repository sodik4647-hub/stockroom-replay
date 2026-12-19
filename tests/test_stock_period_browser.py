"""Independent real Chromium qualification for the period reconciler and CSV."""

import csv
import io
from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness,expect
from test_stock_ledger_http import D2,D3,D4,SECOND,SKU,product
from test_stock_period_http import CLASSIFIED_NOTE,FICTITIOUS_NAME,METRICS,scenario
from test_stock_trace_http import NEVER

ROUTE="/api/period"


class StockPeriodBrowserAcceptance(StockBrowserHarness):
    @staticmethod
    def panel(page):
        q=page.locator
        q('a[href="#period-summary"]').press("Enter")
        expect(q("#period-from")).to_be_visible()
        return q

    @staticmethod
    def window(q,a=D3,b=D4,sku=""):
        q("#period-from").fill(a); q("#period-to").fill(b)
        q("#period-sku").select_option(sku)

    @staticmethod
    def rows(q):
        return q("#period-list tr.period-row")

    @staticmethod
    def row(q,sku):
        return q(f'#period-list tr.period-row[data-sku="{sku}"]')

    def check_metric(self,q,sku,key,value):
        expect(self.row(q,sku).locator(f'td[data-metric="{key}"] .period-value')).to_have_text(str(value))

    def action(self,page,selector="#period-preview",status=200):
        with page.expect_response(lambda resp:urlsplit(resp.url).path==ROUTE and resp.request.method=="POST") as seen:
            page.locator(selector).press("Enter")
        resp=seen.value
        self.assertEqual(resp.status,status)
        return resp

    def test_mobile_cross_year_listing_selected_export_and_no_private_notes(self):
        state=scenario(self); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page)
        self.window(q)
        self.assertFalse(q("#period-result").is_visible())
        expect(q("#period-export")).to_be_disabled()
        first=self.action(page)
        self.assertEqual(first.request.post_data_json,{"revision":state["revision"],"fromDate":D3,"toDate":D4,"sku":None})
        self.assertEqual(first.json()["period"]["totals"]["closing"],29)
        expect(self.rows(q)).to_have_count(3)
        expect(q("#period-result-title")).to_be_focused()
        for sku,fields in (
            (SKU,{"opening":22,"sold":7,"returned":2,"correctionIn":3,"correctionOut":2,"closing":18}),
            (SECOND,{"opening":4,"received":5,"correctionIn":2,"closing":11}),
            (NEVER,{"opening":0,"closing":0,"movementCount":0}),
        ):
            for metric,num in fields.items():self.check_metric(q,sku,metric,num)
        self.picture(page,"stockroom-v4-period-mobile.png")
        expect(q("#period-result")).not_to_contain_text(CLASSIFIED_NOTE)
        expect(q("#period-result")).not_to_contain_text("УПАКОВКА-В-СРОК")
        self.fit(page)
        q("#period-sku").select_option(SECOND)
        expect(q("#period-result")).to_be_hidden()
        expect(q("#period-export")).to_be_disabled()
        by=self.action(page)
        self.assertEqual(by.json()["period"]["sku"],SECOND)
        expect(self.rows(q)).to_have_count(1)
        expect(self.rows(q).first).to_contain_text(FICTITIOUS_NAME)
        with page.expect_download() as downloaded:
            self.action(page,"#period-export")
        self.assertEqual(downloaded.value.suggested_filename,"stockroom-period.csv")
        text=downloaded.value.path().read_text(encoding="utf-8-sig")
        sheet=list(csv.DictReader(io.StringIO(text,newline="")))
        self.assertEqual(len(sheet),1)
        self.assertEqual((sheet[0]["sku"],sheet[0]["name"],sheet[0]["closing"]),(SECOND,"'"+FICTITIOUS_NAME,"11"))
        self.assertNotIn(CLASSIFIED_NOTE,text)
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_stale_download_returns_no_file_preserves_scope_then_requires_own_preview(self):
        state=scenario(self)
        page=self.page(1366); q=self.panel(page); self.window(q,sku=SKU)
        observed=[]; sent=[]
        page.on("download",lambda file:observed.append(file.suggested_filename))
        page.on("request",lambda req:sent.append(req.post_data_json) if urlsplit(req.url).path==ROUTE else None)
        first=self.action(page)
        self.assertEqual(first.json()["period"]["totals"]["closing"],18)
        expect(q("#period-export")).to_be_enabled()
        other=self.page(1366); self.event(other,"receipt",4,D3,"ВТОРОЙ-РАБОЧИЙ-ЭКРАН")
        latest=self.state(); disk=self.app.checkpoint()
        failed=self.action(page,"#period-export",status=409)
        self.assertEqual(failed.json()["error"],"stale")
        expect(q("#period-result")).to_be_hidden(); expect(q("#period-export")).to_be_disabled()
        expect(q("#period-from")).to_have_value(D3)
        expect(q("#period-to")).to_have_value(D4); expect(q("#period-sku")).to_have_value(SKU)
        self.assertEqual(observed,[])
        self.assertEqual(len(sent),2)
        self.assertEqual([x["revision"] for x in sent],[state["revision"]]*2)
        good=self.action(page)
        self.assertEqual(good.json()["revision"],latest["revision"])
        expect(q("#period-export")).to_be_enabled()
        self.check_metric(q,SKU,"received",4); self.check_metric(q,SKU,"closing",22)
        with page.expect_download() as good_file:
            actual=self.action(page,"#period-export")
        self.assertEqual(actual.request.post_data_json["revision"],latest["revision"])
        content=good_file.value.path().read_text(encoding="utf-8-sig")
        self.assertNotIn("ВТОРОЙ-РАБОЧИЙ-ЭКРАН",content)
        self.assertEqual(observed,["stockroom-period.csv"])
        self.assertEqual(self.state(),latest)
        self.assertEqual(self.app.checkpoint(),disk)

    def test_keyboard_paging_selects_25_rows_but_download_includes_all_and_preserves_input(self):
        scenario(self)
        for n in range(28):
            product(self,f"EXTRA-{n:03}",f"Учебная пустая карточка {n}",0)
        state=self.state(); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page); self.window(q)
        sent=[]
        page.on("request",lambda req:sent.append(req.post_data_json) if urlsplit(req.url).path==ROUTE else None)
        expect(q("#period-result")).to_be_hidden()
        before=self.action(page)
        all_rows=before.json()["period"]["rows"]
        self.assertEqual(len(all_rows),31)
        expect(self.rows(q)).to_have_count(25)
        expect(q("#period-prev")).to_be_disabled()
        q("#period-next").press("Enter")
        expect(self.rows(q)).to_have_count(6)
        expect(q("#period-next")).to_be_disabled()
        self.assertEqual(len(sent),1)
        self.assertEqual([item["sku"] for item in all_rows[-6:]],self.rows(q).evaluate_all('rows=>rows.map(row=>row.dataset.sku)'))
        with page.expect_download() as full:
            self.action(page,"#period-export")
        sheet=list(csv.DictReader(io.StringIO(full.value.path().read_text(encoding="utf-8-sig"),newline="")))
        self.assertEqual([x["sku"] for x in sheet],[x["sku"] for x in all_rows])
        for column in METRICS:
            self.assertEqual(sum(int(x[column]) for x in sheet),before.json()["period"]["totals"][column])
        q("#period-from").fill(D2)
        expect(q("#period-result")).to_be_hidden(); expect(q("#period-export")).to_be_disabled()
        self.assertEqual(len(sent),2)
        q("#period-clear").press("Enter")
        expect(q("#period-from")).to_have_value(""); expect(q("#period-to")).to_have_value("")
        self.assertEqual(self.state(),state)
        self.assertEqual(self.app.checkpoint(),disk)
        self.fit(page)
