"""Independent simple count, retrospective cutoff, and safe correction proof."""

from copy import deepcopy
import random
import unittest

from stock_count import MAX_COUNTED, MAX_COUNT_ITEMS, normalize_count, plan_count
from stock_data import StockError, replay, trace
from stock_qa_support import StockCase
from test_stock_data import movement, product, stored
from test_stock_oracle_data import synthetic
from test_stock_trace_data import edge_fixture


def count(date='2026-12-31',ref='Inventaire café',note='Пересчитано на полке.',items=None):
    return {'date':date,'reference':ref,'note':note,
            'items':[{'sku':'STOCK-A','counted':10}] if items is None else items}


def _after(journal, planned):
    return journal+[{'id':f'{position:032x}','sequence':position,**item}
                    for position,item in enumerate(planned['movements'],len(journal)+1)]


class CountInputCases(unittest.TestCase):
    def test_counts_are_discrete_absolute_observations_with_shared_nfc_limits(self):
        payload = count(ref=' Cafe\u0301 #3 ',note='  Считали\r\nповторно ',items=[{'sku':' q-a ','counted':0},{'sku':'Z','counted':MAX_COUNTED}])
        actual = normalize_count(payload)
        self.assertEqual(actual,count(ref='Café #3',note='Считали\nповторно',items=[{'sku':'Q-A','counted':0},{'sku':'Z','counted':MAX_COUNTED}]))
        for value in (-1,True,1.0,'1',MAX_COUNTED+1):
            with self.subTest(value=value),self.assertRaises(StockError):
                normalize_count(count(items=[{'sku':'STOCK-A','counted':value}]))
        for invalid in (count(ref=''),count(note=' \r\n '),count(note='a'*241),count(ref='a'*121),
                        count(date='2026-02-29'),count(items=[]),
                        count(items=[{'sku':'stock-a','counted':10},{'sku':'STOCK-A','counted':12}]),
                        count(items=[{'sku':f'TOOL-{i}','counted':0} for i in range(MAX_COUNT_ITEMS+1)])):
            with self.subTest(payload=repr(invalid)[:100]),self.assertRaises(StockError):
                normalize_count(invalid)

    def test_order_zero_and_late_cut_exactly_share_the_existing_replay(self):
        catalog,journal = edge_fixture()
        source = count(items=[{'sku':'STOCK-B','counted':7},{'sku':'STOCK-A','counted':11},{'sku':'EMPTY','counted':0}])
        original = deepcopy(journal)
        plan = plan_count(catalog,journal,source)
        self.assertEqual((plan['preview']['adjusted'],plan['preview']['unchanged'],plan['preview']['total']),(1,2,3))
        self.assertEqual([(x['sku'],x['expected'],x['delta'],x['currentBefore'],x['currentAfter']) for x in plan['preview']['rows']],
                         [('STOCK-B',7,0,7,7),('STOCK-A',10,1,7,8),('EMPTY',0,0,0,0)])
        self.assertEqual(plan['movements'],[movement('STOCK-A','2026-12-31','correction',1,source['reference'],source['note'])])
        candidate = _after(journal,plan)
        dated = replay(catalog,candidate,'2026-12-31')
        self.assertEqual(next(item for item in dated['rows'] if item['sku']=='STOCK-A')['onHand'],11)
        trace_rows = trace(catalog,candidate,'STOCK-A','2026-12-31')['rows']
        self.assertEqual((trace_rows[-1]['kind'],trace_rows[-1]['before'],trace_rows[-1]['after']),('correction',10,11))
        self.assertEqual(journal,original)
        with self.assertRaises(StockError):
            plan_count(catalog,journal,count(items=[{'sku':'UNKNOWN','counted':0}]))
        with self.assertRaises(StockError):
            plan_count(catalog,journal,count(items=[{'sku':'EMPTY','counted':100001}]))

    def test_reused_count_ref_noop_when_satisfied_but_new_delta_conflicts(self):
        catalog,journal = edge_fixture()
        original = count(ref='Café Réel',items=[{'sku':'STOCK-A','counted':11}])
        plan = plan_count(catalog,journal,original)
        candidate = _after(journal,plan)
        variant = {'items':original['items'],'date':original['date'],'note':'Уже совпадает.', 'reference':'CAFE\u0301 RE\u0301EL'}
        repeated = plan_count(catalog,candidate,variant)
        self.assertEqual(repeated['movements'],[])
        self.assertEqual(repeated['preview']['unchanged'],1)
        with self.assertRaises(StockError) as conflict:
            plan_count(catalog,candidate,{**variant,'items':[{'sku':'STOCK-A','counted':12}]})
        self.assertEqual(conflict.exception.code,'source-conflict')

    def test_positive_current_after_does_not_make_intermediate_backdate_safe(self):
        catalog,journal = edge_fixture()
        journal.append(stored(7,sku='STOCK-A',date='2027-01-05',quantity=100,ref='Будущий приход'))
        plan = plan_count(catalog,journal,count(date='2026-12-30',items=[{'sku':'STOCK-A','counted':2}]))
        self.assertEqual(plan['preview']['rows'][0]['expected'],13)
        self.assertEqual(plan['preview']['rows'][0]['currentAfter'],96)
        with self.assertRaises(StockError) as later:
            replay(catalog,_after(journal,plan))
        self.assertEqual(later.exception.code,'overdraw')
        self.assertIn('2026-12-31',str(later.exception))

    def test_96_independent_dates_and_three_concurrent_observations_preserve_all_prefixes(self):
        rng = random.Random(572128)
        rejected = applied = 0
        for index in range(96):
            catalog,journal,buckets = synthetic(rng,index)
            day = list(buckets)[1+index%7]
            as_of,current = buckets[day],buckets[None]
            skus = list(as_of)
            rng.shuffle(skus)
            picked = skus[:3]
            difference = {sku:rng.randint(-min(18,as_of[sku]),15) for sku in picked}
            requested = count(day,ref='Независимая сверка',items=[{'sku':sku,'counted':as_of[sku]+difference[sku]} for sku in picked])
            preview = plan_count(catalog,journal,requested)
            with self.subTest(index=index,day=day):
                observed = preview['preview']['rows']
                self.assertEqual([row['sku'] for row in observed],picked)
                for item in observed:
                    sku = item['sku']
                    self.assertEqual((item['expected'],item['counted'],item['delta'],item['currentAfter']),
                                     (as_of[sku],as_of[sku]+difference[sku],difference[sku],current[sku]+difference[sku]))
                # Independent subsequent-stock oracle: start from observed target
                # and apply only original events of later calendar days.
                estimate = {sku:as_of[sku]+difference.get(sku,0) for sku in as_of}
                underflow = False
                for item in sorted((item for item in journal if item['date']>day),key=lambda i:(i['date'],i['sequence'])):
                    sku = item['sku']
                    effect = item['quantity']*(-1 if item['kind']=='sale' else 1)
                    estimate[sku] += effect
                    underflow |= estimate[sku]<0
                candidate = _after(journal,preview)
                if underflow:
                    with self.assertRaises(StockError) as failure:
                        replay(catalog,candidate)
                    self.assertEqual(failure.exception.code,'overdraw')
                    rejected += 1
                else:
                    after = {row['sku']:row['onHand'] for row in replay(catalog,candidate)['rows']}
                    exact = {row['sku']:row['onHand'] for row in replay(catalog,candidate,day)['rows']}
                    self.assertEqual(after,estimate)
                    self.assertEqual(exact,{sku:value+difference.get(sku,0) for sku,value in as_of.items()})
                    applied += 1
        self.assertGreater(rejected,5)
        self.assertGreater(applied,5)


