"""Independent genuine Chromium workflow acceptance for the loopback inventory journal."""

import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import unittest
from urllib.parse import urlsplit

from stock_qa_support import StockCase
from test_stock_ledger_http import SKU,SECOND,D1,D2,D3,D4,D5,NAME,product,motion
from test_stock_import_http import data,row

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    expect=sync_playwright=None


class StockBrowserHarness(StockCase):
    @classmethod
    def setUpClass(cls):
        required=os.getenv("SR_REQUIRE_BROWSER")=="1"
        if sync_playwright is None:
            if required: raise RuntimeError("Browser checks require Playwright")
            raise unittest.SkipTest("Playwright unavailable; core checks still run")
        runner=sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        explicit=os.getenv("SR_CHROMIUM")
        path=next((x for name in ("chromium","chromium-browser","google-chrome") if (x:=shutil.which(name))),None)
        cause=None
        for exe in [explicit] if explicit else list(dict.fromkeys([path,None])):
            try:
                cls.browser=runner.chromium.launch(executable_path=exe,headless=True,args=[
                    "--disable-background-networking","--no-proxy-server",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                ])
                cls.addClassCleanup(cls.browser.close)
                return
            except Exception as failure:
                cause=failure
        if required or explicit: raise RuntimeError("No working Chromium") from cause
        raise unittest.SkipTest("No Chromium installed; set SR_CHROMIUM")

    def setUp(self):
        super().setUp()
        self.outside=[]; self.page_errors=[]
        self.addCleanup(self.assertEqual,self.outside,[],"Outside origin blocked")
        self.addCleanup(self.assertEqual,self.page_errors,[],"Unhandled browser exception")

    def page(self,width=360,js=True):
        ctx=self.browser.new_context(viewport={"width":width,"height":820},is_mobile=width<500,has_touch=width<500,
            locale="ru-RU",timezone_id="Asia/Tokyo",accept_downloads=True,service_workers="block",java_script_enabled=js)
        self.addCleanup(ctx.close)
        locality=urlsplit(self.app.origin)
        def local(route):
            uri=urlsplit(route.request.url)
            if (uri.scheme,uri.netloc)!=(locality.scheme,locality.netloc):
                self.outside.append(route.request.url); route.abort()
            else: route.continue_()
        ctx.route("**/*",local)
        page=ctx.new_page(); page.on("pageerror",lambda failure:self.page_errors.append(str(failure)))
        page.set_default_timeout(6000)
        if js:
            with page.expect_response(lambda r:urlsplit(r.url).path=="/api/state") as loaded:
                page.goto(self.app.origin,wait_until="domcontentloaded")
            self.assertEqual(loaded.value.status,200)
            expect(page.locator("#sku-open")).to_be_enabled()
        else:
            page.goto(self.app.origin,wait_until="domcontentloaded")
        return page

    def request_of(self,page,route,verb,button,status=200,keyboard=None):
        with page.expect_response(lambda r:urlsplit(r.url).path==route and r.request.method==verb) as confirmed:
            if keyboard: button.press(keyboard)
            else: button.click()
        self.assertEqual(confirmed.value.status,status)

    def put_sku(self,page,sku=SKU,name=NAME,threshold=2):
        q=page.locator
        q("#sku-open").press("Enter")
        expect(q("#sku-dialog")).to_be_visible()
        q("#sku-code").fill(sku); q("#sku-name").fill(name); q("#sku-threshold").fill(str(threshold))
        self.request_of(page,"/api/products","PUT",q("#sku-save"))
        expect(q("#sku-dialog")).to_be_hidden()

    def event(self,page,kind,qty,day,ref,note="",status=200):
        q=page.locator
        q("#event-open").click(); expect(q("#event-dialog")).to_be_visible()
        q("#event-sku").select_option(SKU); q("#event-kind").select_option(kind)
        q("#event-date").fill(day); q("#event-quantity").fill(str(qty))
        q("#event-source").fill(ref); q("#event-note").fill(note)
        self.request_of(page,"/api/movements","POST",q("#event-save"),status)
        if status==200: expect(q("#event-dialog")).to_be_hidden()
        else: expect(q("#event-dialog")).to_be_visible()

    def check_onhand(self,page,qty,sku=SKU):
        loc=page.locator("#stock-list > tr").filter(has_text=sku)
        expect(loc.locator("td").nth(1)).to_contain_text(re.compile(rf"^{qty}(?:\s*ед\.?)?$"))

    def fit(self,page,width=360):
        spans=page.evaluate("() => [innerWidth, document.documentElement.clientWidth, document.documentElement.scrollWidth, document.body.scrollWidth]")
        self.assertEqual(spans[0],width,spans)
        self.assertLessEqual(max(spans[2:]),spans[1]+1,spans)

    def picture(self,page,name):
        if folder:=os.getenv("SR_SCREENSHOTS"):
            dest=Path(folder); dest.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(dest/name),full_page=True,animations="disabled")


