"""The workshop uses counted pieces, not signed differences, through real UI."""

import argparse
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from operator_stockroom_count_check import DAY,DRAFT,NOTE,REF,project
from operator_stockroom_trace_check import DEMO,NEXT,load_demo
from operator_support import launched,state


def run(folder, executable, screenshots=None):
    from playwright.sync_api import expect,sync_playwright
    db,portable=load_demo(folder)
    with launched(db) as p,sync_playwright() as pw:
        start=state(p); raw=db.read_bytes(); stamp=db.stat().st_mtime_ns
        origin=f'127.0.0.1:{p}'; errors=[]; foreign=[]; sent=[]
        chromium=pw.chromium.launch(executable_path=executable,headless=True,args=[
            '--disable-background-networking','--no-proxy-server',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1'])
        ctx=chromium.new_context(viewport={'width':360,'height':800},locale='ru-RU',
                                  reduced_motion='reduce',service_workers='block')
        def guard(route):
            target=urlsplit(route.request.url)
            if target.netloc!=origin: foreign.append(route.request.url); route.abort()
            else:
                if target.path.startswith('/api/count'): sent.append((target.path,route.request.post_data_json))
                route.continue_()
        ctx.route('**/*',guard)
        def open_tab():
            page=ctx.new_page(); page.on('pageerror',lambda e: errors.append(str(e))); page.set_default_timeout(6500)
            with page.expect_response(lambda r:r.url.endswith('/api/state')): page.goto('http://'+origin+'/')
            return page
        page=open_tab(); q=page.locator; q('#count-summary').click(); expect(q('#count-date')).to_be_visible()
        btn=q('#count-preview'); apply=q('#count-commit'); result=q('#count-result'); lines=q('.count-line.count-editor'); checks=q('#count-list li')
        def fill(draft):
            q('#count-date').fill(draft['date']); q('#count-reference').fill(draft['reference']); q('#count-note').fill(draft['note']);
            for i in range(lines.count(),len(draft['items'])):
                q('#count-add').click(); expect(lines).to_have_count(i+1)
            for i,item in enumerate(draft['items']):
                lines.nth(i).locator('.count-sku').select_option(item['sku']);lines.nth(i).locator('.count-counted').fill(str(item['counted']))
        def propose():
            with page.expect_response(lambda r:r.url.endswith('/api/count/preview')) as response:btn.click()
            return response.value
        fill(DRAFT); expect(apply).to_be_disabled(); assert not sent and db.read_bytes()==raw
        first=propose(); assert first.status==200 and project(first.json())=={'NOTE-A':(6,5,-1,6,5),'WRAP-B':(5,5,0,5,5)}
        expect(result).to_be_visible(); expect(checks).to_have_count(2); expect(apply).to_be_enabled()
        expect(checks.first).to_contain_text('NOTE-A'); expect(checks.first.locator('.count-expected')).to_have_text('6')
        expect(checks.first.locator('.count-observed')).to_have_text('5'); expect(checks.first.locator('.count-delta')).to_have_text(re.compile('^[−-]1$'))
        expect(checks.nth(1)).to_have_attribute('data-changed','false')
        assert state(p)==start and db.read_bytes()==raw and db.stat().st_mtime_ns==stamp

        other=open_tab(); second=other.locator; second('#event-open').click(); expect(second('#event-dialog')).to_be_visible()
        second('#event-sku').select_option(NEXT['sku']);second('#event-kind').select_option(NEXT['kind']);second('#event-date').fill(NEXT['date']);second('#event-quantity').fill(str(NEXT['quantity']));second('#event-source').fill(NEXT['reference']);second('#event-note').fill(NEXT['note'])
        with other.expect_response(lambda r:r.url.endswith('/api/movements')) as moved: second('#event-save').click()
        assert moved.value.status==200; newer=state(p); next_raw=db.read_bytes(); next_stamp=db.stat().st_mtime_ns
        with page.expect_response(lambda r:r.url.endswith('/api/count')) as stale: apply.click()
        assert stale.value.status==409 and stale.value.json()['error']=='stale'
        expect(result).to_be_hidden(); expect(apply).to_be_disabled(); expect(btn).to_be_enabled()
        expect(q('#count-date')).to_have_value(DAY); expect(q('#count-reference')).to_have_value(REF); expect(q('#count-note')).to_have_value(NOTE)
        expect(lines.first.locator('.count-counted')).to_have_value('5'); assert state(p)==newer and db.read_bytes()==next_raw and db.stat().st_mtime_ns==next_stamp
        renewed=propose(); assert renewed.status==200 and project(renewed.json())=={'NOTE-A':(6,5,-1,7,6),'WRAP-B':(5,5,0,5,5)}
        expect(result).to_be_visible(); expect(checks).to_have_count(2); expect(apply).to_be_enabled()
        expect(checks.first).to_contain_text('По всем записям: 7 → 6.'); expect(checks.first.locator('.count-expected')).to_have_text('6')
        if screenshots:
            screenshots.mkdir(parents=True,exist_ok=True)
            result.screenshot(path=str(screenshots/'paper-count-preview-360.png'),animations='disabled')
        with page.expect_response(lambda r:r.url.endswith('/api/count')) as accepted: apply.click()
        assert accepted.value.status==200 and accepted.value.json()['report']=={'total':2,'adjusted':1,'unchanged':1}
        applied=state(p); after=db.read_bytes(); after_stamp=db.stat().st_mtime_ns
        assert applied['movements'][:-1]==newer['movements'] and applied['movements'][-1]['note']==NOTE
        assert applied['movements'][-1]['kind']=='correction' and applied['movements'][-1]['quantity']==-1
        expect(q('#journal-list')).to_contain_text(NOTE); expect(q('#journal-list')).to_contain_text(REF)
        fill(DRAFT); same=propose(); assert same.status==200 and same.json()['preview']['adjusted']==0
        expect(result).to_be_visible(); expect(apply).to_be_disabled()
        fill(DRAFT|{'date':'2026-12-30','reference':'COUNT-HISTORICAL-000','items':[{'sku':'NOTE-A','counted':3},{'sku':'WRAP-B','counted':1}]})
        blocked=propose(); assert blocked.status==409 and blocked.json()['error']=='overdraw'
        expect(result).to_be_hidden(); expect(apply).to_be_disabled(); expect(lines.first.locator('.count-counted')).to_have_value('3')
        assert [entry[1]['revision'] for entry in sent if entry[0]=='/api/count']==[start['revision'],newer['revision']]
        assert state(p)==applied and db.read_bytes()==after and db.stat().st_mtime_ns==after_stamp and DEMO.read_bytes()==portable
        assert not errors and not foreign,(errors,foreign)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        chromium.close()
    print('PASS Chromium 360: physical count preview, stale real tab refresh with inputs kept, explicit one correction with note, equal no-op, atomic impossible dated count, no outside requests or orders')


if __name__=='__main__':
    arg=argparse.ArgumentParser();arg.add_argument('--chromium');arg.add_argument('--screens',type=Path);opts=arg.parse_args()
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-count-ui-') as name:
        folder=Path(name)/'Пересчёт в браузере';folder.mkdir();run(folder,opts.chromium,opts.screens)
