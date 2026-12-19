"""Scope and delayed-delivery guards for the real local period report."""

import csv
import io
from time import monotonic
from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness,expect
from test_stock_ledger_http import SKU,SECOND,D1,D2,D3,D4,D5,product,motion


class StockPeriodFrontend(StockBrowserHarness):
    def seed(self):
        product(self)
        product(self,SECOND,'Фиктивный товар без движений')
        motion(self,'receipt',12,D1,'PRIVATE-A-RECEIPT')
        motion(self,'sale',5,D2,'PRIVATE-A-SALE',note='Вымышленная внутренняя заметка')
        motion(self,'customer_return',2,D3,'PRIVATE-A-RETURN')
        motion(self,'correction',-3,D4,'PRIVATE-A-CORRECTION',note='Синтетическая причина пересчёта')
        motion(self,'receipt',15,D5,'FUTURE-OUTSIDE')

    def select(self,page,sku=SKU,start=D2,end=D4):
        q=page.locator
        q('a[href="#period-summary"]').press('Enter')
        expect(q('#period-summary')).to_be_focused()
        q('#period-from').fill(start);q('#period-to').fill(end);q('#period-sku').select_option(sku)

    def preview(self,page,answer=200):
        self.request_of(page,'/api/period','POST',page.locator('#period-preview'),status=answer,keyboard='Enter')

    def wait_route(self,page,pending):
        limit=monotonic()+4
        while not pending and monotonic()<limit:
            page.wait_for_timeout(10)
        self.assertEqual(len(pending),1)

    def row_value(self,page,sku,metric):
        return page.locator(f'#period-list tr[data-sku="{sku}"] td[data-metric="{metric}"] .period-value')

    def test_user_date_change_cancels_genuine_csv_then_new_scope_export_is_exact(self):
        self.seed();page=self.page();q=page.locator
        self.select(page)
        expect(q('#period-export')).to_be_disabled()
        saved=self.app.checkpoint()
        self.preview(page)
        expect(q('#period-result-title')).to_be_focused()
        expect(self.row_value(page,SKU,'opening')).to_have_text('12')
        expect(self.row_value(page,SKU,'closing')).to_have_text('6')
        expect(q('#period-result')).not_to_contain_text('PRIVATE-A')
        expect(q('#period-result')).not_to_contain_text('внутренняя заметка')
        downloads=[];held=[]
        page.on('download',lambda dl:downloads.append(dl.suggested_filename))
        page.route('**/api/period',lambda route:held.append(route),times=1)
        q('#period-export').press('Enter');self.wait_route(page,held)
        body=held[0].request.post_data_json
        self.assertEqual((body['fromDate'],body['toDate'],body['sku'],body['format']),(D2,D4,SKU,'csv'))
        reply=held[0].fetch()
        self.assertEqual(reply.status,200)
        self.assertIn(b'stockroom-period.csv',reply.headers['content-disposition'].encode())
        q('#period-to').fill(D3)
        expect(q('#period-result')).to_be_hidden()
        expect(q('#period-export')).to_be_disabled()
        self.preview(page)
        expect(self.row_value(page,SKU,'closing')).to_have_text('9')
        from playwright.sync_api import Error as PlaywrightError
        try:held[0].fulfill(response=reply)
        except PlaywrightError:pass
        self.assertEqual(downloads,[])
        with page.expect_download() as downloaded:
            q('#period-export').press('Enter')
        self.assertEqual(downloaded.value.suggested_filename,'stockroom-period.csv')
        contents=downloaded.value.path().read_bytes()
        self.assertTrue(contents.startswith(b'\xef\xbb\xbf'))
        self.assertNotIn(b'PRIVATE-A',contents)
        text=contents.decode('utf-8-sig')
        self.assertNotIn('внутренняя заметка',text)
        rows=list(csv.DictReader(io.StringIO(text,newline='')))
        self.assertEqual([(r['sku'],r['fromDate'],r['toDate'],r['closing']) for r in rows],[(SKU,D2,D3,'9')])
        self.assertEqual(self.app.checkpoint(),saved)
        self.fit(page,360)

    def test_outdated_csv_refresh_cannot_paint_or_clear_later_same_scope_intent(self):
        self.seed();page=self.page();q=page.locator
        self.select(page)
        self.preview(page)
        expect(self.row_value(page,SKU,'closing')).to_have_text('6')
        motion(self,'receipt',1,D4,'SECOND-TAB-RECEIPT')
        current=self.app.checkpoint()
        old_get=[];downloads=[]
        page.route('**/api/state',lambda route:old_get.append(route),times=1)
        page.on('download',lambda dl:downloads.append(dl.suggested_filename))
        self.request_of(page,'/api/period','POST',q('#period-export'),status=409,keyboard='Enter')
        expect(q('#period-result')).to_be_hidden()
        expect(q('#period-feedback')).to_contain_text('Проверяем актуальные данные')
        self.wait_route(page,old_get)
        oldest=old_get[0].fetch();self.assertEqual(oldest.status,200)
        q('#period-sku').select_option(SECOND);q('#period-sku').select_option(SKU)
        self.preview(page,answer=409)
        expect(q('#period-feedback')).to_contain_text('Даты и SKU сохранены')
        expect(q('#period-from')).to_have_value(D2);expect(q('#period-to')).to_have_value(D4)
        expect(q('#period-sku')).to_have_value(SKU)
        self.preview(page)
        expect(self.row_value(page,SKU,'closing')).to_have_text('7')
        from playwright.sync_api import Error as PlaywrightError
        try:old_get[0].fulfill(response=oldest)
        except PlaywrightError:pass
        expect(q('#period-export')).to_be_enabled()
        expect(self.row_value(page,SKU,'closing')).to_have_text('7')
        self.assertEqual(downloads,[])
        self.assertEqual(self.app.checkpoint(),current)
