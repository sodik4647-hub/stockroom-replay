"""Exact SKU trace pagination with independent chronology/accounting checks."""

from copy import deepcopy
from datetime import date as calendar_date
import random
import unittest

from stock_data import MAX_MOVEMENTS, StockError, replay, trace
from stock_qa_support import StockCase
from test_stock_data import product, stored
from test_stock_oracle_data import synthetic


def edge_fixture():
    catalogue = [product('STOCK-A',10,'Листы A'),product('STOCK-B',0,'Чужое для истории имя'),product('EMPTY',4)]
    movements = [
        stored(1,sku='STOCK-A',date='2026-12-30',quantity=12,ref='Получение №1'),
        stored(2,sku='STOCK-B',date='2026-12-30',quantity=7,ref='Закрытый для карточки Б источник'),
        stored(3,sku='STOCK-A',date='2026-12-31',kind='sale',quantity=5,ref='Продажа №2'),
        stored(4,sku='STOCK-A',date='2026-12-31',kind='customer_return',quantity=2,ref='Возврат №3'),
        stored(5,sku='STOCK-A',date='2027-01-04',kind='correction',quantity=-3,ref='Сверка через день',note='Два повреждены.\nОдин переработан.'),
        stored(6,sku='STOCK-A',date='2026-12-29',quantity=1,ref='Поздний документ'),
    ]
    return catalogue,movements


class PureTraceData(unittest.TestCase):
    def test_page_opening_is_per_stock_prefix_and_stays_independent_of_offset(self):
        catalog,journal = edge_fixture()
        original = deepcopy(journal)
        view = trace(catalog, list(reversed(journal)), 'stock-a', '2027-01-02')
        self.assertEqual(view['name'],'Листы A')
        self.assertEqual(view['onHand'],10)
        self.assertEqual(view['total'],4)
        self.assertEqual(view['date'],'2027-01-02')
        self.assertEqual([(row['sequence'],row['delta'],row['before'],row['after']) for row in view['rows']],
                         [(6,1,0,1),(1,12,1,13),(3,-5,13,8),(4,2,8,10)])
        rebuilt = []
        for offset in range(5):
            page = trace(catalog,journal,'STOCK-A','2027-01-02',offset,1)
            self.assertEqual((page['total'],page['onHand'],page['offset'],page['limit']),(4,10,offset,1))
            rebuilt.extend(page['rows'])
        self.assertEqual(rebuilt,view['rows'])
        empty = trace(catalog,journal,'EMPTY',offset=5000,limit=100)
        self.assertEqual((empty['onHand'],empty['total'],empty['rows']),(0,0,[]))
        early = trace(catalog,journal,'STOCK-A','2026-12-28',offset=1,limit=2)
        self.assertEqual((early['onHand'],early['total'],early['rows']),(0,0,[]))
        current = trace(catalog,journal,'STOCK-A')
        self.assertEqual((current['total'],current['onHand'],current['date']),(5,7,None))
        self.assertEqual(current['rows'][-1]['note'],'Два повреждены.\nОдин переработан.')
        self.assertEqual(current['rows'][-1]['id'],journal[4]['id'])
        self.assertEqual(journal, original)
        self.assertNotIn('Закрытый для карточки',str(current))

    def test_bounds_and_trace_validates_even_nonselected_later_prefixes(self):
        catalog,journal = edge_fixture()
        for kwargs in ({'sku':'MISSING'}, {'date':'2026-2-01'},{'offset':-1},{'offset':True},
                       {'offset':5001},{'offset':'1'},{'limit':0},{'limit':101},{'limit':True},
                       {'limit':2.0}):
            with self.subTest(kwargs=kwargs),self.assertRaises(StockError):
                trace(catalog,journal,**{'sku':'STOCK-A',**kwargs})
        invalid_other_future = stored(7,sku='STOCK-B',date='2027-03-05',kind='sale',quantity=8,ref='Превышение')
        with self.assertRaises(StockError) as failure:
            trace(catalog,journal+[invalid_other_future],'STOCK-A','2026-12-30')
        self.assertEqual(failure.exception.code,'overdraw')
        pending_with_no_id = [dict(event) for event in journal]
        pending_with_no_id[0].pop('id')
        self.assertEqual(replay(catalog,pending_with_no_id)['rows'][1]['onHand'],7)
        with self.assertRaises(StockError):
            trace(catalog,pending_with_no_id,'STOCK-A')

    def test_tail_page_at_full_journal_limit_keeps_half_billion_exact(self):
        catalog = [product()]
        moves = [stored(i+1,quantity=100000,ref=f'Строка документа {i}') for i in range(MAX_MOVEMENTS)]
        tail = trace(catalog,moves,'SKU-01',offset=MAX_MOVEMENTS-1,limit=100)
        self.assertEqual(tail['total'],5000)
        self.assertEqual(tail['onHand'],500000000)
        self.assertEqual(len(tail['rows']),1)
        self.assertEqual(tail['rows'][0]['id'],moves[-1]['id'])
        self.assertEqual(tail['rows'][0]['before'],499900000)
        self.assertEqual(tail['rows'][0]['after'],500000000)
        empty = trace(catalog,moves,'SKU-01',offset=MAX_MOVEMENTS,limit=100)
        self.assertEqual((empty['total'],empty['onHand'],empty['rows']),(5000,500000000,[]))

    def test_many_page_and_cutoff_combinations_against_independent_prefix_sums(self):
        rng = random.Random(31375)
        for group in range(96):
            catalog,journal,ends = synthetic(rng,group)
            target = f'TOOL-{group%4}'
            for end in (list(ends)[1+group%8],None):
                # Independent reference: group by date object first, then sort
                # stable event order *within* the chosen SKU+calendar bucket.
                days = sorted({calendar_date.fromisoformat(row['date']) for row in journal
                               if row['sku']==target and (end is None or row['date']<=end)})
                seq = [event for day in days for event in sorted(
                    (event for event in journal if event['sku']==target and event['date']==day.isoformat()),
                    key=lambda event:event['sequence'])]
                deltas = [(-1 if row['kind']=='sale' else 1)*row['quantity'] for row in seq]
                for offset,limit in ((0,1),(2,3),(10,2),(5000,25)):
                    with self.subTest(group=group,end=end,offset=offset):
                        projected = trace(catalog,journal,target,end,offset,limit)
                        self.assertEqual(projected['total'],len(seq))
                        self.assertEqual(projected['onHand'],ends[end][target])
                        selected = [(row['id'],sum(deltas[:i]),sum(deltas[:i+1])) for i,row in enumerate(seq)]
                        self.assertEqual([(row['id'],row['before'],row['after']) for row in projected['rows']],
                                         selected[offset:offset+limit])


