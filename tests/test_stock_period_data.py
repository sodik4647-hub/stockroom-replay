"""Independent dated window reconciliation and spreadsheet-safe local export."""

from copy import deepcopy
import csv
from datetime import date
import io
import random
import unittest

from stock_data import StockError
from stock_period import METRICS, build_period, export_period_csv
from stock_qa_support import StockCase
from stock_store import encode_backup
from test_stock_data import product, stored
from test_stock_oracle_data import synthetic


def period_fixture():
    catalog = [product('PAPER-B',3,'Листы B'),product('PAPER-A',6,'=Листы, «пачка»'),product('EMPTY',0,'Не использовано')]
    timeline = [
        stored(1,sku='PAPER-A',date='2026-12-30',quantity=12,ref='Книга №1'),
        stored(2,sku='PAPER-B',date='2026-12-30',quantity=4,ref='Акт другого артикула'),
        stored(3,sku='PAPER-A',date='2026-12-31',kind='sale',quantity=5,ref='Внутренняя накладная'),
        stored(4,sku='PAPER-A',date='2026-12-31',kind='correction',quantity=2,ref='Ручная прибавка',note='Внутреннее пояснение.'),
        stored(5,sku='PAPER-A',date='2027-01-02',kind='customer_return',quantity=2,ref='Номер возврата'),
        stored(6,sku='PAPER-A',date='2027-01-04',kind='correction',quantity=-3,ref='Ручное списание',note='Открытый пакет повреждён.'),
        stored(7,sku='PAPER-A',date='2027-01-05',quantity=8,ref='Последующее поступление'),
        stored(8,sku='PAPER-A',date='2026-12-29',quantity=1,ref='Документ внесён позже'),
    ]
    return catalog,timeline


def values(row):
    return tuple(row[k] for k in METRICS)


def reconciles(metrics):
    return metrics['opening']+metrics['received']-metrics['sold']+metrics['returned']+metrics['correctionIn']-metrics['correctionOut']


class PeriodDataCases(unittest.TestCase):
    def test_inclusive_same_day_gross_flows_late_opening_and_omitted_future_goods(self):
        catalog,timeline = period_fixture()
        original = deepcopy(timeline)
        report = build_period(catalog,list(reversed(timeline)),'2026-12-31','2027-01-04')
        self.assertIsNone(report['sku'])
        self.assertEqual([row['sku'] for row in report['rows']],['EMPTY','PAPER-A','PAPER-B'])
        self.assertEqual(values(report['rows'][0]),(0,0,0,0,0,0,0,0))
        self.assertEqual(values(report['rows'][1]),(13,0,5,2,2,3,9,4))
        self.assertEqual(values(report['rows'][2]),(4,0,0,0,0,0,4,0))
        self.assertEqual(values(report['totals']),(17,0,5,2,2,3,13,4))
        day = build_period(catalog,timeline,'2026-12-31','2026-12-31',' paper-a ')
        self.assertEqual(day['sku'],'PAPER-A')
        self.assertEqual(values(day['totals']),(13,0,5,0,2,0,10,2))
        end = build_period(catalog,timeline,'2027-01-05','2027-01-05','PAPER-A')
        self.assertEqual(values(end['totals']),(9,8,0,0,0,0,17,1))
        self.assertEqual(timeline,original)
        for private in (timeline[-1]['reference'],timeline[3]['note'],timeline[3]['id']):
            self.assertNotIn(private,str(report))
        past = build_period(catalog,timeline,'2026-12-01','2026-12-28','PAPER-A')
        self.assertEqual(values(past['totals']),(0,0,0,0,0,0,0,0))
        gap = build_period(catalog,timeline,'2027-01-06','2027-01-07','PAPER-A')
        self.assertEqual(values(gap['totals']),(17,0,0,0,0,0,17,0))

    def test_calendar_extents_bad_scope_and_lifetime_prefixes(self):
        catalog,timeline = period_fixture()
        for start,end,sku in (('2027-01-02','2027-01-01',None),('2027-02-29','2027-03-01',None),
                              ('2026-12-01',None,None),('2026-12-01','2026-12-31',''),
                              ('2026-12-01','2026-12-31','NOT-REGISTERED')):
            with self.subTest(start=start,end=end,sku=sku),self.assertRaises(StockError):
                build_period(catalog,timeline,start,end,sku)
        full = build_period(catalog,timeline,'0001-01-01','9999-12-31')
        self.assertEqual((full['totals']['opening'],full['totals']['closing'],full['totals']['movementCount']),(0,21,8))
        empty = build_period([],[],'0001-01-01','9999-12-31')
        self.assertEqual(empty['rows'],[])
        self.assertTrue(all(value==0 for value in empty['totals'].values()))
        invalid = [*timeline,stored(9,sku='PAPER-B',date='2027-02-01',kind='sale',quantity=5,ref='Больше остатка')]
        # Even another SKU's later negative stock must invalidate the known ledger.
        with self.assertRaises(StockError) as failure:
            build_period(catalog,invalid,'2026-12-01','2027-01-01','PAPER-A')
        self.assertEqual(failure.exception.code,'overdraw')

    def test_csv_rows_preserve_exact_date_rows_metrics_and_name_as_literal(self):
        catalog,timeline = period_fixture()
        report = build_period(catalog,timeline,'2026-12-31','2027-01-04','PAPER-A')
        raw = export_period_csv(report)
        self.assertTrue(raw.startswith('\ufeff'))
        self.assertIn('\r\n',raw)
        [entry] = list(csv.DictReader(io.StringIO(raw.removeprefix('\ufeff'))))
        self.assertEqual(entry['sku'],'PAPER-A')
        self.assertEqual(entry['fromDate'],'2026-12-31')
        self.assertEqual(entry['toDate'],'2027-01-04')
        self.assertEqual(entry['name'],"'=Листы, «пачка»")
        self.assertEqual(tuple(int(entry[key]) for key in METRICS),values(report['totals']))
        for private in ('Внутренняя накладная','Ручное списание','Открытый пакет повреждён.'):
            self.assertNotIn(private,raw)

    def test_at_full_limits_half_billion_stays_exact_and_gaps_keep_opening(self):
        from test_stock_capacity_data import maximum_workspace

        state = maximum_workspace()
        full = build_period(state['products'],state['movements'],'2028-02-29','2028-02-29')
        self.assertEqual(len(full['rows']),500)
        self.assertEqual(full['totals']['received'],500000000)
        self.assertEqual(full['totals']['opening'],0)
        self.assertEqual(full['totals']['closing'],500000000)
        self.assertEqual(full['totals']['movementCount'],5000)
        self.assertTrue(all(values(row)==(0,1000000,0,0,0,0,1000000,10) for row in full['rows']))
        next_day = build_period(state['products'],state['movements'],'2028-03-01','2028-03-01','BOX-499')
        self.assertEqual(values(next_day['totals']),(1000000,0,0,0,0,0,1000000,0))

    def test_128_independent_dated_ledgers_and_512_range_scope_aggregates(self):
        rng = random.Random(671203)
        for group in range(128):
            catalog,timeline,last_known = synthetic(rng,group)
            days = [key for key in last_known if key is not None]
            for test_case in range(4):
                indices = sorted((rng.randrange(len(days)),rng.randrange(len(days))))
                start_index,end_index = indices
                first,last = days[start_index],days[end_index]
                first_date,last_date = date.fromisoformat(first),date.fromisoformat(last)
                only = f'TOOL-{group%4}' if test_case%2 else None
                expected_skus = sorted(p['sku'] for p in catalog if only is None or only==p['sku'])
                report = build_period(catalog,timeline,first,last,only)
                with self.subTest(group=group,first=first,last=last,sku=only):
                    self.assertEqual([row['sku'] for row in report['rows']],expected_skus)
                    aggregate = [0]*len(METRICS)
                    for row in report['rows']:
                        sku = row['sku']
                        seen = [entry for entry in timeline if entry['sku']==sku and first_date<=date.fromisoformat(entry['date'])<=last_date]
                        before = last_known[days[start_index-1]][sku] if start_index else 0
                        after = last_known[last][sku]
                        grouped = {kind:[event['quantity'] for event in seen if event['kind']==kind]
                                   for kind in ('receipt','sale','customer_return','correction')}
                        want = (before,sum(grouped['receipt']),sum(grouped['sale']),sum(grouped['customer_return']),
                                sum(v for v in grouped['correction'] if v>0),-sum(v for v in grouped['correction'] if v<0),
                                after,len(seen))
                        self.assertEqual(values(row),want)
                        self.assertEqual(reconciles(row),row['closing'])
                        self.assertTrue(all(type(value) is int and value>=0 for value in values(row)))
                        aggregate = [a+b for a,b in zip(aggregate,want)]
                    self.assertEqual(values(report['totals']),tuple(aggregate))
                    self.assertEqual(reconciles(report['totals']),report['totals']['closing'])


