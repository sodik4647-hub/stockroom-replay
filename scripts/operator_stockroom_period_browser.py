"""Real 360 px period show, approved export and stale-tab recovery."""

import argparse
import csv
import io
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from operator_stockroom_check import by_sku
from operator_stockroom_period_check import AFTER,FROM,METRICS,TO,check,seed
from operator_stockroom_trace_check import DEMO,EMPTY,LATE,NEXT,load_demo
from operator_support import launched,state


def run(folder, executable, screenshots=None):
    from playwright.sync_api import expect,sync_playwright
    db,portable=load_demo(folder)
    with launched(db) as p,sync_playwright() as pw:
        start=seed(p); raw=db.read_bytes(); stamp=db.stat().st_mtime_ns
        origin=f'127.0.0.1:{p}'; errors=[]; foreign=[]; sent=[]; downloads=[]
        chromium=pw.chromium.launch(executable_path=executable,headless=True,args=[
            '--disable-background-networking','--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1'])
        ctx=chromium.new_context(viewport={'width':360,'height':800},locale='ru-RU',
                                  reduced_motion='reduce',service_workers='block',accept_downloads=True)
        def guard(route):
            target=urlsplit(route.request.url)
            if target.netloc!=origin: foreign.append(route.request.url); route.abort()
            else:
                if target.path=='/api/period':sent.append(route.request.post_data_json)
                route.continue_()
        ctx.route('**/*',guard)
        def open_tab():
            view=ctx.new_page(); view.on('pageerror',lambda e: errors.append(str(e))); view.set_default_timeout(6500)
            with view.expect_response(lambda r:r.url.endswith('/api/state')):view.goto('http://'+origin+'/')
            return view
        page=open_tab(); page.on('download',lambda dl:downloads.append(dl.suggested_filename)); q=page.locator
        q('#period-summary').click(); a=q('#period-from'); b=q('#period-to'); sku=q('#period-sku'); preview=q('#period-preview'); export=q('#period-export'); result=q('#period-result'); rows=q('#period-list tr')
        expect(a).to_be_visible(); expect(export).to_be_disabled(); expect(result).to_be_hidden()
        a.fill(FROM);b.fill(TO); assert not sent and db.read_bytes()==raw
        def show():
            with page.expect_response(lambda r:r.url.endswith('/api/period')) as viewed:preview.click()
            assert viewed.value.status==200
            return viewed.value.json()
        all_answer=show(); check(all_answer['period'],AFTER)
        expect(result).to_be_visible();expect(rows).to_have_count(3);expect(export).to_be_enabled()
        note=rows.filter(has_text='NOTE-A');wrap=rows.filter(has_text='WRAP-B')
        def value(row,key,amount):expect(row.locator(f'td[data-metric="{key}"] .period-value')).to_have_text(str(amount))
        value(note,'opening',13);value(note,'sold',5);value(note,'closing',7);value(wrap,'correctionIn',2);value(wrap,'closing',7)
        assert db.read_bytes()==raw and db.stat().st_mtime_ns==stamp and not downloads
        sku.select_option('NOTE-A');expect(result).to_be_hidden();expect(export).to_be_disabled()
        scoped=show()['period'];check(scoped,{'NOTE-A':AFTER['NOTE-A']});expect(rows).to_have_count(1)
        value(note,'correctionOut',3);value(note,'movementCount',3)
        if screenshots:
            screenshots.mkdir(parents=True,exist_ok=True)
            result.screenshot(path=str(screenshots/'paper-period-360.png'),animations='disabled')
        with page.expect_download() as downloaded:export.click()
        assert downloaded.value.suggested_filename=='stockroom-period.csv'
        data=downloaded.value.path().read_bytes();assert data.startswith(b'\xef\xbb\xbf') and LATE['note'] not in data.decode('utf-8-sig')
        records=list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))));assert len(records)==1 and (records[0]['sku'],records[0]['fromDate'],records[0]['toDate'])==('NOTE-A',FROM,TO)
        assert tuple(int(records[0][key]) for key in METRICS)==AFTER['NOTE-A']
        assert sent[-1]=={'revision':start['revision'],'fromDate':FROM,'toDate':TO,'sku':'NOTE-A','format':'csv'}
        assert state(p)==start and db.read_bytes()==raw and db.stat().st_mtime_ns==stamp and downloads==['stockroom-period.csv']

        other=open_tab(); second=other.locator; second('#event-open').click();expect(second('#event-dialog')).to_be_visible()
        second('#event-sku').select_option(NEXT['sku']);second('#event-kind').select_option(NEXT['kind']);second('#event-date').fill(NEXT['date']);second('#event-quantity').fill(str(NEXT['quantity']));second('#event-source').fill(NEXT['reference']);second('#event-note').fill(NEXT['note'])
        with other.expect_response(lambda r:r.url.endswith('/api/movements')) as stock:second('#event-save').click()
        assert stock.value.status==200
        current=state(p); updated=db.read_bytes(); recent=db.stat().st_mtime_ns
        with page.expect_response(lambda r:r.url.endswith('/api/period')) as stale:export.click()
        assert stale.value.status==409 and stale.value.json()['error']=='stale' and 'content-disposition' not in stale.value.headers
        expect(result).to_be_hidden();expect(export).to_be_disabled()
        expect(sku).to_have_value('NOTE-A');expect(a).to_have_value(FROM);expect(b).to_have_value(TO);expect(preview).to_be_enabled()
        fresh=show();assert fresh['revision']==current['revision'] and fresh['period']==scoped and by_sku(current,'NOTE-A')['onHand']==8
        expect(export).to_be_enabled();assert downloads==['stockroom-period.csv']
        sku.select_option(EMPTY['sku']);expect(result).to_be_hidden();expect(export).to_be_disabled()
        zero=show()['period'];check(zero,{EMPTY['sku']:(0,)*8});expect(rows).to_have_count(1)
        for field in METRICS:value(rows.first,field,0)
        assert state(p)==current and db.read_bytes()==updated and db.stat().st_mtime_ns==recent and DEMO.read_bytes()==portable
        assert not errors and not foreign,(errors,foreign)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        chromium.close()
    print('PASS Chromium 360: consistent all/SKU and empty period, visible opening/inflows/outflows, exact selected CSV, stale real-tab download refused with dates and SKU retained, no writes/outside requests')


if __name__=='__main__':
    arg=argparse.ArgumentParser();arg.add_argument('--chromium');arg.add_argument('--screens',type=Path);opts=arg.parse_args()
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-period-ui-') as name:
        folder=Path(name)/'Проверка периода в браузере';folder.mkdir();run(folder,opts.chromium,opts.screens)
