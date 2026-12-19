"""Narrow browser trace: late entry, exact server paging and stale recovery."""

import argparse
from pathlib import Path
import tempfile
from urllib.parse import urlsplit

from operator_stockroom_check import append
from operator_stockroom_trace_check import DEMO,EMPTY,LATE,NEXT,PAGED,load_demo,setup
from operator_support import launched,state


def run(folder, executable, screenshots=None):
    from playwright.sync_api import expect,sync_playwright
    db,portable=load_demo(folder)
    with launched(db) as p,sync_playwright() as pw:
        frozen=setup(p,paged=True); saved=db.read_bytes(); modified=db.stat().st_mtime_ns
        origin=f'127.0.0.1:{p}'; errors=[]; foreign=[]; sent=[]
        chromium=pw.chromium.launch(executable_path=executable,headless=True,args=[
            '--disable-background-networking','--no-proxy-server','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1'])
        ctx=chromium.new_context(viewport={'width':360,'height':800},locale='ru-RU',
                                 reduced_motion='reduce',service_workers='block')
        def guard(route):
            target=urlsplit(route.request.url)
            if target.netloc!=origin: foreign.append(route.request.url); route.abort()
            else:
                if target.path=='/api/trace': sent.append(route.request.post_data_json)
                route.continue_()
        ctx.route('**/*',guard); page=ctx.new_page(); page.on('pageerror',lambda e: errors.append(str(e))); page.set_default_timeout(6500)
        with page.expect_response(lambda r:r.url.endswith('/api/state')): page.goto('http://'+origin+'/')
        q=page.locator; q('#trace-summary').click(); selector=q('#trace-sku'); date=q('#trace-date'); preview=q('#trace-preview'); result=q('#trace-result'); rows=q('#trace-list li')
        expect(selector).to_be_visible(); expect(result).to_be_hidden()
        selector.select_option('NOTE-A'); date.fill('2027-01-02'); assert not sent and db.read_bytes()==saved
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as response: preview.click()
        answer=response.value.json()['trace']; assert answer['onHand']==10 and answer['total']==4 and [v['sequence'] for v in answer['rows']]==[6,1,2,4]
        expect(result).to_be_visible(); expect(q('#trace-balance')).to_have_text('10')
        expect(rows).to_have_count(4); expect(rows.first).to_contain_text(LATE['reference']); expect(rows.nth(2)).to_contain_text('NOTE-SALE-002')
        expect(rows.first.locator('.trace-before')).to_have_text('0'); expect(rows.first.locator('.trace-after')).to_have_text('1')
        expect(rows.nth(2).locator('.trace-before')).to_have_text('13'); expect(rows.nth(2).locator('.trace-after')).to_have_text('8')
        assert db.read_bytes()==saved and db.stat().st_mtime_ns==modified and state(p)==frozen
        if screenshots:
            screenshots.mkdir(parents=True,exist_ok=True)
            result.screenshot(path=str(screenshots/'paper-trace-360.png'),animations='disabled')

        selector.select_option(EMPTY['sku']); expect(result).to_be_hidden()
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as empty: preview.click()
        assert empty.value.json()['trace']['total']==0 and not empty.value.json()['trace']['rows']
        expect(q('#trace-empty')).to_be_visible(); expect(q('#trace-balance')).to_have_text('0')
        selector.select_option(PAGED['sku']); expect(result).to_be_hidden()
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as front: preview.click()
        assert len(front.value.json()['trace']['rows'])==25 and front.value.json()['trace']['onHand']==10
        expect(rows).to_have_count(25); expect(q('#trace-next')).to_be_enabled()
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as older: q('#trace-next').click()
        t=older.value.json()['trace']; assert sent[-1]['offset']==25 and (t['rows'][0]['before'],t['rows'][0]['after'])==(10,11)
        expect(rows).to_have_count(2); expect(rows.first).to_contain_text('PAGE-25')
        expect(rows.first.locator('.trace-before')).to_have_text('10'); expect(rows.first.locator('.trace-after')).to_have_text('11')
        expect(q('#trace-balance')).to_have_text('10')
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as back: q('#trace-prev').click()
        assert back.value.json()['trace']['offset']==0
        expect(rows).to_have_count(25); assert db.read_bytes()==saved and db.stat().st_mtime_ns==modified

        current=append(p,frozen,NEXT); newer=db.read_bytes(); newest_mtime=db.stat().st_mtime_ns
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as stale: q('#trace-next').click()
        assert stale.value.status==409 and stale.value.json()['error']=='stale'
        expect(result).to_be_hidden(); expect(selector).to_have_value(PAGED['sku']); expect(date).to_have_value('2027-01-02')
        expect(preview).to_be_enabled()
        with page.expect_response(lambda r:r.url.endswith('/api/trace')) as fresh: preview.click()
        assert fresh.value.json()['revision']==current['revision'] and fresh.value.json()['trace']['offset']==0
        expect(rows).to_have_count(25); expect(q('#trace-balance')).to_have_text('10')
        assert db.read_bytes()==newer and db.stat().st_mtime_ns==newest_mtime and state(p)==current
        assert DEMO.read_bytes()==portable and not errors and not foreign,(errors,foreign)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        chromium.close()
    print('PASS Chromium 360: late receipt appears early, genuine 25+2 server pagination preserves opening, known empty SKU, stale page invalidates view and explicit refresh works, no stock writes or outside requests')


if __name__=='__main__':
    arg=argparse.ArgumentParser(); arg.add_argument('--chromium'); arg.add_argument('--screens',type=Path); opts=arg.parse_args()
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-trace-ui-') as name:
        folder=Path(name)/'Сверка цепочки в браузере'; folder.mkdir(); run(folder,opts.chromium,opts.screens)
