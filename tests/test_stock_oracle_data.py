"""Independent daily-bucket accounting oracle, no calls beyond local data."""

from datetime import date, timedelta
import random
import unittest

from stock_data import replay
from test_stock_data import movement, product


def synthetic(rng, index):
    start = date(2026,12,28) if index%2 else date(2024,2,26)
    skus = [f'TOOL-{j}' for j in range(4)]
    catalog = [product(sku,rng.randint(0,39),name=f'Синтетический артикул {j}') for j,sku in enumerate(skus)]
    totals = dict.fromkeys(skus,0)
    expectations = {(start-timedelta(days=1)).isoformat():totals.copy()}
    groups = []
    for index_day in range(8):
        day = (start+timedelta(days=index_day)).isoformat()
        rows = []
        for index_event in range(rng.randint(2,9)):
            sku = rng.choice(skus)
            if totals[sku] > 0:
                kind = rng.choice(('receipt','sale','customer_return','correction','correction'))
            else:
                kind = rng.choice(('receipt','customer_return','correction'))
            sign = -1 if kind=='sale' or (kind=='correction' and totals[sku]>0 and rng.random()<.6) else 1
            universe = totals[sku] if sign<0 else 27
            weight = rng.randint(1,universe)
            totals[sku] += sign*weight  # independently generated intended chronological ledger
            qty = sign*weight if kind=='correction' else weight
            rows.append(movement(sku,day,kind,qty,ref=f'Акт-{index_day}:{index_event}',
                                 note='Пересчёт в конце дня.' if kind=='correction' else ''))
        groups.append(rows)
        expectations[day] = totals.copy()
    expectations[None] = totals.copy()
    # Append days in a different order than their effective calendar; preserve
    # each date's intended same-day physical append order.
    rng.shuffle(groups)
    flat = [row for group in groups for row in group]
    append = [{**row,'sequence':i+1,'id':f'{i+1:032x}'} for i,row in enumerate(flat)]
    rng.shuffle(append)
    rng.shuffle(catalog)
    return catalog, append, expectations


class ChronologyCrossCheck(unittest.TestCase):
    def test_128_cold_datasets_cross_year_and_leap_day_with_own_expected_buckets(self):
        rng = random.Random(751203)
        for index in range(128):
            catalog, journal, expectations = synthetic(rng,index)
            thresholds = {p['sku']:p['reorderAt'] for p in catalog}
            for day, expected in expectations.items():
                with self.subTest(group=index,day=day):
                    result = replay(catalog,journal,day)
                    self.assertEqual(result['date'],day)
                    self.assertEqual([row['sku'] for row in result['rows']],sorted(thresholds))
                    for row in result['rows']:
                        sku = row['sku']
                        assert expected[sku]>=0
                        self.assertEqual(row['onHand'],expected[sku])
                        replenishment = thresholds[sku]-expected[sku]
                        self.assertEqual(row['advisoryQuantity'],replenishment if replenishment>0 else 0)
                        self.assertIs(row['reorder'],replenishment>0)
