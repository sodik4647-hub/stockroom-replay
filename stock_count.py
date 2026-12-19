"""Read-only physical-count preparation from the exact authorised ledger."""

from __future__ import annotations

from stock_data import (MAX_MOVEMENTS, MAX_QUANTITY, StockError, inventory_balances,
                        normalize_date, normalize_note, normalize_reference, normalize_sku,
                        reference_key)

MAX_COUNT_ITEMS = 50
MAX_COUNTED = MAX_MOVEMENTS * MAX_QUANTITY


def normalize_count(values):
    """Normalize operator observations; quantities are absolute whole units."""
    if not isinstance(values,dict) or set(values) != {'date','reference','note','items'}:
        raise StockError('Для сверки нужны дата, источник, причина и наблюдения по товарам.')
    day = normalize_date(values['date'])
    reference = normalize_reference(values['reference'])
    note = normalize_note(values['note'],required=True)
    raw_items = values['items']
    if not isinstance(raw_items,list) or not 1 <= len(raw_items) <= MAX_COUNT_ITEMS:
        raise StockError(f'Сверка: от 1 до {MAX_COUNT_ITEMS} товаров.')
    items, seen = [], set()
    for raw in raw_items:
        if not isinstance(raw,dict) or set(raw) != {'sku','counted'}:
            raise StockError('Каждая строка сверки должна содержать артикул и фактическое количество.')
        sku = normalize_sku(raw['sku'])
        counted = raw['counted']
        if type(counted) is not int or not 0 <= counted <= MAX_COUNTED:
            raise StockError(f'Фактическое количество: целое число от 0 до {MAX_COUNTED}.')
        if sku in seen:
            raise StockError(f'Артикул {sku} повторяется в сверке.')
        seen.add(sku)
        items.append({'sku':sku,'counted':counted})
    return {'date':day,'reference':reference,'note':note,'items':items}


def plan_count(products, movements, normalized):
    """Describe exact corrections; caller must replay them before preview/commit.

    A correction is applied at the end of the selected day (append sequence
    follows all original events for that date). Later commitments are validated
    by the same chronological reducer on the complete prospective journal.
    A repeated count whose observation already matches is a true no-op.
    """
    count = normalize_count(normalized)
    day, catalog, dated, current = inventory_balances(products,movements,count['date'])
    references = {reference_key({'sku':normalize_sku(row['sku']),
                                 'reference':normalize_reference(row['reference'])}) for row in movements}
    corrections, rows = [], []
    reference = count['reference']
    for item in count['items']:
        sku = item['sku']
        if sku not in catalog:
            raise StockError(f'Артикул {sku} не зарегистрирован в каталоге.')
        counted, expected, current_before = item['counted'], dated[sku], current[sku]
        delta = counted-expected
        if delta:
            if abs(delta)>MAX_QUANTITY:
                raise StockError(f'Артикул {sku}: разница превышает {MAX_QUANTITY} единиц для одной корректировки.')
            correction = {'sku':sku,'date':day,'kind':'correction','quantity':delta,
                          'reference':reference,'note':count['note']}
            if reference_key(correction) in references:
                raise StockError(f'Артикул {sku}: этот источник уже используется в журнале.',code='source-conflict')
            corrections.append(correction)
        rows.append({'sku':sku,'name':catalog[sku]['name'],'expected':expected,'counted':counted,'delta':delta,
                     'currentBefore':current_before,'currentAfter':current_before+delta})
    preview = {'date':day,'reference':reference,'total':len(rows),'adjusted':len(corrections),
               'unchanged':len(rows)-len(corrections),'rows':rows}
    return {'preview':preview,'movements':corrections}