class CountTransportData(StockCase):
    def test_cas_confirm_and_restart_atomic_unchanged_or_exact_dated_correction(self):
        for item in (product('STOCK-A',8,'Артикул А'),product('STOCK-B',2,'Артикул Б')):
            self.apply('PUT','/api/products',item)
        for item in (movement('STOCK-A','2026-12-30','receipt',12,'Приход А'),
                     movement('STOCK-B','2026-12-30','receipt',10,'Приход Б'),
                     movement('STOCK-A','2027-01-01','sale',10,'Продажа А'),
                     movement('STOCK-B','2027-01-02','sale',1,'Продажа Б'),
                     movement('STOCK-A','2027-01-03','receipt',30,'Позднее поступление')):
            saved = self.apply('POST','/api/movements',item)
        original = saved['movements']
        checkpoint = self.app.checkpoint()
        impossible = count('2026-12-30',items=[{'sku':'STOCK-A','counted':3},{'sku':'STOCK-B','counted':8}])
        refused = self.apply('POST','/api/count/preview',impossible,status=409)
        self.assertEqual(refused['error'],'overdraw')
        self.assertIn('2027-01-01',refused['message'])
        self.assertEqual(self.app.checkpoint(),checkpoint)
        self.assertEqual(self.state(),saved)
        valid = count('2026-12-30',ref='Контроль 2027 #1',note='Пересчёт\r\nпо накладной.',
                      items=[{'sku':'STOCK-A','counted':14},{'sku':'STOCK-B','counted':10}])
        preview = self.apply('POST','/api/count/preview',valid)
        self.assertEqual(preview['preview']['adjusted'],1)
        self.assertEqual(preview['preview']['unchanged'],1)
        self.assertEqual([(r['expected'],r['currentBefore'],r['currentAfter']) for r in preview['preview']['rows']],[(12,32,34),(10,9,9)])
        self.assertEqual(self.app.checkpoint(),checkpoint)
        changed_reason = {**valid,'note':'Причина теперь отличается.','confirmation':preview['confirmation']}
        denied = self.apply('POST','/api/count',changed_reason,status=409)
        self.assertEqual(denied['error'],'preview-required')
        self.assertEqual(self.app.checkpoint(),checkpoint)

        added_catalogue = self.apply('PUT','/api/products',product('STOCK-C',0,'Дополнительный каталог'))
        latest = self.app.checkpoint()
        denied = self.apply('POST','/api/count',{**valid,'confirmation':preview['confirmation']},revision=saved['revision'],status=409)
        self.assertEqual(denied['error'],'stale')
        denied = self.apply('POST','/api/count',{**valid,'confirmation':preview['confirmation']},status=409)
        self.assertEqual(denied['error'],'preview-required')
        self.assertEqual(self.app.checkpoint(),latest)

        prev = self.apply('POST','/api/count/preview',valid)
        self.app.stop()
        self.app.start()
        denied = self.apply('POST','/api/count',{**valid,'confirmation':prev['confirmation']},status=409)
        self.assertEqual(denied['error'],'preview-required')
        self.assertEqual(self.app.checkpoint(),latest)
        prev = self.apply('POST','/api/count/preview',valid)
        applied = self.apply('POST','/api/count',{**valid,'confirmation':prev['confirmation']})
        self.assertEqual(applied['report'],{'total':2,'adjusted':1,'unchanged':1})
        self.assertEqual(applied['revision'],added_catalogue['revision']+1)
        self.assertEqual(applied['movements'][:-1],original)
        correction = applied['movements'][-1]
        self.assertEqual((correction['sequence'],correction['date'],correction['quantity'],correction['kind'],correction['note']),
                         (6,'2026-12-30',2,'correction','Пересчёт\nпо накладной.'))
        traced = self.apply('POST','/api/trace',{'sku':'STOCK-A','date':'2026-12-30'})['trace']
        self.assertEqual([(r['before'],r['after']) for r in traced['rows']],[(0,12),(12,14)])
        self.assertEqual(traced['rows'][-1]['id'],correction['id'])
        self.assertEqual(applied['snapshot']['rows'][0]['onHand'],34)
        latest = self.app.checkpoint()
        equivalent = {**valid,'reference':'контроль 2027 #1'}
        repeat = self.apply('POST','/api/count/preview',equivalent)
        self.assertEqual(repeat['preview']['adjusted'],0)
        result = self.apply('POST','/api/count',{**equivalent,'confirmation':repeat['confirmation']})
        self.assertEqual(result['revision'],applied['revision'])
        self.assertEqual(result['report'],{'total':2,'adjusted':0,'unchanged':2})
        self.assertEqual(self.app.checkpoint(),latest)
        conflicting = {**equivalent,'items':[{'sku':'STOCK-A','counted':15}]}
        denied = self.apply('POST','/api/count/preview',conflicting,status=409)
        self.assertEqual(denied['error'],'duplicate-conflict')
        self.assertEqual(self.app.checkpoint(),latest)
