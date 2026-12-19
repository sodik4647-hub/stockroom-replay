"""Real operator physical count, safe retries, audit and mobile navigation."""

import csv
import io
from urllib.parse import urlsplit
from test_stock_browser import StockBrowserHarness,expect
from test_stock_count_http import NOTE,REFERENCE,inventory
from test_stock_ledger_http import D1,D2,D3,D4,SECOND,SKU,motion,read_stock
from test_stock_trace_browser import hold_one_loopback_response,release

PREVIEW="/api/count/preview"
COUNT="/api/count"


class StockCountBrowser(StockBrowserHarness):
    @staticmethod
    def panel(page):
        q=page.locator
        q('a[href="#count-summary"]').press("Enter")
        expect(q("#count-date")).to_be_visible()
        return q

    @staticmethod
    def enter(q,*,first=7,second=6,day=D3):
        q("#count-date").fill(day); q("#count-reference").fill(REFERENCE); q("#count-note").fill(NOTE)
        lines=q("#count-items .count-line")
        lines.first.locator(".count-sku").select_option(SKU)
        lines.first.locator(".count-counted").fill(str(first))
        if second is not None:
            q("#count-add").press("Enter"); expect(lines).to_have_count(2)
            selector=lines.last.locator(".count-sku")
            expect(selector).to_be_focused()
            assert selector.locator(f"option[value='{SKU}']").evaluate("(o)=>o.disabled")
            selector.select_option(SECOND)
            lines.last.locator(".count-counted").fill(str(second))
        return lines

    def action(self,page,route,status=200,keyboard=False):
        ctrl="#count-preview" if route==PREVIEW else "#count-commit"
        with page.expect_response(lambda r:urlsplit(r.url).path==route and r.request.method=="POST") as seen:
            if keyboard:
                page.locator(ctrl).press("Enter")
            else:
                page.locator(ctrl).click()
        self.assertEqual(seen.value.status,status)
        return seen.value.json()

    def test_mobile_atomic_count_explicit_commit_leaves_normal_trace_and_csv_safe(self):
        initial=inventory(self); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page); lines=self.enter(q)
        expect(q("#count-commit")).to_be_disabled()
        self.action(page,PREVIEW,keyboard=True)
        expect(q("#count-result-title")).to_be_focused()
        expect(q("#count-list .count-result-row")).to_have_count(2)
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-expected')).to_have_text("10")
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text("-3")
        expect(q(f'.count-result-row[data-sku="{SECOND}"] .count-delta')).to_have_text("+2")
        self.picture(page,"stockroom-v3-count-mobile.png")
        self.assertEqual(self.app.checkpoint(),disk)
        lines.first.locator(".count-counted").fill("8")
        expect(q("#count-result")).to_be_hidden(); expect(q("#count-commit")).to_be_disabled()
        self.assertEqual(self.state(),initial)
        self.action(page,PREVIEW)
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text("-2")
        self.assertEqual(self.app.checkpoint(),disk)
        completed=self.action(page,COUNT,keyboard=True)
        expect(q("#count-feedback")).to_contain_text("Записано корректировок: 2")
        expect(q("#count-result")).to_be_hidden()
        self.assertEqual(completed["revision"],initial["revision"]+1)
        after=self.app.checkpoint()
        self.assertEqual((read_stock(completed["snapshot"],SKU)["onHand"],read_stock(completed["snapshot"],SECOND)["onHand"]),(2,9))
        q('a[href="#trace-summary"]').press("Enter")
        q("#trace-sku").select_option(SKU)
        self.request_of(page,"/api/trace","POST",q("#trace-preview"))
        correction=q("#trace-list .trace-row[data-kind='correction']")
        expect(correction).to_have_count(1)
        expect(correction.locator(".trace-before")).to_have_text("10")
        expect(correction.locator(".trace-after")).to_have_text("8")
        expect(correction).to_contain_text(REFERENCE); expect(correction).to_contain_text(NOTE)
        with page.expect_download() as downloaded:
            q("#snapshot-export").click()
        text=downloaded.value.path().read_text(encoding="utf-8-sig")
        self.assertNotIn(NOTE,text); self.assertNotIn(REFERENCE,text)
        self.assertEqual(len(list(csv.reader(io.StringIO(text,newline="")))),3)
        self.assertEqual(self.app.checkpoint(),after)
        self.fit(page)

    def test_backdate_error_preserves_both_inputs_and_cannot_commit_valid_subset(self):
        baseline=inventory(self,tail_receipt=True); disk=self.app.checkpoint()
        page=self.page(1366); q=self.panel(page); lines=self.enter(q,first=3,second=8)
        rejected=self.action(page,PREVIEW,status=409)
        self.assertEqual(rejected["error"],"overdraw")
        expect(q("#count-feedback")).to_contain_text(D4)
        expect(q("#count-reference")).to_have_value(REFERENCE); expect(q("#count-note")).to_have_value(NOTE)
        expect(lines.first.locator(".count-counted")).to_have_value("3")
        expect(lines.last.locator(".count-counted")).to_have_value("8")
        expect(q("#count-commit")).to_be_disabled(); expect(q("#count-result")).to_be_hidden()
        self.assertEqual(self.state(),baseline)
        self.assertEqual(self.app.checkpoint(),disk)
        lines.first.locator(".count-counted").fill("6")
        self.action(page,PREVIEW)
        expect(q("#count-commit")).to_be_enabled()
        self.assertEqual(self.app.checkpoint(),disk)
        q("#count-clear").press("Enter")
        expect(q("#count-date")).to_be_focused(); expect(lines).to_have_count(1)
        expect(q("#count-commit")).to_be_disabled(); expect(q("#count-result")).to_be_hidden()
        self.assertEqual(self.app.checkpoint(),disk)
        self.fit(page,1366)

    def test_other_operator_stale_commit_preserves_count_then_lost_ack_does_not_double_record(self):
        original=inventory(self)
        page=self.page(); q=self.panel(page); lines=self.enter(q)
        self.action(page,PREVIEW)
        other=self.page(1366); self.event(other,"receipt",1,D1,"OTHER-SCREEN")
        updated=self.state(); disk=self.app.checkpoint()
        expect(q("#count-commit")).to_be_enabled()
        conflict=self.action(page,COUNT,status=409)
        self.assertEqual(conflict["error"],"stale")
        expect(q("#count-feedback")).to_contain_text("Ввод сохранён")
        expect(q("#count-commit")).to_be_disabled(); expect(q("#count-result")).to_be_hidden()
        expect(lines.first.locator(".count-counted")).to_have_value("7")
        expect(lines.last.locator(".count-counted")).to_have_value("6")
        self.assertEqual(self.app.checkpoint(),disk)
        self.action(page,PREVIEW)
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text("-4")

        def lose_ack(route):
            reply=route.fetch()
            self.assertEqual(reply.status,200,reply.text())
            route.abort("failed")
        page.route("**/api/count",lose_ack)
        with page.expect_event("requestfailed",predicate=lambda r:urlsplit(r.url).path==COUNT):
            q("#count-commit").click()
        expect(q("#count-feedback")).to_contain_text("Ввод сохранён")
        page.unroute("**/api/count")
        written=self.state(); stable=self.app.checkpoint()
        self.assertEqual(written["revision"],updated["revision"]+1)
        self.assertEqual(written["revision"],original["revision"]+2)
        self.assertEqual(len([r for r in written["movements"] if r["reference"]==REFERENCE]),2)
        result=self.action(page,PREVIEW)
        self.assertEqual((result["preview"]["adjusted"],result["preview"]["unchanged"]),(0,2))
        expect(q("#count-feedback")).to_contain_text("Остатки совпадают")
        expect(q("#count-commit")).to_be_disabled()
        self.assertEqual(self.state(),written)
        self.assertEqual(self.app.checkpoint(),stable)
        self.fit(page)

    def test_async_old_preview_never_enables_confirmation_after_operator_changes_value(self):
        initial=inventory(self); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page); lines=self.enter(q)
        hold_one_loopback_response(page,PREVIEW)
        q("#count-preview").click()
        expect(q("html")).to_have_attribute("data-sr-held-status","200")
        expect(q("#count-commit")).to_be_disabled()
        lines.first.locator(".count-counted").fill("8")
        expect(q("#count-result")).to_be_hidden()
        self.action(page,PREVIEW)
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-observed')).to_have_text("8")
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text("-2")
        release(page)
        self.assertEqual(page.evaluate("window.srHeld.outcome"),True)
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-observed')).to_have_text("8")
        expect(q("#count-commit")).to_be_enabled()
        self.assertEqual(self.state(),initial)
        self.assertEqual(self.app.checkpoint(),disk)
