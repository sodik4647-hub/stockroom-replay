"""Read-only period movements over the shared exact Stockroom replay."""

from __future__ import annotations

import csv
import io

from stock_data import StockError, _sheet_text, _transitions, _validated_timeline, normalize_date, normalize_sku

METRICS = ('opening', 'received', 'sold', 'returned', 'correctionIn', 'correctionOut', 'closing', 'movementCount')
PERIOD_FIELDS = ('fromDate', 'toDate', 'sku', 'name', *METRICS)
FLOW_COLUMN = {'receipt':'received', 'sale':'sold', 'customer_return':'returned'}


def build_period(products, movements, fromDate, toDate, sku=None):
    """Explain inclusive local calendar balances; never modify the journal.

    Opening reads the full past strictly before the first day; closing reads
    through the last day. The shared reducer validates every chronological
    prefix, even when a chosen date range or SKU excludes that movement.
    """
    start, end = normalize_date(fromDate), normalize_date(toDate)
    if start > end:
        raise StockError('Дата начала не может быть позже даты окончания.')
    selected = None if sku is None else normalize_sku(sku)
    catalog, timeline = _validated_timeline(products,movements)
    if selected is not None and selected not in catalog:
        raise StockError('Для отчёта выберите зарегистрированный товар.')
    chosen = sorted(catalog) if selected is None else [selected]
    per_product = {ident:{'sku':ident,'name':catalog[ident]['name'],**dict.fromkeys(METRICS,0)} for ident in chosen}
    for day, _, movement, _, delta, _, after in _transitions(catalog,timeline):
        item = per_product.get(movement['sku'])
        if item is None or day > end:
            continue
        item['closing'] = after
        if day < start:
            item['opening'] = after
            continue
        kind = movement['kind']
        field = ('correctionIn' if delta>0 else 'correctionOut') if kind=='correction' else FLOW_COLUMN[kind]
        item[field] += abs(delta)
        item['movementCount'] += 1
    rows = list(per_product.values())
    totals = {metric:sum(row[metric] for row in rows) for metric in METRICS}
    return {'fromDate':start,'toDate':end,'sku':selected,'totals':totals,'rows':rows}


def export_period_csv(period):
    """UTF-8 BOM, window preserved on each row; names are spreadsheet literals."""
    result = io.StringIO(newline='')
    writer = csv.writer(result,lineterminator='\r\n')
    writer.writerow(PERIOD_FIELDS)
    for item in period['rows']:
        writer.writerow((period['fromDate'],period['toDate'],item['sku'],_sheet_text(item['name']),
                         *(item[metric] for metric in METRICS)))
    return '\ufeff'+result.getvalue()
