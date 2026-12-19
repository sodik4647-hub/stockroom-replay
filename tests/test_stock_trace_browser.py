"""Real Chromium V2 history, paging and independent local timing regressions."""

from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness, expect
from test_stock_import_http import data, row
from test_stock_ledger_http import D1, D2, D3, D4, SECOND, SKU, motion, product
from test_stock_trace_http import BEFORE, NEVER, cross_year

TRACE="/api/trace"


def import_28(case):
    raw=data([row("receipt",1,D2,f"PAGE-{n:02}") for n in range(1,29)])
    preview=case.apply("POST","/api/import/preview",{"csv":raw})
    result=case.apply("POST","/api/import",{"csv":raw,"confirmation":preview["confirmation"]})
    assert result["report"]["added"]==28,result
    return result


def hold_one_loopback_response(page,path):
    """Capture a real response before delivery, even if the app later aborts it."""
    page.evaluate("""path => {
      const original=window.fetch.bind(window);
      window.srHeld={seen:false,released:false,outcome:null};
      let first=true;
      window.fetch=(target,options={})=>{
        if (!first||new URL(target,location.href).pathname!==path) return original(target,options);
        first=false;
        const {signal,...transport}=options;
        return original(target,transport).then(async response=>{
          const body=await response.text();
          window.srHeld.seen=true;
          window.srHeld.status=response.status;
          document.documentElement.dataset.srHeldStatus=String(response.status);
          return new Promise(resolve=>{
            window.srHeld.release=()=>{
              window.srHeld.outcome=signal?.aborted??false;
              window.srHeld.released=true;
              resolve(new Response(body,{status:response.status,headers:response.headers}));
            };
          });
        });
      };
    }""",path)


def release(page):
    page.evaluate("""() => {
      window.srHeld.release();
      return new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    }""")


