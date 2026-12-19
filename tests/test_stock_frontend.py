"""Focused app races and file handling with the real local Stockroom server."""

from time import monotonic
from urllib.parse import urlsplit

from test_stock_browser import StockBrowserHarness, expect
from test_stock_ledger_http import SKU,D1,D2,D3


class StockFrontend(StockBrowserHarness):
    def move_form(self,page,ref='FORM-RECEIPT'):
        q=page.locator
        q('#event-open').press('Enter')
        expect(q('#event-sku')).to_be_focused()
        q('#event-sku').select_option(SKU)
        q('#event-kind').select_option('receipt')
        q('#event-date').fill(D2)
        q('#event-quantity').fill('12')
        q('#event-source').fill(ref)
        return q('#event-save')

    def test_completed_event_with_response_lost_does_not_repeat_and_restores_focus(self):
        page=self.page(); q=page.locator
        self.put_sku(page)
        button=self.move_form(page)
        sent=[]
        page.on('request',lambda request:sent.append(request.url) if request.method=='POST'
                and urlsplit(request.url).path=='/api/movements' else None)
        def interrupt_after_normal_write(route):
            snapshot=route.fetch()
            self.assertEqual(snapshot.status,200)
            route.abort()
        page.route('**/api/movements',interrupt_after_normal_write,times=1)
        button.press('Enter')
        expect(q('#event-dialog')).to_be_hidden()
        expect(q('#status-bar')).to_contain_text('Повторно не добавлено')
        expect(q('#event-open')).to_be_focused()
        self.assertEqual(len(sent),1)
        self.assertEqual(self.state()['movements'][0]['reference'],'FORM-RECEIPT')
        self.assertEqual(len(self.state()['movements']),1)
        page.keyboard.press('Enter')
        expect(q('#event-dialog')).to_be_visible()
        expect(q('#event-save')).to_be_enabled()
        page.keyboard.press('Escape')
        expect(q('#event-open')).to_be_focused()
        self.fit(page,360)

    def test_delayed_snapshot_ignored_after_date_changes_and_export_tracks_active_scope(self):
        page=self.page(); q=page.locator
        self.put_sku(page)
        self.event(page,'receipt',9,D2,'FOR-DATE-1')
        self.event(page,'sale',2,D3,'FOR-DATE-2')
        before=self.app.checkpoint()
        late=[]
        page.route('**/api/snapshot',lambda route:late.append(route),times=1)
        q('#replay-date').fill(D2)
        q('#replay-preview').press('Enter')
        expect(q('#replay-feedback')).to_contain_text('без записи')
        expect(q('#snapshot-export')).to_be_disabled()
        the_end=monotonic()+3
        while not late and monotonic()<the_end:
            page.wait_for_timeout(10)
        self.assertEqual(len(late),1)
        real_snapshot=late[0].fetch()
        self.assertEqual(real_snapshot.status,200)
        q('#replay-date').fill(D3)
        expect(q('#replay-feedback')).to_contain_text('Дата изменена')
        expect(q('#snapshot-export')).to_be_disabled()
        from playwright.sync_api import Error as PlaywrightError
        try:
            late[0].fulfill(response=real_snapshot)
        except PlaywrightError:
            pass
        self.request_of(page,'/api/snapshot','POST',q('#replay-preview'),keyboard='Enter')
        expect(q('#replay-snapshot-title')).to_contain_text(D3)
        self.check_onhand(page,7)
        expect(q('#snapshot-export')).to_be_enabled()
        q('#replay-date').fill(D1)
        expect(q('#snapshot-export')).to_be_disabled()
        expect(q('#replay-snapshot-title')).to_contain_text(D3)
        q('#replay-current').press('Enter')
        expect(q('#replay-snapshot-title')).not_to_contain_text(D3)
        expect(q('#snapshot-export')).to_be_enabled()
        self.assertEqual(self.app.checkpoint(),before)

    def test_small_paste_survives_file_choice_then_utf8_preview_remove_and_apply(self):
        page=self.page(); q=page.locator
        self.put_sku(page)
        body=f'sku,date,kind,quantity,reference,note\n{SKU},{D2},receipt,10,FROM-UTF8,тестовый приход\n'
        pasted=body.replace('FROM-UTF8','KEPT-TEXT')
        q('#import-csv').fill(pasted)
        q('#import-file').set_input_files({'name':'other.csv','mimeType':'text/csv','buffer':body.encode('utf-8-sig')})
        expect(q('#import-feedback')).to_contain_text('уже заполнено')
        expect(q('#import-csv')).to_have_value(pasted)
        q('#import-clear').press('Enter')
        q('#import-file').set_input_files({'name':'bad.csv','mimeType':'text/csv','buffer':b'\xff\xfe\x00'})
        expect(q('#import-feedback')).to_contain_text('UTF-8')
        expect(q('#import-csv')).to_have_value('')
        q('#import-file').set_input_files({'name':'приход.csv','mimeType':'text/csv','buffer':body.encode('utf-8-sig')})
        expect(q('#import-csv')).to_have_value(body)
        before=self.app.checkpoint()
        self.request_of(page,'/api/import/preview','POST',q('#import-preview'),keyboard='Enter')
        expect(q('#import-result')).to_contain_text('Новых: 1')
        expect(q('#import-commit')).to_be_enabled()
        q('#import-file').set_input_files({'name':'other.csv','mimeType':'text/csv','buffer':pasted.encode('utf-8')})
        expect(q('#import-feedback')).to_contain_text('уже заполнено')
        expect(q('#import-csv')).to_have_value(body)
        expect(q('#import-commit')).to_be_enabled()
        q('#import-clear').press('Enter')
        expect(q('#import-commit')).to_be_disabled()
        self.assertEqual(self.app.checkpoint(),before)
        q('#import-csv').fill(body)
        self.request_of(page,'/api/import/preview','POST',q('#import-preview'))
        self.request_of(page,'/api/import','POST',q('#import-commit'),keyboard='Enter')
        expect(q('#import-feedback')).to_contain_text('Добавлено: 1')
        self.assertEqual(self.state()['movements'][0]['reference'],'FROM-UTF8')
        self.check_onhand(page,10)

    def test_strict_ascii_sku_before_canonicalization_and_high_threshold_boundary(self):
        page=self.page(); q=page.locator
        q('#sku-open').press('Enter')
        q('#sku-code').fill('ß-1')
        q('#sku-name').fill('Вымышленная позиция')
        q('#sku-threshold').fill('1000000')
        q('#sku-save').press('Enter')
        expect(q('#sku-feedback')).to_contain_text('Латиница')
        expect(q('#sku-code')).to_have_value('ß-1')
        self.assertEqual(self.state()['products'],[])
        q('#sku-code').fill('ss-1')
        self.request_of(page,'/api/products','PUT',q('#sku-save'),keyboard='Enter')
        expect(q('#sku-dialog')).to_be_hidden()
        self.assertEqual(self.state()['products'][0]['sku'],'SS-1')
        self.assertEqual(self.state()['snapshot']['rows'][0]['advisoryQuantity'],1000000)
        expect(q('#stock-list')).to_contain_text('SS-1')

    def test_enter_on_last_and_first_page_moves_focus_only_when_trigger_disables(self):
        samples=[]
        for number in range(1,27):
            sku=f'KEY-{number:03}'
            self.apply('PUT','/api/products',{'sku':sku,'name':f'Позиция {number}','reorderAt':1})
            samples.append(f'{sku},{D2},receipt,10,BATCH-{number},')
        csv='sku,date,kind,quantity,reference,note\n'+'\n'.join(samples)
        preview=self.apply('POST','/api/import/preview',{'csv':csv})
        self.apply('POST','/api/import',{'csv':csv,'confirmation':preview['confirmation']})
        page=self.page();q=page.locator
        snapshot=self.app.checkpoint()
        for name in ('stock','journal'):
            next_button=q(f'#{name}-next');prev_button=q(f'#{name}-prev');label=q(f'#{name}-page')
            next_button.press('Enter')
            expect(next_button).to_be_disabled()
            expect(label).to_have_text('Страница 2 из 2')
            expect(label).to_be_focused()
            prev_button.press('Enter')
            expect(prev_button).to_be_disabled()
            expect(label).to_have_text('Страница 1 из 2')
            expect(label).to_be_focused()
        q('#stock-search').fill('KEY-026')
        expect(q('#stock-search')).to_be_focused()
        self.assertEqual(self.app.checkpoint(),snapshot)
