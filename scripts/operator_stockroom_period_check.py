"""Read-only period reconciliation using the real local API, CSV, disk and CLI."""

import csv
import io
import json
from pathlib import Path
import tempfile

from operator_stockroom_check import append,by_sku,snapshot
from operator_stockroom_trace_check import DEMO,EMPTY,LATE,NEXT,load_demo
from operator_support import cli,http,launched,state

FROM='2026-12-31'
TO='2027-01-04'
PLUS={'sku':'WRAP-B','date':FROM,'kind':'correction','quantity':2,'reference':'WRAP-COUNT-002',
      'note':'Учебные два набора найдены после закрытия партии.'}
METRICS=('opening','received','sold','returned','correctionIn','correctionOut','closing','movementCount')
ORIGINAL={'NOTE-A':(12,0,5,2,0,3,6,3),'WRAP-B':(0,5,0,0,0,0,5,1)}
AFTER={'NOTE-A':(13,0,5,2,0,3,7,3),'WRAP-B':(0,5,0,0,2,0,7,2),'EMPTY-E':(0,0,0,0,0,0,0,0)}


def window(p,v,a=FROM,b=TO,*,sku=None,kind='json',status=200,raw=False):
    body={'revision':v['revision'],'fromDate':a,'toDate':b,'format':kind}
    if sku is not None: body['sku']=sku
    return http(p,'POST','/api/period',body,status=status,raw=raw)


def measures(row): return tuple(row[key] for key in METRICS)


def check(period,expected):
    totals=period['totals']; rows=period['rows']
    assert {row['sku']:measures(row) for row in rows}==expected
    assert measures(totals)==tuple(sum(vec[i] for vec in expected.values()) for i in range(len(METRICS)))
    for r in [*rows,totals]:
        assert r['closing']==r['opening']+r['received']-r['sold']+r['returned']+r['correctionIn']-r['correctionOut']
        assert all(type(r[k]) is int and r[k]>=0 for k in METRICS)


def seed(p):
    v=append(p,state(p),LATE); v=append(p,v,PLUS)
    return http(p,'PUT','/api/products',{'revision':v['revision'],**EMPTY})


def walk(folder):
    db,portable=load_demo(folder)
    with launched(db) as p:
        start=state(p); raw=db.read_bytes(); stamp=db.stat().st_mtime_ns
        original=window(p,start); assert original['period']['fromDate']==FROM and original['period']['toDate']==TO
        check(original['period'],ORIGINAL); assert measures(original['period']['totals'])==(12,5,5,2,0,3,11,4)
        assert db.read_bytes()==raw and db.stat().st_mtime_ns==stamp and state(p)==start
        v=seed(p); old=db.read_bytes(); modified=db.stat().st_mtime_ns
        a=window(p,v); assert a['revision']==v['revision']; check(a['period'],AFTER)
        assert measures(a['period']['totals'])==(13,5,5,2,2,3,14,5)
        scoped=window(p,v,sku='note-a')['period']; assert scoped['sku']=='NOTE-A'; check(scoped,{'NOTE-A':AFTER['NOTE-A']})
        day=window(p,v,FROM,FROM)['period']; assert measures(day['totals'])==(13,5,5,0,2,0,15,3)
        old_dates=window(p,v,'2026-12-25','2026-12-28')['period']; assert measures(old_dates['totals'])==(0,)*8
        empty=window(p,v,sku='EMPTY-E')['period']; check(empty,{'EMPTY-E':(0,)*8})
        assert scoped['totals']['closing']==by_sku(snapshot(p,v,TO),'NOTE-A')['onHand']
        hdr,data=window(p,v,sku='NOTE-A',kind='csv',raw=True)
        assert 'stockroom-period.csv' in hdr.get('Content-Disposition','') and data.startswith(b'\xef\xbb\xbf')
        parsed=list(csv.DictReader(io.StringIO(data.decode('utf-8-sig')))); assert len(parsed)==1 and parsed[0]['sku']=='NOTE-A'
        assert tuple(int(parsed[0][key]) for key in METRICS)==AFTER['NOTE-A']
        assert not any(token in data.decode('utf-8-sig') or token in json.dumps(a,ensure_ascii=False)
                       for token in ('NOTE-SALE-002',LATE['reference'],LATE['note'],PLUS['reference'],PLUS['note']))
        for dates in ((TO,FROM),('2027-02-29','2027-03-01'),('','2027-03-01')): window(p,v,*dates,status=400)
        window(p,v,sku='UNKNOWN',status=400); window(p,v,kind='pdf',status=400)
        assert state(p)==v and db.read_bytes()==old and db.stat().st_mtime_ns==modified and DEMO.read_bytes()==portable

        new=append(p,v,NEXT); retained=db.read_bytes(); stamp=db.stat().st_mtime_ns
        hdr,body=window(p,v,kind='csv',status=409,raw=True)
        assert 'Content-Disposition' not in hdr and json.loads(body)['error']=='stale'
        assert state(p)==new and db.read_bytes()==retained and db.stat().st_mtime_ns==stamp
        assert window(p,new)['period']==a['period']
        assert by_sku(new,'NOTE-A')['onHand']==8 and scoped['totals']['closing']==7
        no_moves=window(p,new,'2027-01-06','2027-01-07')['period']; assert measures(no_moves['totals'])==(15,0,0,0,0,0,15,0)
        _,backup=http(p,'GET','/api/backup',raw=True); assert backup==retained
        export=folder/'Рабочая копия периода.json'; recovery=folder/'Восстановление периода.json'; export.write_bytes(backup)
        cli('restore-backup',export,'--db',recovery,cwd=folder); assert recovery.read_bytes()==backup
        with launched(recovery) as copy: assert state(copy)==new and window(copy,new)['period']==a['period']
        assert DEMO.read_bytes()==portable and db.read_bytes()==retained
    with launched(db) as p: assert state(p)==new and window(p,new)['period']==a['period']
    print('PASS stockroom operator period: exact opening/closing and inclusive inflows/outflows, signed corrections split, aggregate/scoped/empty and carryover parity, private-note-free CSV, stale/refused reads preserve bytes/mtime, restore/restart exact')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-period-') as name:
        folder=Path(name)/'Сверка периода'; folder.mkdir(); walk(folder)