class TraceTransportData(StockCase):
    def test_current_and_past_trace_preserve_bytes_and_restart_and_validate_current_revision(self):
        catalogue,journal = edge_fixture()
        for item in catalogue:
            self.apply('PUT','/api/products',item)
        for item in journal:
            values = {key:value for key,value in item.items() if key not in ('sequence','id')}
            state = self.apply('POST','/api/movements',values)
        checkpoint = self.app.checkpoint()
        payload = {'sku':'stock-a','date':'2027-01-02','offset':2,'limit':1}
        report = self.apply('POST','/api/trace',payload)
        item = report['trace']['rows'][0]
        self.assertEqual((item['sequence'],item['before'],item['after']),(3,13,8))
        self.assertEqual(item['id'],state['movements'][2]['id'])
        self.assertEqual(report['trace']['onHand'],10)
        self.assertEqual(report['trace']['total'],4)
        unpaged = self.apply('POST','/api/trace',{'sku':'STOCK-A'})['trace']
        combined_ids = [state['movements'][seq-1]['id'] for seq in (6,1,3,4,5)]
        self.assertEqual([row['id'] for row in unpaged['rows']],combined_ids)
        self.assertEqual(unpaged['onHand'],7)
        self.assertNotIn('Закрытый для карточки',str(unpaged))
        for extra in ({'limit':101},{'offset':5001},{'date':'2026-02-30'},{'notAllowed':True}):
            self.apply('POST','/api/trace',{'sku':'STOCK-A',**extra},status=400)
        self.apply('POST','/api/trace',{'sku':'NOPE'},status=400)
        self.apply('POST','/api/trace',{'sku':'STOCK-A'},revision=state['revision']-1,status=409)
        self.assertEqual(self.app.checkpoint(),checkpoint)
        self.assertEqual(self.state(),state)
        self.app.stop()
        self.app.start()
        self.assertEqual(self.apply('POST','/api/trace',payload),report)
        self.assertEqual(self.app.checkpoint(),checkpoint)
        renamed = self.apply('PUT','/api/products',product('STOCK-A',10,'Уточнённое имя'))
        updated = self.apply('POST','/api/trace',payload,revision=renamed['revision'])['trace']
        self.assertEqual(updated['name'],'Уточнённое имя')
        self.assertEqual(updated['rows'],report['trace']['rows'])
