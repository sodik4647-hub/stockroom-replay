"""Read-only date trace through actual HTTP and a restored portable workbook."""

import json
from pathlib import Path
import tempfile

from operator_stockroom_check import append,by_sku,snapshot
from operator_support import ROOT,cli,http,launched,state

DEMO=ROOT/'examples'/'paper-workshop-demo-backup.json'
LATE={'sku':'NOTE-A','date':'2026-12-29','kind':'receipt','quantity':1,
      'reference':'NOTE-LATE-005','note':'Поставка внесена позже по старой накладной.'}
NEXT={'sku':'NOTE-A','date':'2027-01-05','kind':'receipt','quantity':1,
      'reference':'NOTE-NEXT-006','note':'Новый приход для проверки устаревшей ревизии.'}
EMPTY={'sku':'EMPTY-E','name':'Позиция без движений','reorderAt':0}
PAGED={'sku':'TRACE-PAGE','name':'Позиция для второй страницы','reorderAt':0}


def load_demo(folder):
    raw=DEMO.read_bytes(); db=folder/'Учебная цепочка.json'
    info=json.loads(cli('inspect-backup',DEMO,cwd=folder))
    assert info=={'schema':1,'revision':7,'productCount':2,'movementCount':5,'totalOnHand':11,'reorderCount':1}
    cli('restore-backup',DEMO,'--db',db,cwd=folder)
    assert db.read_bytes()==raw and DEMO.read_bytes()==raw
    return db,raw


def trace(p,v,sku='NOTE-A',*,status=200,**fields):
    return http(p,'POST','/api/trace',{'revision':v['revision'],'sku':sku,**fields},status=status)


def setup(p,paged=False):
    v=append(p,state(p),LATE)
    v=http(p,'PUT','/api/products',{'revision':v['revision'],**EMPTY})
    if not paged: return v
    v=http(p,'PUT','/api/products',{'revision':v['revision'],**PAGED})
    for i in range(27):
        v=append(p,v,{'sku':PAGED['sku'],'date':'2027-01-02' if i else '2026-12-30',
                      'kind':('sale' if i and i%2==0 else 'receipt'),'quantity':1 if i else 10,
                      'reference':f'PAGE-{i:02}','note':'Учебная проверка границы страницы.'})
    return v


def walk(folder):
    db,portable=load_demo(folder)
    with launched(db) as p:
        first=state(p); later=setup(p,paged=True); assert db.read_bytes()!=portable
        old=db.read_bytes(); modified=db.stat().st_mtime_ns
        assert later['movements'][:5]==first['movements']
        cutoff=trace(p,later,'note-a',date='2027-01-02'); t=cutoff['trace']
        assert cutoff['revision']==later['revision'] and (t['sku'],t['name'],t['date'],t['onHand'],t['total'])==('NOTE-A','Блокноты','2027-01-02',10,4)
        assert [(r['sequence'],r['delta'],r['before'],r['after']) for r in t['rows']]==[(6,1,0,1),(1,12,1,13),(2,-5,13,8),(4,2,8,10)]
        assert t['rows'][0]['reference']==LATE['reference'] and t['rows'][0]['note']==LATE['note']
        assert t['rows'][2]['id']==first['movements'][1]['id'] and t['rows'][2]['quantity']==5
        assert t['onHand']==by_sku(snapshot(p,later,'2027-01-02'),'NOTE-A')['onHand']
        all_dates=trace(p,later)['trace']; assert all_dates['date'] is None and all_dates['onHand']==7 and all_dates['total']==5
        assert (all_dates['rows'][-1]['delta'],all_dates['rows'][-1]['before'],all_dates['rows'][-1]['after'])==(-3,10,7)
        singleton=trace(p,later,date='2027-01-02',offset=2,limit=1)['trace']
        assert singleton['offset']==2 and singleton['limit']==1 and singleton['rows']==[t['rows'][2]] and singleton['onHand']==10 and singleton['total']==4
        past=trace(p,later,date='2026-12-28')['trace']; assert past['total']==past['onHand']==0 and not past['rows']
        blank=trace(p,later,'empty-e')['trace']; assert blank['sku']=='EMPTY-E' and blank['total']==blank['onHand']==0 and not blank['rows']
        far=trace(p,later,date='2027-01-02',offset=20)['trace']; assert not far['rows'] and far['onHand']==10 and far['total']==4
        p1=trace(p,later,PAGED['sku'],date='2027-01-02',offset=0,limit=25)['trace']; p2=trace(p,later,PAGED['sku'],date='2027-01-02',offset=25,limit=25)['trace']
        assert len(p1['rows'])==25 and len(p2['rows'])==2 and p1['onHand']==p2['onHand']==10 and p2['total']==27
        assert (p1['rows'][-1]['after'],p2['rows'][0]['before'],p2['rows'][0]['after'],p2['rows'][1]['after'])==(10,10,11,10)
        assert p2['rows'][0]['reference']=='PAGE-25'
        trace(p,later,'UNKNOWN',status=400)
        for bad in ({'date':'2027-02-29'},{'offset':-1},{'offset':True},{'limit':0},{'limit':101}):
            trace(p,later,status=400,**bad)
        assert state(p)==later and db.read_bytes()==old and db.stat().st_mtime_ns==modified and DEMO.read_bytes()==portable
        new=append(p,later,NEXT); newest=db.read_bytes(); last_mtime=db.stat().st_mtime_ns
        assert trace(p,later,status=409,offset=25)['error']=='stale'
        assert state(p)==new and db.read_bytes()==newest and db.stat().st_mtime_ns==last_mtime
        assert trace(p,new)['trace']['onHand']==8
    with launched(db) as p: assert state(p)==new and trace(p,new)['trace']['onHand']==8
    print('PASS trace operator: late append reorders chronology, exact opening across true page boundary, historical/current balance parity, known empty and range, stale/malformed reads preserve bytes/mtime, restored demo unchanged')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-trace-') as name:
        folder=Path(name)/'Сверка цепочки'; folder.mkdir(); walk(folder)
