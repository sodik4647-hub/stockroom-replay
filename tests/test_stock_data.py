"""Independent pure Stockroom time, idempotency, and CSV acceptance."""

from copy import deepcopy
import csv
import io
import unittest

from stock_data import (MAX_CSV_BYTES, MAX_IMPORT_ROWS, MAX_MOVEMENTS, MAX_PRODUCTS, StockError,
                        export_csv, normalize_date, normalize_movement, normalize_product,
                        parse_csv, plan_import, reference_key, replay)


def product(sku='SKU-01', reorder=8, name='Аппликация'):
    return {'sku':sku,'name':name,'reorderAt':reorder}


def movement(sku='SKU-01', date='2026-12-31', kind='receipt', quantity=1, ref='Источник-1', note=''):
    return {'sku':sku,'date':date,'kind':kind,'quantity':quantity,'reference':ref,'note':note}


def stored(sequence, **kwargs):
    return {'id':f'{sequence:032x}','sequence':sequence,**movement(**kwargs)}


def write_csv(rows, headers=('sku','date','kind','quantity','reference','note')):
    out = io.StringIO(newline='')
    writer = csv.DictWriter(out,headers,extrasaction='ignore',lineterminator='\r\n')
    writer.writeheader()
    writer.writerows(rows)
    return '\ufeff'+out.getvalue()


class DiscreteStockData(unittest.TestCase):
    def test_calendar_rejects_noncanonical_and_impossible_dates(self):
        for value in (None, '', '2026-2-01', '2026-02-29', '2026-04-31', '0000-01-01', '1999-02-29',
                      '20261231', '2026-W53-4', ' 2026-12-31', '2026-12-31T00:00:00Z', '１２３４-03-04'):
            with self.subTest(value=value), self.assertRaises(StockError):
                normalize_date(value)
        for value in ('0001-01-01','2000-02-29','2024-02-29','9999-12-31'):
            self.assertEqual(normalize_date(value),value)

    def test_integral_quantity_units_and_correction_reason(self):
        for value in (True,False,0,1.0,1.5,'1',100001,-100001,None):
            with self.subTest(value=value),self.assertRaises(StockError):
                normalize_movement(movement(quantity=value))
        with self.assertRaises(StockError):
            normalize_movement(movement(kind='sale',quantity=-2))
        with self.assertRaises(StockError):
            normalize_movement(movement(kind='correction',quantity=-1,note=' \r\n '))
        self.assertEqual(normalize_movement(movement(kind='correction',quantity=-100000,note='Пересчёт.'))['quantity'],-100000)
        self.assertEqual(normalize_movement(movement(kind='customer_return',quantity=100000))['quantity'],100000)
        normalized = normalize_product(product(sku=' tz_2.a ',reorder=1000000,name=' Cafe\u0301 '))
        self.assertEqual(normalized,product(sku='TZ_2.A',reorder=1000000,name='Café'))
        for invalid in ('_START','naïve','Straße','АД-1','X'*33):
            with self.subTest(invalid=invalid),self.assertRaises(StockError):
                normalize_product(product(sku=invalid))
        for limit in (True,-1,1000001,2.0):
            with self.assertRaises(StockError):
                normalize_product(product(reorder=limit))

    def test_backdate_uses_calendar_not_append_position_and_cutoff_is_inclusive(self):
        rows = [stored(1,date='2027-01-02',kind='sale',quantity=4,ref='Sale-1'),
                stored(2,date='2026-12-31',kind='receipt',quantity=10,ref='Receipt-1'),
                stored(3,date='2027-01-02',kind='customer_return',quantity=2,ref='Return-1'),
                stored(4,date='2027-01-03',kind='correction',quantity=-3,ref='Count-1',note='Коробку разбили.')]
        catalog = [product(),product('EMPTY',0)]
        prior = deepcopy(rows)
        for day, expected, warn in [('2026-12-30',0,8),('2026-12-31',10,0),('2027-01-02',8,0),('2027-01-03',5,3),(None,5,3)]:
            with self.subTest(day=day):
                result = replay(catalog,list(reversed(rows)),day)
                self.assertEqual(result['date'],day)
                self.assertEqual([row['sku'] for row in result['rows']], ['EMPTY','SKU-01'])
                empty, item = result['rows']
                self.assertFalse(empty['reorder'])
                self.assertEqual(item['onHand'],expected)
                self.assertEqual(item['advisoryQuantity'],warn)
                self.assertIs(item['reorder'],warn>0)
        self.assertEqual(rows,prior)

    def test_same_day_sequence_prefix_overdraw_cannot_hide_behind_later_receipt_or_cutoff(self):
        sale = stored(1,date='2027-01-01',kind='sale',quantity=2,ref='Sale-first')
        receipt = stored(2,date='2027-01-01',kind='receipt',quantity=3,ref='Receipt-second')
        for chosen in (None,'2026-12-31','2027-01-01'):
            with self.subTest(chosen=chosen),self.assertRaises(StockError) as error:
                replay([product()],[receipt,sale],chosen)
            self.assertEqual(error.exception.code,'overdraw')
        self.assertEqual(replay([product()],[{**sale,'sequence':2},{**receipt,'sequence':1}])['rows'][0]['onHand'],1)
        with self.assertRaises(StockError):
            replay([product()],[{**receipt,'sequence':4}])
        with self.assertRaises(StockError):
            replay([product()],[{**receipt,'sku':'UNKNOWN','sequence':1}])

    def test_registered_zero_and_maximum_valid_collections(self):
        catalog = [product(f'P-{i:03d}',1000000) for i in range(MAX_PRODUCTS)]
        journal = [stored(i+1,sku=f'P-{i%MAX_PRODUCTS:03d}',quantity=100000,ref=f'Import-{i}')
                   for i in range(MAX_MOVEMENTS)]
        result = replay(catalog,journal)
        rows = result['rows']
        self.assertEqual(len(rows),500)
        self.assertEqual(sum(row['onHand'] for row in rows),500000000)
        self.assertTrue(all(row['onHand']==1000000 and not row['reorder'] and row['advisoryQuantity']==0 for row in rows))
        with self.assertRaises(StockError):
            replay(catalog,[*journal,stored(MAX_MOVEMENTS+1,sku='P-000',ref='Overflow')])
        with self.assertRaises(StockError):
            replay([*catalog,product('EXTRA')],[])