class PeriodTransportData(StockCase):
    def test_reopened_old_v1_bytes_json_csv_stale_and_hidden_fields(self):
        catalog,timeline = period_fixture()
        workspace = {'schema':1,'revision':11,'products':catalog,'movements':timeline}
        self.app.stop()
        self.app.data.write_bytes(encode_backup(workspace))
        self.app.start()
        checkpoint = self.app.checkpoint()
        live = self.state()
        payload = {'fromDate':'2026-12-31','toDate':'2027-01-04','sku':'paper-a'}
        reply = self.apply('POST','/api/period',payload)
        report = reply['period']
        self.assertEqual(reply['revision'],11)
        self.assertEqual(values(report['totals']),(13,0,5,2,2,3,9,4))
        status,headers,raw = self.app.request('POST','/api/period',{'revision':11,**payload,'format':'csv'})
        self.assertEqual(status,200)
        self.assertIn('stockroom-period.csv',headers.get('content-disposition',''))
        self.assertIn('text/csv',headers.get('content-type',''))
        [actual] = list(csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))))
        self.assertEqual(tuple(int(actual[key]) for key in METRICS),values(report['totals']))
        self.assertEqual(actual['name'],"'=Листы, «пачка»")
        self.assertNotIn('Внутренняя накладная',raw.decode('utf-8-sig'))
        self.assertNotIn('Открытый пакет повреждён.',str(report))
        self.assertNotIn('PAPER-B',str(report))
        for altered in ({'fromDate':'2027-01-05'},{'toDate':'31.12.2026'},{'sku':'UNKNOWN'},{'format':'html'}):
            self.apply('POST','/api/period',{**payload,**altered},status=400)
        error = self.apply('POST','/api/period',{**payload,'format':'csv'},revision=10,status=409)
        self.assertEqual(error['error'],'stale')
        self.assertEqual(self.state(),live)
        self.assertEqual(self.app.checkpoint(),checkpoint)
        self.assertEqual(self.app.request('GET','/api/backup')[2],checkpoint[0])