class StockBrowserAcceptance(StockBrowserHarness):
    def test_mobile_real_entry_cross_year_as_of_native_filter_exact_download_no_writes(self):
        page=self.page(); q=page.locator
        expect(q("#event-open")).to_be_disabled()
        self.put_sku(page); self.put_sku(page,SECOND,"Пустой тестовый артикул",0)
        self.event(page,"receipt",5,D2,"RECEIVE-1")
        self.event(page,"sale",3,D3,"SALE-1")
        self.event(page,"correction",-1,D5,"ADJUST-1",note="Учебный пересчёт вымышленного количества")
        self.check_onhand(page,1)
        expect(q("#journal-list")).to_contain_text("ADJUST-1")
        before=self.state(); raw=self.app.checkpoint()
        q("#stock-filter").select_option("reorder")
        expect(q("#stock-list > tr")).to_have_count(1)
        expect(q("#stock-list")).to_contain_text(SKU)
        q("#stock-filter").select_option("zero")
        expect(q("#stock-list > tr")).to_have_count(1)
        expect(q("#stock-list")).to_contain_text(SECOND)
        q("#stock-filter").select_option("")
        q("#replay-date").fill(D2)
        self.request_of(page,"/api/snapshot","POST",q("#replay-preview"),keyboard="Enter")
        self.check_onhand(page,5)
        with page.expect_download() as downloaded:
            q("#snapshot-export").click()
        self.assertEqual(downloaded.value.suggested_filename,"stockroom-snapshot.csv")
        extract=list(csv.reader(io.StringIO(downloaded.value.path().read_text(encoding="utf-8-sig"),newline="")))
        self.assertTrue(any(SKU in line and "5" in line for line in extract),extract)
        with page.expect_download() as packed:
            q("#backup-download").click()
        self.assertEqual(packed.value.suggested_filename,"stockroom-workspace.json")
        self.assertEqual(json.loads(packed.value.path().read_bytes())["movements"],before["movements"])
        self.assertEqual(self.state(),before)
        self.assertEqual(self.app.checkpoint(),raw)
        self.fit(page)
        self.picture(page,"stockroom-mobile-dated.png")

    def test_csv_preview_becomes_inapplicable_on_edit_and_stale_other_tab_then_requires_repreview(self):
        product(self); motion(self,"receipt",8,D2,"RESTOCK")
        page=self.page(); q=page.locator
        before=self.state(); raw=self.app.checkpoint()
        payload=data([row("sale",2,D3,"MOV-UI-1"),row("customer_return",1,D4,"MOV-UI-2")])
        q("#import-csv").fill(payload)
        expect(q("#import-commit")).to_be_disabled()
        self.request_of(page,"/api/import/preview","POST",q("#import-preview"))
        expect(q("#import-result")).to_be_visible()
        expect(q("#import-commit")).to_be_enabled()
        self.assertEqual(self.state(),before)
        self.assertEqual(self.app.checkpoint(),raw)
        changed=data([row("sale",3,D3,"MOV-UI-1"),row("customer_return",1,D4,"MOV-UI-2")])
        q("#import-csv").fill(changed)
        expect(q("#import-result")).to_be_hidden()
        expect(q("#import-commit")).to_be_disabled()
        self.request_of(page,"/api/import/preview","POST",q("#import-preview"))
        external=motion(self,"receipt",1,D2,"SECOND-TAB-RECEIPT")
        externally_written=self.app.checkpoint()
        self.request_of(page,"/api/import","POST",q("#import-commit"),status=409)
        expect(q("#import-commit")).to_be_disabled()
        expect(q("#import-csv")).to_have_value(changed.replace("\r\n","\n"))
        self.assertEqual(self.state(),external)
        self.assertEqual(self.app.checkpoint(),externally_written)
        self.request_of(page,"/api/import/preview","POST",q("#import-preview"))
        self.request_of(page,"/api/import","POST",q("#import-commit"))
        complete=self.state()
        self.assertEqual(complete["revision"],external["revision"]+1)
        self.assertEqual([x["reference"] for x in complete["movements"]][-2:],["MOV-UI-1","MOV-UI-2"])
        self.assertEqual(complete["snapshot"]["rows"][0]["onHand"],7)
        self.fit(page)

    def test_negative_historical_event_preserves_open_form_then_corrected_action_is_explicit(self):
        product(self); motion(self,"receipt",5,D2,"RESTOCK")
        page=self.page(1366); q=page.locator
        original=self.state(); raw=self.app.checkpoint()
        self.event(page,"sale",1,D1,"PAST-ATTEMPT",status=409)
        expect(q("#event-source")).to_have_value("PAST-ATTEMPT")
        expect(q("#event-quantity")).to_have_value("1")
        self.assertEqual(self.state(),original)
        self.assertEqual(self.app.checkpoint(),raw)
        q("#event-date").fill(D3)
        self.request_of(page,"/api/movements","POST",q("#event-save"))
        expect(q("#event-dialog")).to_be_hidden()
        self.check_onhand(page,4)
        after=self.state()
        self.assertEqual(len(after["movements"]),2)
        self.assertEqual(after["movements"][-1]["date"],D3)
        self.fit(page,1366)


if __name__=="__main__":
    unittest.main()