class StockTraceBrowser(StockBrowserHarness):
    @staticmethod
    def panel(page):
        q=page.locator
        q('a[href="#trace-summary"]').press("Enter")
        expect(q("#trace-sku")).to_be_visible()
        return q

    def trace(self,page,control="#trace-preview",status=200,keyboard=None):
        with page.expect_response(lambda r:urlsplit(r.url).path==TRACE and r.request.method=="POST") as turn:
            if keyboard:
                page.locator(control).press(keyboard)
            else:
                page.locator(control).click()
        reply=turn.value
        self.assertEqual(reply.status,status)
        return reply.request.post_data_json,reply.json()

    def test_mobile_keyboard_chronology_two_skus_and_empty_date_without_writes(self):
        original=cross_year(self); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page); posted=[]
        page.on("request",lambda r: posted.append(r.post_data_json) if urlsplit(r.url).path==TRACE else None)
        expect(q("#trace-preview")).to_be_disabled()
        q("#trace-sku").select_option(SKU); q("#trace-date").fill(D4)
        self.assertEqual(posted,[])
        input_body,result=self.trace(page,keyboard="Enter")
        self.assertEqual(input_body,{"revision":original["revision"],"sku":SKU,"date":D4,"offset":0,"limit":25})
        rows=q("#trace-list .trace-row")
        expect(rows).to_have_count(5); expect(q("#trace-balance")).to_have_text("9")
        expect(q("#trace-result-title")).to_be_focused()
        self.assertEqual(rows.locator("time").all_text_contents(),[D1,D2,D3,D3,D4])
        self.assertEqual(rows.locator(".trace-before").all_text_contents(),["0","1","13","8","7"])
        self.assertEqual(rows.locator(".trace-after").all_text_contents(),["1","13","8","7","9"])
        self.assertEqual(rows.locator(".trace-delta").all_text_contents(),["+1","+12","-5","-1","+2"])
        self.assertEqual([r["reference"] for r in result["trace"]["rows"]],["LATE-DEC","R-DEC","S-JAN","LATE-SAME-DAY","U-JAN"])
        expect(q("#trace-list")).not_to_contain_text("OTHER-SKU")
        expect(q("#trace-list")).not_to_contain_text("Заметка другого товара")
        self.picture(page,"stockroom-v2-trace-mobile.png")
        q("#trace-sku").select_option(SECOND)
        expect(q("#trace-result")).to_be_hidden()
        self.assertEqual(len(posted),1)
        self.trace(page)
        expect(rows).to_have_count(1); expect(q("#trace-balance")).to_have_text("34")
        expect(rows.first).to_contain_text("OTHER-SKU")
        q("#trace-date").fill(BEFORE); self.trace(page)
        expect(q("#trace-empty")).to_be_visible(); expect(q("#trace-balance")).to_have_text("0")
        q("#trace-clear").press("Enter")
        expect(q("#trace-sku")).to_be_focused()
        expect(q("#trace-sku")).to_have_value(""); expect(q("#trace-date")).to_have_value("")
        expect(q("#trace-result")).to_be_hidden()
        self.assertEqual(len(posted),3)
        self.assertEqual(self.state(),original)
        self.assertEqual(self.app.checkpoint(),disk)
        self.fit(page)

    def test_paging_carries_first_page_and_stale_second_operator_requires_refresh(self):
        product(self); current=import_28(self); disk=self.app.checkpoint()
        page=self.page(1366); q=self.panel(page); posted=[]
        page.on("request",lambda r:posted.append(r.post_data_json) if urlsplit(r.url).path==TRACE else None)
        q("#trace-sku").select_option(SKU); q("#trace-date").fill(D2)
        self.trace(page,keyboard="Enter")
        rows=q("#trace-list .trace-row")
        expect(rows).to_have_count(25); expect(rows.last.locator(".trace-after")).to_have_text("25")
        first,second_page=self.trace(page,"#trace-next",keyboard="Enter")
        self.assertEqual(first["offset"],25); self.assertEqual(second_page["trace"]["total"],28)
        expect(rows).to_have_count(3)
        expect(rows.first.locator(".trace-before")).to_have_text("25")
        expect(rows.first.locator(".trace-after")).to_have_text("26")
        expect(q("#trace-page")).to_have_text("Страница 2 из 2")
        expect(q("#trace-page")).to_be_focused(); expect(q("#trace-next")).to_be_disabled()
        self.assertEqual(self.app.checkpoint(),disk)
        # Use the real independent browser context for the late receipt.
        other=self.page(1366); self.event(other,"receipt",5,D1,"SEPARATE-OPERATOR")
        changed=self.state(); new_disk=self.app.checkpoint()
        self.assertEqual(changed["revision"],current["revision"]+1)
        body,error=self.trace(page,"#trace-prev",status=409,keyboard="Enter")
        self.assertEqual((body["revision"],body["offset"],error["error"]),(current["revision"],0,"stale"))
        expect(q("#trace-feedback")).to_contain_text("покажите историю заново")
        expect(q("#trace-result")).to_be_hidden()
        expect(q("#trace-sku")).to_have_value(SKU); expect(q("#trace-date")).to_have_value(D2)
        expect(q("#trace-preview")).to_be_focused()
        self.assertEqual(len(posted),3)
        fresh,_=self.trace(page,keyboard="Enter")
        self.assertEqual((fresh["offset"],fresh["revision"]),(0,changed["revision"]))
        expect(rows.first.locator(".trace-after")).to_have_text("5")
        expect(q("#trace-balance")).to_have_text("33")
        self.assertEqual(self.app.checkpoint(),new_disk)
        self.assertEqual(self.state(),changed)
        self.fit(page,1366)

    def test_deselected_late_ok_response_cannot_replace_empty_current_selection(self):
        original=cross_year(self); disk=self.app.checkpoint()
        page=self.page(); q=self.panel(page)
        q("#trace-sku").select_option(SKU); hold_one_loopback_response(page,TRACE)
        q("#trace-preview").click()
        expect(q("html")).to_have_attribute("data-sr-held-status","200")
        expect(q("#trace-preview")).to_be_disabled(); expect(q("#trace-result")).to_be_hidden()
        q("#trace-sku").select_option(NEVER)
        self.trace(page)
        expect(q("#trace-result-title")).to_contain_text(NEVER)
        expect(q("#trace-empty")).to_be_visible()
        release(page)
        self.assertEqual(page.evaluate("window.srHeld.outcome"),True)
        expect(q("#trace-result-title")).to_contain_text(NEVER)
        expect(q("#trace-list .trace-row")).to_have_count(0)
        self.assertEqual(self.app.checkpoint(),disk)
        self.assertEqual(self.state(),original)

    def test_old_conflict_refresh_cannot_clear_a_new_trace_of_the_same_sku_and_date(self):
        original=cross_year(self)
        page=self.page(); q=self.panel(page)
        q("#trace-sku").select_option(SKU); q("#trace-date").fill(D4)
        self.trace(page)
        changed=motion(self,"receipt",5,D1,"EXTERNAL-CHANGE"); disk=self.app.checkpoint()
        self.assertEqual(changed["revision"],original["revision"]+1)
        hold_one_loopback_response(page,"/api/state")
        self.trace(page,status=409)
        expect(q("html")).to_have_attribute("data-sr-held-status","200")
        # Edit away and back while the first failed request's GET is in flight.
        q("#trace-sku").select_option(SECOND); q("#trace-sku").select_option(SKU)
        self.trace(page,status=409)
        expect(q("#trace-feedback")).to_contain_text("покажите историю заново")
        expect(q("#trace-preview")).to_be_enabled()
        body,_=self.trace(page)
        self.assertEqual(body["revision"],changed["revision"])
        expect(q("#trace-balance")).to_have_text("14")
        release(page)
        expect(q("#trace-result")).to_be_visible()
        expect(q("#trace-balance")).to_have_text("14")
        self.assertEqual(self.app.checkpoint(),disk)
        self.assertEqual(self.state(),changed)
