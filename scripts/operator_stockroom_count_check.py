"""Operator physical count: compare observations without rewriting the ledger."""

import json
from pathlib import Path
import tempfile

from operator_stockroom_check import append,by_sku,review,snapshot
from operator_stockroom_trace_check import DEMO,NEXT,load_demo,trace
from operator_support import cli,fixture,http,launched,state

DAY='2027-01-04'
REF='COUNT-WORKSHOP-007'
NOTE='Пересчёт полки: нашли пять целых блокнотов, упаковка совпала.'
DRAFT={'date':DAY,'reference':REF,'note':NOTE,'items':[{'sku':'NOTE-A','counted':5},{'sku':'WRAP-B','counted':5}]}


def preview(p,v,draft=DRAFT,*,status=200):
    return http(p,'POST','/api/count/preview',{'revision':v['revision'],**draft},status=status)


def commit(p,v,draft,token,*,status=200):
    return http(p,'POST','/api/count',{'revision':v['revision'],**draft,'confirmation':token},status=status)


def project(answer):
    rows=answer['preview']['rows']; return {row['sku']:(row['expected'],row['counted'],row['delta'],row['currentBefore'],row['currentAfter']) for row in rows}


def walk(folder):
    db,portable=load_demo(folder)
    with launched(db) as p:
        v=state(p); raw=db.read_bytes(); stamp=db.stat().st_mtime_ns
        attempted_past=DRAFT|{'date':'2026-12-30','reference':'COUNT-WORKSHOP-HISTORICAL','items':[{'sku':'NOTE-A','counted':3},{'sku':'WRAP-B','counted':1}]}
        assert preview(p,v,attempted_past,status=409)['error']=='overdraw'
        conflict=DRAFT|{'reference':'note-count-004'}
        assert preview(p,v,conflict,status=409)['error']=='duplicate-conflict'
        for invalid in (DRAFT|{'note':''},DRAFT|{'items':[{'sku':'NOTE-A','counted':5},{'sku':'note-a','counted':4}]},
                        DRAFT|{'items':[{'sku':'NOTE-A','counted':True}]}):
            assert preview(p,v,invalid,status=400)['error']=='invalid'
        original=preview(p,v); meta=original['preview']
        assert (meta['date'],meta['reference'],meta['total'],meta['adjusted'],meta['unchanged'])==(DAY,REF,2,1,1)
        assert project(original)=={'NOTE-A':(6,5,-1,6,5),'WRAP-B':(5,5,0,5,5)}
        off=commit(p,v,DRAFT|{'note':'Другая причина для проверки токена.'},original['confirmation'],status=409)
        assert off['error']=='preview-required'
        csv_token=review(p,v,fixture('paper-movements'))['confirmation']
        assert commit(p,v,DRAFT,csv_token,status=409)['error']=='preview-required'
        assert state(p)==v and db.read_bytes()==raw and db.stat().st_mtime_ns==stamp and DEMO.read_bytes()==portable

        now=append(p,v,NEXT); updated=db.read_bytes(); updated_stamp=db.stat().st_mtime_ns
        assert commit(p,v,DRAFT,original['confirmation'],status=409)['error']=='stale'
        assert state(p)==now and db.read_bytes()==updated and db.stat().st_mtime_ns==updated_stamp
        current_preview=preview(p,now)
        assert project(current_preview)=={'NOTE-A':(6,5,-1,7,6),'WRAP-B':(5,5,0,5,5)}
        assert state(p)==now and db.read_bytes()==updated and db.stat().st_mtime_ns==updated_stamp
        agreed=commit(p,now,DRAFT,current_preview['confirmation']); report=agreed.pop('report')
        assert report=={'total':2,'adjusted':1,'unchanged':1} and agreed['revision']==now['revision']+1
        assert agreed['movements'][:-1]==now['movements'] and agreed['products']==now['products']
        correction=agreed['movements'][-1]; assert {key:correction[key] for key in ('sku','date','kind','quantity','reference','note','sequence')}=={
            'sku':'NOTE-A','date':DAY,'kind':'correction','quantity':-1,'reference':REF,'note':NOTE,'sequence':7}
        latest=state(p); assert latest==agreed and by_sku(snapshot(p,latest,DAY),'NOTE-A')['onHand']==5
        assert by_sku(snapshot(p,latest,'2027-01-02'),'NOTE-A')['onHand']==9 and by_sku(latest,'NOTE-A')['onHand']==6
        t=trace(p,latest)['trace']['rows']; assert t[-2]['id']==correction['id'] and t[-2]['before']==6 and t[-2]['after']==5 and t[-2]['note']==NOTE and t[-1]['reference']==NEXT['reference']
        assert not any(m['sku']=='WRAP-B' and m['reference']==REF for m in latest['movements'])
        after=db.read_bytes(); after_stamp=db.stat().st_mtime_ns
        repeated=preview(p,latest); assert repeated['preview']['adjusted']==0 and repeated['preview']['unchanged']==2
        noop=commit(p,latest,DRAFT,repeated['confirmation']); assert noop.pop('report')=={'total':2,'adjusted':0,'unchanged':2}
        assert noop==latest and state(p)==latest and db.read_bytes()==after and db.stat().st_mtime_ns==after_stamp
        assert set(latest)=={'schema','revision','products','movements','snapshot'} and latest['schema']==1
        _,backup=http(p,'GET','/api/backup',raw=True); assert backup==after
        exported=folder/'Снимок пересчёта.json'; restored=folder/'Копия пересчёта.json';exported.write_bytes(backup)
        inspected=json.loads(cli('inspect-backup',exported,cwd=folder)); assert inspected['movementCount']==7 and inspected['schema']==1
        cli('restore-backup',exported,'--db',restored,cwd=folder); assert restored.read_bytes()==backup
        with launched(restored) as copied: assert state(copied)==latest and trace(copied,latest)['trace']['rows']==t
        assert DEMO.read_bytes()==portable and state(p)==latest and db.read_bytes()==after
    print('PASS stockroom operator count: read-only dated estimate, equal count no event, stale preview rechecks later receipt, explicit one correction with reason, atomic backdate/conflict, backup/restart exact; no purchase records')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-count-') as name:
        folder=Path(name)/'Фактический пересчёт'; folder.mkdir(); walk(folder)