class DataInterchange(unittest.TestCase):
    def test_casefold_reference_is_per_sku_and_exact_repeat_keeps_first_form(self):
        first = normalize_movement(movement(sku='SKU-01',ref=' Café Straße ', note='Экземпляр\r\n  второй'))
        equiv = movement(sku='sku-01',ref='CAFE\u0301 STRASSE',note='Экземпляр\n  второй')
        other = {**equiv,'sku':'SKU-02'}
        summary = plan_import([first],[equiv,other,other])
        self.assertEqual(summary['total'],3)
        self.assertEqual(summary['duplicates'],2)
        self.assertEqual([r['status'] for r in summary['rows']],['duplicate','added','duplicate'])
        self.assertEqual(summary['added'][0]['sku'],'SKU-02')
        self.assertEqual(first['reference'],'Café Straße')
        self.assertEqual(reference_key(first),reference_key(normalize_movement(equiv)))
        with self.assertRaises(StockError):
            normalize_movement(movement(ref='RE\u200bF'))

    def test_conflict_after_valid_new_row_never_returns_partial_preview(self):
        existing = [stored(1,ref='REF-LIVE')]
        source = [movement(ref='new-clear'),movement(ref='ref-live',quantity=2)]
        before = (deepcopy(existing),deepcopy(source))
        with self.assertRaises(StockError) as error:
            plan_import(existing,source)
        self.assertEqual(error.exception.code,'source-conflict')
        self.assertEqual((existing,source),before)
        with self.assertRaises(StockError) as intrafile:
            plan_import([],[movement(ref='ß'),movement(ref='SS',note='Изменённый текст')])
        self.assertEqual(intrafile.exception.code,'source-conflict')

    def test_csv_bom_header_order_quotes_and_multiline_notes(self):
        original = [movement(sku='x-1',ref='Сборка, партия «Север»',kind='correction',quantity=-5,
                             note='Пересчёт, "вторая запись".\r\nКонтроль: №2.')]
        raw = write_csv(original,headers=('note','reference','quantity','kind','date','sku'))
        self.assertEqual(parse_csv(raw.encode('utf-8')),[normalize_movement(original[0])])
        self.assertEqual(parse_csv(raw),parse_csv(raw.encode('utf-8')))
        optional = 'SKU,DATE,KIND,QUANTITY,REFERENCE\r\nx-1,2026-12-31,receipt,00004,in-01\r\n'
        self.assertEqual(parse_csv(optional),[movement(sku='X-1',quantity=4,ref='in-01')])

    def test_malformed_csv_types_blank_fake_row_and_byte_limits_reject_entire_file(self):
        valid = write_csv([movement()])
        malformed = (valid+',,,,,\r\n',valid+'ONLY-ONE',valid+'"unterminated',
                     valid+'X,2026-12-31,sale,-4,x,\r\n',valid+'X,2026-12-31,sale,2.0,x,\r\n',
                     'sku,date,kind,quantity,reference,reference\n',b'\xff', '🪐'*(MAX_CSV_BYTES//4+1))
        for raw in malformed:
            with self.subTest(case=repr(raw)[:75]),self.assertRaises(StockError):
                parse_csv(raw)
        full_batch = [movement(ref=f'Document-{i}') for i in range(MAX_IMPORT_ROWS)]
        self.assertEqual(len(parse_csv(write_csv(full_batch))),MAX_IMPORT_ROWS)
        with self.assertRaises(StockError):
            parse_csv(write_csv([*full_batch,movement(ref='Extra')]))

    def test_snapshot_is_utf8_formula_neutral_and_keeps_context_and_flags(self):
        snapshot = replay([product(name='=Красный, картон'),product('B',0,'Ножницы')],[],'2027-01-01')
        raw = export_csv(snapshot)
        self.assertTrue(raw.startswith('\ufeff'))
        data = list(csv.DictReader(io.StringIO(raw.removeprefix('\ufeff'))))
        self.assertEqual([row['date'] for row in data],['2027-01-01']*2)
        self.assertEqual([row['name'] for row in data],['Ножницы',"'=Красный, картон"])
        self.assertEqual([row['onHand'] for row in data],['0','0'])
        self.assertEqual([row['reorder'] for row in data],['false','true'])
        self.assertEqual([row['advisoryQuantity'] for row in data],['0','8'])
