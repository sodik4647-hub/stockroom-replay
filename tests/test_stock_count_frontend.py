"""Verify explicit physical counts through a real browser on local synthetic stock."""
from time import monotonic
from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness,expect
from test_stock_ledger_http import SKU,SECOND,D2,D3,D4,product,motion


class StockCountFrontend(StockBrowserHarness):
    def setup_stock(self):
        product(self);product(self,SECOND,'Вымышленная фольга')
        motion(self,'receipt',10,D2,'A-ORIGINAL')
        motion(self,'sale',5,D3,'A-SALE')
        motion(self,'receipt',4,D2,'B-ORIGINAL',sku=SECOND)

    def form(self,page,day=D4,count_a='5',count_b='4'):
        q=page.locator
        q('a[href="#count-summary"]').press('Enter')
        expect(q('#count-summary')).to_be_focused()
        q('#count-date').fill(day)
        q('#count-reference').fill('SYNTHETIC-COUNT')
        q('#count-note').fill('Сверка остатков вымышленной мастерской.')
        rows=q('#count-items .count-line')
        rows.first.locator('.count-sku').select_option(SKU)
        rows.first.locator('.count-counted').fill(count_a)
        q('#count-add').press('Enter')
        expect(rows.last.locator('.count-sku')).to_be_focused()
        expect(rows.last.locator(f'option[value="{SKU}"]')).to_have_attribute('disabled','')
        rows.last.locator('.count-sku').select_option(SECOND)
        rows.last.locator('.count-counted').fill(count_b)
        return rows

    def test_preview_equality_no_commit_and_stale_recheck_one_confirmed_adjustment(self):
        self.setup_stock()
        page=self.page();q=page.locator
        rows=self.form(page)
        before=self.app.checkpoint()
        self.request_of(page,'/api/count/preview','POST',q('#count-preview'),keyboard='Enter')
        expect(q('#count-result-title')).to_be_focused()
        expect(q('#count-totals')).to_contain_text('корректировок: 0')
        expect(q('#count-commit')).to_be_disabled()
        self.assertEqual(self.app.checkpoint(),before)

        rows.first.locator('.count-counted').fill('4')
        expect(q('#count-result')).to_be_hidden()
        self.request_of(page,'/api/count/preview','POST',q('#count-preview'),keyboard='Enter')
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-expected')).to_have_text('5')
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text('-1')
        expect(q('#count-commit')).to_be_enabled()
        self.assertEqual(self.app.checkpoint(),before)
        motion(self,'customer_return',1,D4,'INTERFERING-SECOND-TAB')
        remote=self.app.checkpoint()
        self.request_of(page,'/api/count','POST',q('#count-commit'),status=409,keyboard='Enter')
        expect(q('#count-result')).to_be_hidden()
        expect(q('#count-feedback')).to_contain_text('Ввод сохранён')
        expect(q('#count-reference')).to_have_value('SYNTHETIC-COUNT')
        expect(rows.first.locator('.count-counted')).to_have_value('4')
        expect(rows.last.locator('.count-counted')).to_have_value('4')
        self.assertEqual(self.app.checkpoint(),remote)
        self.request_of(page,'/api/count/preview','POST',q('#count-preview'),keyboard='Enter')
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-expected')).to_have_text('6')
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-delta')).to_have_text('-2')
        expect(q('#count-totals')).to_contain_text('совпадает: 1')
        self.assertEqual(self.app.checkpoint(),remote)
        self.request_of(page,'/api/count','POST',q('#count-commit'),keyboard='Enter')
        expect(q('#count-feedback')).to_contain_text('Записано корректировок: 1')
        final=self.state()
        self.assertEqual([(m['reference'],m['quantity']) for m in final['movements'] if m['kind']=='correction'],[('SYNTHETIC-COUNT',-2)])
        self.assertEqual({r['sku']:r['onHand'] for r in final['snapshot']['rows']},{SKU:4,SECOND:4})
        self.fit(page,360)

    def test_backdated_failed_batch_and_delayed_preview_do_not_write_or_reuse_input(self):
        self.setup_stock()
        page=self.page();q=page.locator
        rows=self.form(page,day=D2,count_a='3',count_b='0')
        before=self.app.checkpoint()
        self.request_of(page,'/api/count/preview','POST',q('#count-preview'),status=409,keyboard='Enter')
        expect(q('#count-result')).to_be_hidden()
        expect(q('#count-feedback')).to_contain_text(D3)
        expect(rows.last.locator('.count-counted')).to_have_value('0')
        self.assertEqual(self.app.checkpoint(),before)
        q('#count-date').fill(D4)
        intercepted=[]
        page.route('**/api/count/preview',lambda route:intercepted.append(route),times=1)
        q('#count-preview').press('Enter')
        until=monotonic()+4
        while not intercepted and monotonic()<until:
            page.wait_for_timeout(10)
        self.assertEqual(len(intercepted),1)
        delayed=intercepted[0].fetch()
        self.assertEqual(delayed.status,200)
        rows.first.locator('.count-counted').fill('0')
        expect(q('#count-feedback')).to_contain_text('Ввод изменился')
        expect(q('#count-result')).to_be_hidden()
        self.request_of(page,'/api/count/preview','POST',q('#count-preview'),keyboard='Enter')
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-observed')).to_have_text('0')
        expect(q('#count-totals')).to_contain_text('корректировок: 2')
        from playwright.sync_api import Error as PlaywrightError
        try:
            intercepted[0].fulfill(response=delayed)
        except PlaywrightError:
            pass
        expect(q(f'.count-result-row[data-sku="{SKU}"] .count-observed')).to_have_text('0')
        q('#count-clear').press('Enter')
        expect(q('#count-result')).to_be_hidden()
        expect(q('#count-items .count-line')).to_have_count(1)
        expect(q('#count-date')).to_be_focused()
        self.assertEqual(self.app.checkpoint(),before)
