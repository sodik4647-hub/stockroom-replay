"""Read-only Stockroom trace, with genuine loopback and delayed browser delivery."""
from time import monotonic
from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness,expect
from test_stock_ledger_http import SKU,SECOND,D1,D2,D3,product,motion


class StockTraceFrontend(StockBrowserHarness):
    def seed(self):
        product(self);product(self,SECOND,'Другая синтетическая позиция')
        moves=[f'{SKU},{D2},receipt,2,A-{part:02},Учебный приход' for part in range(30)]
        moves.extend([f'{SKU},{D3},sale,7,AFTER-CUTOFF,Позже даты',
                      f'{SECOND},{D1},receipt,99,B-OTHER,Другая позиция',
                      f'{SKU},{D1},receipt,1,LATE-EARLIEST,Самая ранняя дата'])
        csv='sku,date,kind,quantity,reference,note\n'+'\n'.join(moves)
        plan=self.apply('POST','/api/import/preview',{'csv':csv})
        self.apply('POST','/api/import',{'csv':csv,'confirmation':plan['confirmation']})

    def reveal(self,page):
        page.locator('a[href="#trace-summary"]').press('Enter')
        expect(page.locator('#trace-sku')).to_be_visible()
        expect(page.locator('#trace-summary')).to_be_focused()

    def test_late_receipt_explicit_trace_preserves_running_balance_and_keyboard_paging(self):
        self.seed()
        page=self.page();q=page.locator
        self.reveal(page)
        expect(q('#trace-preview')).to_be_disabled()
        q('#trace-sku').select_option(SKU);q('#trace-date').fill(D2)
        expect(q('#trace-date-note')).to_contain_text(D2)
        saved=self.app.checkpoint()
        self.request_of(page,'/api/trace','POST',q('#trace-preview'),keyboard='Enter')
        expect(q('#trace-result-title')).to_be_focused()
        expect(q('#trace-balance')).to_have_text('61')
        expect(q('#trace-count')).to_contain_text('Движений: 31')
        expect(q('#trace-list > li')).to_have_count(25)
        first=q('#trace-list > li').first
        expect(first.locator('time')).to_have_text(D1)
        expect(first.locator('.trace-reference')).to_contain_text('LATE-EARLIEST')
        expect(first.locator('.trace-before')).to_have_text('0')
        expect(first.locator('.trace-after')).to_have_text('1')
        expect(q('#trace-list')).not_to_contain_text('B-OTHER')
        self.request_of(page,'/api/trace','POST',q('#trace-next'),keyboard='Enter')
        expect(q('#trace-page')).to_have_text('Страница 2 из 2')
        expect(q('#trace-page')).to_be_focused()
        expect(q('#trace-list > li')).to_have_count(6)
        expect(first.locator('.trace-before')).to_have_text('49')
        expect(first.locator('.trace-after')).to_have_text('51')
        expect(q('#trace-list')).not_to_contain_text('AFTER-CUTOFF')
        self.assertEqual(self.app.checkpoint(),saved)

        motion(self,'receipt',3,D2,'SECOND-TAB-NEW-RECEIPT')
        after=self.app.checkpoint()
        self.request_of(page,'/api/trace','POST',q('#trace-prev'),status=409,keyboard='Enter')
        expect(q('#trace-result')).to_be_hidden()
        expect(q('#trace-feedback')).to_contain_text('Код и дата сохранены')
        expect(q('#trace-sku')).to_have_value(SKU)
        expect(q('#trace-date')).to_have_value(D2)
        expect(q('#trace-preview')).to_be_focused()
        self.request_of(page,'/api/trace','POST',q('#trace-preview'),keyboard='Enter')
        expect(q('#trace-page')).to_have_text('Страница 1 из 2')
        expect(q('#trace-count')).to_contain_text('Движений: 32')
        expect(q('#trace-balance')).to_have_text('64')
        q('#trace-clear').press('Enter')
        expect(q('#trace-result')).to_be_hidden()
        expect(q('#trace-sku')).to_have_value('')
        expect(q('#trace-date')).to_have_value('')
        expect(q('#trace-sku')).to_be_focused()
        self.assertEqual(self.app.checkpoint(),after)
        self.fit(page,360)

    def test_delayed_valid_trace_discarded_on_sku_change_never_shows_wrong_rows(self):
        self.seed()
        page=self.page();q=page.locator
        self.reveal(page)
        q('#trace-sku').select_option(SKU)
        q('#trace-date').fill(D2)
        requests=[]
        page.route('**/api/trace',lambda route:requests.append(route),times=1)
        q('#trace-preview').press('Enter')
        until=monotonic()+4
        while not requests and monotonic()<until:
            page.wait_for_timeout(10)
        self.assertEqual(len(requests),1)
        response=requests[0].fetch()
        self.assertEqual(response.status,200)
        self.assertEqual(response.json()['trace']['sku'],SKU)
        expect(q('#trace-feedback')).to_contain_text('без записи')
        q('#trace-sku').select_option(SECOND)
        expect(q('#trace-result')).to_be_hidden()
        expect(q('#trace-feedback')).to_contain_text('Выбор изменился')
        self.request_of(page,'/api/trace','POST',q('#trace-preview'),keyboard='Enter')
        expect(q('#trace-balance')).to_have_text('99')
        expect(q('#trace-result-title')).to_contain_text(SECOND)
        expect(q('#trace-list')).to_contain_text('B-OTHER')
        from playwright.sync_api import Error as PlaywrightError
        try:
            requests[0].fulfill(response=response)
        except PlaywrightError:
            pass
        expect(q('#trace-list')).not_to_contain_text('LATE-EARLIEST')
        expect(q('#trace-balance')).to_have_text('99')
        self.assertEqual(len(self.state()['movements']),33)
