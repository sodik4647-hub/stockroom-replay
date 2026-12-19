"""A 360 px workshop walkthrough against the real loopback Stockroom UI."""

import argparse
import csv
import io
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from operator_stockroom_check import PAPER,by_sku,movements
from operator_support import ROOT,launched,state


def run(folder, executable, screenshots=None):
    from playwright.sync_api import expect,sync_playwright
    db=folder/'Склад через браузер.json'
    with launched(db) as p,sync_playwright() as pw:
        origin=f'127.0.0.1:{p}'; errors=[]; foreign=[]
        chromium=pw.chromium.launch(executable_path=executable,headless=True,args=[
            '--disable-background-networking','--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1'])
        ctx=chromium.new_context(viewport={'width':360,'height':800},locale='ru-RU',
                                 reduced_motion='reduce',service_workers='block',accept_downloads=True)
        def guard(route):
            target=urlsplit(route.request.url)
            if target.netloc!=origin: foreign.append(route.request.url); route.abort()
            else: route.continue_()
        ctx.route('**/*',guard); page=ctx.new_page(); page.on('pageerror',lambda e: errors.append(str(e))); page.set_default_timeout(6500)
        with page.expect_response(lambda r:r.url.endswith('/api/state')): page.goto('http://'+origin+'/')
        q=page.locator
        for article in PAPER:
            q('#sku-open').click(); expect(q('#sku-dialog')).to_be_visible()
            q('#sku-code').fill(article['sku']); q('#sku-name').fill(article['name']); q('#sku-threshold').fill(str(article['reorderAt']))
            with page.expect_response(lambda r:r.url.endswith('/api/products') and r.request.method=='PUT') as saved: q('#sku-save').click()
            assert saved.value.status==200
            expect(q('#sku-dialog')).to_be_hidden()
        expect(q('#stock-list tr')).to_have_count(2)
        for movement,expected in zip(movements(),[12,7,5,9,6]):
            q('#event-open').click(); expect(q('#event-dialog')).to_be_visible()
            q('#event-sku').select_option(movement['sku']); q('#event-kind').select_option(movement['kind']); q('#event-date').fill(movement['date'])
            q('#event-quantity').fill(str(movement['quantity'])); q('#event-source').fill(movement['reference']); q('#event-note').fill(movement['note'])
            with page.expect_response(lambda r:r.url.endswith('/api/movements') and r.request.method=='POST') as applied: q('#event-save').click()
            assert applied.value.status==200 and by_sku(applied.value.json(),movement['sku'])['onHand']==expected
            expect(q('#event-dialog')).to_be_hidden()
        exact=state(p); raw=db.read_bytes(); assert exact['revision']==7 and len(exact['movements'])==5
        expect(q('#journal-list li')).to_have_count(5)
        expect(q('#journal-list')).to_contain_text('NOTE-SALE-002'); expect(q('#journal-list')).to_contain_text('NOTE-COUNT-004')

        for day,amount in [('2026-12-31',7),('2027-01-02',9),('2026-12-31',7)]:
            q('#replay-date').fill(day)
            with page.expect_response(lambda r:r.url.endswith('/api/snapshot') and r.request.post_data_json.get('format','json')=='json') as viewed: q('#replay-preview').click()
            assert viewed.value.status==200 and viewed.value.json()['snapshot']['date']==day and by_sku(viewed.value.json(),'NOTE-A')['onHand']==amount
            expect(q('#stock-list tr[data-sku="NOTE-A"] .stock-quantity')).to_have_text(str(amount))
        q('#stock-filter').select_option('reorder'); expect(q('#stock-list tr')).to_have_count(1)
        expect(q('#stock-list')).to_contain_text('NOTE-A'); expect(q('#stock-list')).not_to_contain_text('WRAP-B')
        with page.expect_download() as downloaded: q('#snapshot-export').click()
        snap=list(csv.DictReader(io.StringIO(downloaded.value.path().read_text(encoding='utf-8-sig'))))
        assert downloaded.value.suggested_filename=='stockroom-snapshot.csv' and {r['sku']:r['onHand'] for r in snap}=={'NOTE-A':'7','WRAP-B':'5'}
        q('#stock-filter').select_option(''); q('#replay-current').click()
        expect(q('#stock-list tr[data-sku="NOTE-A"] .stock-quantity')).to_have_text('6')
        assert state(p)==exact and db.read_bytes()==raw

        q('#import-file').set_input_files(ROOT/'examples'/'paper-movements.csv')
        with page.expect_response(lambda r:r.url.endswith('/api/import/preview')) as duplicates: q('#import-preview').click()
        assert duplicates.value.status==200 and duplicates.value.json()['preview']['duplicates']==5
        expect(q('#import-result')).to_be_visible(); assert state(p)==exact and db.read_bytes()==raw
        if q('#import-commit').is_enabled():
            with page.expect_response(lambda r:r.url.endswith('/api/import')) as repeated: q('#import-commit').click()
            assert repeated.value.status==200 and repeated.value.json()['report']['added']==0
            assert state(p)==exact and db.read_bytes()==raw
        q('#import-clear').click()
        q('#import-file').set_input_files(ROOT/'examples'/'paper-movements-conflict.csv')
        with page.expect_response(lambda r:r.url.endswith('/api/import/preview')) as blocked: q('#import-preview').click()
        assert blocked.value.status==409 and blocked.value.json()['error']=='duplicate-conflict'
        expect(q('#import-commit')).to_be_disabled(); assert state(p)==exact and db.read_bytes()==raw
        with page.expect_download() as downloaded: q('#backup-download').click()
        assert downloaded.value.suggested_filename=='stockroom-workspace.json' and downloaded.value.path().read_bytes()==raw
        assert state(p)==exact and db.read_bytes()==raw and not foreign and not errors,(foreign,errors)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        if screenshots:
            screenshots.mkdir(parents=True,exist_ok=True)
            q('#stock-panel').screenshot(path=str(screenshots/'paper-stock-360.png'),animations='disabled')
            q('#journal-panel').screenshot(path=str(screenshots/'paper-journal-360.png'),animations='disabled')
        chromium.close()
    print('PASS Chromium 360: five manual movements, historical views and advisory filter, complete selected-date CSV, duplicate versus conflict, exact backup download, no outside requests')


if __name__=='__main__':
    arg=argparse.ArgumentParser(); arg.add_argument('--chromium'); arg.add_argument('--screens',type=Path); opts=arg.parse_args()
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-ui-') as name:
        folder=Path(name)/'Учебный склад'; folder.mkdir(); run(folder,opts.chromium,opts.screens)
