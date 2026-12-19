"""Large normal loopback batch: exact replay, read-only preview and byte proofs."""

from datetime import date, timedelta
import random
import unittest

from stock_data import MAX_CSV_BYTES, MAX_IMPORT_ROWS
from stock_qa_support import StockCase
from stock_store import decode_backup
from test_stock_data import movement, product, write_csv


def batch():
    base = date(2026,12,28)
    rows = []
    for i in range(MAX_IMPORT_ROWS//2):
        day = base+timedelta(days=i%8)
        mark=f'{i:03d}'
        note='🪐'*237+mark
        incoming='🧷'*116+mark+'+ '
        outgoing='🧵'*116+mark+'- '
        rows.append(movement('PAPER-BOX',day.isoformat(),'receipt',5+(i%3),incoming,note))
        rows.append(movement('PAPER-BOX',(day+timedelta(days=1)).isoformat(),'sale',3,outgoing,note))
    random.Random(263).shuffle(rows)
    return rows


class LargeFullWidthBatch(StockCase):
    def test_maximum_file_with_multibyte_width_is_atomic_idempotent_and_replayable(self):
        current = self.apply('PUT','/api/products',product('PAPER-BOX',980,'Набор коробок'))
        current_rev = current['revision']
        rows = batch()
        original = write_csv(rows)
        self.assertGreater(len(original.encode('utf-8')),700000)
        self.assertLess(len(original.encode('utf-8')),MAX_CSV_BYTES)
        checkpoint = self.app.checkpoint()
        drafted = self.apply('POST','/api/import/preview',{'csv':original},revision=current_rev)
        self.assertEqual(drafted['preview']['total'],MAX_IMPORT_ROWS)
        self.assertEqual(drafted['preview']['duplicates'],0)
        self.assertEqual(drafted['preview']['added'],MAX_IMPORT_ROWS)
        self.assertTrue(all(entry['status']=='added' for entry in drafted['preview']['rows']))
        self.assertEqual(self.app.checkpoint(),checkpoint)
        committed = self.apply('POST','/api/import',{'csv':original,'confirmation':drafted['confirmation']},revision=current_rev)
        self.assertEqual(committed['revision'],current_rev+1)
        self.assertEqual(committed['report'],{'total':500,'added':500,'duplicates':0})
        self.assertEqual([m['sequence'] for m in committed['movements']],list(range(1,501)))
        self.assertEqual(len({m['id'] for m in committed['movements']}),500)
        self.assertEqual(committed['movements'][0]['reference'],rows[0]['reference'].strip())
        self.assertEqual(committed['movements'][-1]['note'],rows[-1]['note'])
        after = self.app.checkpoint()
        for day in ('2026-12-27','2026-12-30','2026-12-31','2027-01-02','2027-01-05',None):
            expected = sum((-row['quantity'] if row['kind']=='sale' else row['quantity'])
                           for row in rows if day is None or row['date']<=day)
            report = self.apply('POST','/api/snapshot',{'date':day})['snapshot']
            self.assertEqual(report['date'],day)
            self.assertEqual(report['rows'][0]['onHand'],expected)
            self.assertEqual(report['rows'][0]['advisoryQuantity'],max(0,980-expected))
        duplicate_preview = self.apply('POST','/api/import/preview',{'csv':original})
        self.assertEqual(duplicate_preview['preview']['duplicates'],500)
        no_op = self.apply('POST','/api/import',{'csv':original,'confirmation':duplicate_preview['confirmation']})
        self.assertEqual(no_op['report'],{'total':500,'added':0,'duplicates':500})
        self.assertEqual(no_op['revision'],committed['revision'])
        self.assertEqual(self.app.checkpoint(),after)

        changed = [dict(row) for row in rows]
        changed[0]['reference'] = 'Новая строка, которую нельзя сохранить частично'
        changed[-1]['quantity'] += 1
        error = self.apply('POST','/api/import/preview',{'csv':write_csv(changed)},status=409)
        self.assertEqual(error['error'],'duplicate-conflict')
        self.assertEqual(self.app.checkpoint(),after)
        self.assertEqual(self.state(),{key:value for key,value in committed.items() if key!='report'})
        raw = self.app.request('GET','/api/backup')[2]
        self.assertEqual(raw,after[0])
        self.assertEqual(len(decode_backup(raw)['movements']),500)


def maximum_workspace():
    """All row/text collection limits simultaneously, synthetic 4-byte characters."""
    product_rows = [product(f'BOX-{i:03d}',1000000,'🪐'*117+f'{i:03d}') for i in range(500)]
    journal_rows = []
    for i in range(5000):
        value = f'{i:04d}'
        journal_rows.append({'id':f'{i+1:032x}', 'sequence':i+1, **movement(f'BOX-{i%500:03d}',
            '2028-02-29','receipt',100000,'🧵'*116+value,'🧷'*236+value)})
    return {'schema':1,'revision':510,'products':product_rows,'movements':journal_rows}


class FullWidthBackupProof(unittest.TestCase):
    def test_entire_v1_5000_movement_backup_fits_and_reopens_byte_exact(self):
        from pathlib import Path
        import tempfile
        from stock_store import MAX_BACKUP_BYTES, StockStore, encode_backup, inspect_summary

        pristine = maximum_workspace()
        encoded = encode_backup(pristine)
        self.assertGreater(len(encoded),8_000_000)
        self.assertLess(len(encoded),MAX_BACKUP_BYTES)
        decoded = decode_backup(encoded)
        self.assertEqual(decoded,pristine)
        self.assertEqual(encode_backup(decoded),encoded)
        meta = inspect_summary(decoded)
        self.assertEqual(meta,{'schema':1,'revision':510,'productCount':500,'movementCount':5000,
                               'totalOnHand':500000000,'reorderCount':0})
        with tempfile.TemporaryDirectory() as workdir:
            path = Path(workdir)/'полный-склад.json'
            path.write_bytes(encoded)
            before = path.stat().st_mtime_ns
            with StockStore(path) as store:
                self.assertEqual(store.backup(),encoded)
                report = store.snapshot(510,'2028-02-28')['snapshot']
                self.assertEqual(sum(m['onHand'] for m in report['rows']),0)
                self.assertEqual(sum(m['reorder'] for m in report['rows']),500)
            self.assertEqual(path.stat().st_mtime_ns,before)
            self.assertEqual(path.read_bytes(),encoded)
