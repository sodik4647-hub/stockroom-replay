"""Exercise the paper workshop through real loopback HTTP, disk and CLI recovery."""

import csv
import io
import json
from pathlib import Path
import tempfile

from operator_support import ROOT, cli, fixture, http, launched, state

PAPER = (
    {'sku':'NOTE-A','name':'Блокноты','reorderAt':8},
    {'sku':'WRAP-B','name':'Упаковка для мастерской','reorderAt':4},
)


def register(p):
    value=state(p)
    for article in PAPER:
        value=http(p,'PUT','/api/products',{'revision':value['revision'],**article})
    return value


def movements():
    parsed=list(csv.DictReader(io.StringIO(fixture('paper-movements'))))
    return [row|{'quantity':int(row['quantity'])} for row in parsed]


def append(p,value,record,status=200):
    return http(p,'POST','/api/movements',{'revision':value['revision'],**record},status=status)


def snapshot(p,value,day=None,kind='json',raw=False):
    return http(p,'POST','/api/snapshot',{'revision':value['revision'],'date':day,'format':kind},raw=raw)


def by_sku(result,key):
    return next(row for row in result['snapshot']['rows'] if row['sku']==key)


def review(p,value,text,status=200):
    return http(p,'POST','/api/import/preview',{'revision':value['revision'],'csv':text},status=status)


def commit(p,value,text,token,status=200):
    return http(p,'POST','/api/import',{'revision':value['revision'],'csv':text,'confirmation':token},status=status)


def manual_and_recovery(folder):
    db=folder/'Основной склад.json'
    with launched(db) as p:
        v=register(p); before=v; rows=movements()
        for item,expected in zip(rows,[12,7,5,9,6]):
            v=append(p,v,item)
            assert by_sku(v,item['sku'])['onHand']==expected
        assert v['revision']==before['revision']+5 and len(v['movements'])==5
        assert [x['sequence'] for x in v['movements']]==[1,2,3,4,5]
        assert len({x['id'] for x in v['movements']})==5
        real=v; raw=db.read_bytes()
        for day,on_hand in (('2026-12-29',0),('2026-12-31',7),('2027-01-02',9),('2027-01-04',6),(None,6)):
            viewed=snapshot(p,v,day)
            assert viewed['revision']==v['revision'] and viewed['snapshot']['date']==day
            row=by_sku(viewed,'NOTE-A')
            assert (row['onHand'],row['reorder'],row['advisoryQuantity'])==(on_hand,on_hand<8,max(0,8-on_hand))
        assert (by_sku(v,'WRAP-B')['onHand'],by_sku(v,'WRAP-B')['reorder'])==(5,False)
        assert append(p,v,rows[1]|{'sku':'note-a','reference':'note-sale-002'})==v
        assert append(p,v,rows[-1]|{'reference':'NOTE-BACKDATE-007','date':'2026-12-29','quantity':-1},status=409)['error']=='overdraw'
        assert append(p,v,rows[-1]|{'reference':'NOTE-NO-REASON','note':''},status=400)['error']=='invalid'
        assert db.read_bytes()==raw and state(p)==real
        original=fixture('paper-movements'); r=review(p,v,original)
        assert (r['preview']['total'],r['preview']['added'],r['preview']['duplicates'])==(5,0,5)
        assert {x['status'] for x in r['preview']['rows']}=={'duplicate'}
        result=commit(p,v,original,r['confirmation']); assert result['report']=={'total':5,'added':0,'duplicates':5}
        assert result['revision']==v['revision']
        assert review(p,v,fixture('paper-movements-conflict'),409)['error']=='duplicate-conflict'
        assert review(p,v,fixture('paper-movements-negative'),409)['error']=='overdraw'
        assert db.read_bytes()==raw and state(p)==real

        hdr,data=snapshot(p,v,'2026-12-31','csv',raw=True)
        assert 'stockroom-snapshot.csv' in hdr.get('Content-Disposition','')
        table={x['sku']:x for x in csv.DictReader(io.StringIO(data.decode('utf-8-sig')))}
        assert set(table)=={'NOTE-A','WRAP-B'} and (table['NOTE-A']['onHand'],table['WRAP-B']['onHand'])==('7','5')
        assert b'NOTE-SALE-002' not in data and b'NOTE-COUNT-004' not in data
        header, backup=http(p,'GET','/api/backup',raw=True)
        assert 'stockroom-workspace.json' in header.get('Content-Disposition','')
        assert backup==raw and set(json.loads(backup))=={'schema','revision','products','movements'}
        saved=folder/'Резервная копия склада.json'; saved.write_bytes(backup); restored=folder/'Проверка копии склада.json'
        names=set(folder.iterdir()); metadata=json.loads(cli('inspect-backup',saved,cwd=folder))
        assert metadata=={'schema':1,'revision':real['revision'],'productCount':2,'movementCount':5,'totalOnHand':11,'reorderCount':1}
        assert set(folder.iterdir())==names and not restored.exists()
        cli('restore-backup',saved,'--db',restored,cwd=folder); assert restored.read_bytes()==backup
        cli('restore-backup',saved,'--db',restored,expected=1,cwd=folder); assert restored.read_bytes()==backup
        with launched(restored) as copy:
            assert state(copy)==real and snapshot(copy,real,'2027-01-02')==snapshot(p,real,'2027-01-02')
            changed=http(copy,'PUT','/api/products',{'revision':real['revision'],**(PAPER[1]|{'reorderAt':5})})
            assert changed['revision']==real['revision']+1
            assert not by_sku(changed,'WRAP-B')['reorder'] and by_sku(changed,'WRAP-B')['advisoryQuantity']==0
            assert changed['movements']==real['movements']
        assert db.read_bytes()==raw and state(p)==real and saved.read_bytes()==backup
    with launched(db) as p: assert state(p)==real
    print('PASS stockroom operator: receipt, sale, return, signed correction, historical snapshots/advisory, exact duplicate versus atomic conflicting import, CSV and exact isolated JSON recovery')


def fresh_import(folder):
    db=folder/'Импорт чистого склада.json'; text=fixture('paper-movements')
    with launched(db) as p:
        v=register(p); raw=db.read_bytes(); proposed=review(p,v,text)
        assert (proposed['preview']['total'],proposed['preview']['added'],proposed['preview']['duplicates'])==(5,5,0)
        assert all(r['status']=='added' for r in proposed['preview']['rows'])
        token=proposed['confirmation']; assert token and db.read_bytes()==raw and state(p)==v
        changed=text.replace('Первая партия блокнотов','Подменённое примечание',1)
        assert commit(p,v,changed,token,409)['error']=='preview-required'; assert db.read_bytes()==raw
    with launched(db) as p:
        assert state(p)==v and commit(p,v,text,token,409)['error']=='preview-required'
        newer=review(p,v,text); end=commit(p,v,text,newer['confirmation'])
        assert end['revision']==v['revision']+1 and end['report']=={'total':5,'added':5,'duplicates':0}
        assert [r['onHand'] for r in end['snapshot']['rows']]==[6,5]
        assert len(state(p)['movements'])==5 and len({m['id'] for m in state(p)['movements']})==5
    print('PASS import-first operator: no writes before confirmation; edited CSV and restarted process invalidate preview; all five verified rows commit together')


if __name__=='__main__':
    with tempfile.TemporaryDirectory(prefix='stockroom-operator-') as name:
        folder=Path(name)/'Учебная мастерская'; folder.mkdir(); manual_and_recovery(folder); fresh_import(folder)
