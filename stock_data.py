"""Deterministic local inventory validation, replay, and CSV interchange."""

from __future__ import annotations

import csv
from datetime import date as calendar_date
import io
import re
import unicodedata


MAX_PRODUCTS = 500
MAX_MOVEMENTS = 5000
MAX_IMPORT_ROWS = 500
MAX_CSV_BYTES = 1024 * 1024
MAX_QUANTITY = 100_000
MAX_REORDER_AT = 1_000_000
KINDS = ('receipt', 'sale', 'customer_return', 'correction')
MOVEMENT_FIELDS = ('sku', 'date', 'kind', 'quantity', 'reference', 'note')
SNAPSHOT_FIELDS = ('date', 'sku', 'name', 'reorderAt', 'onHand', 'reorder', 'advisoryQuantity')
_SKU = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,31}', re.ASCII)
_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', re.ASCII)
_CSV_INTEGER = re.compile(r'-?[0-9]{1,10}', re.ASCII)
_STORED_ID = re.compile(r'[0-9a-f]{32}', re.ASCII)
MAX_TRACE_LIMIT = 100


class StockError(ValueError):
    """Controlled validation or business-rule failure; never changes state."""

    def __init__(self, message, *, code='invalid'):
        super().__init__(message)
        self.code = code


def _text(value, label, limit, *, required=True, multiline=False, identity=False):
    if not isinstance(value, str) or len(value) > limit * 4:
        raise StockError(f'{label}: ожидается текст до {limit} символов.')
    for char in value:
        category = unicodedata.category(char)
        if ((category in {'Cc','Cs'} and not (multiline and char in '\r\n\t'))
                or (identity and category == 'Cf')):
            raise StockError(f'{label}: недопустимый управляющий символ.')
    if multiline:
        value = value.replace('\r\n', '\n').replace('\r', '\n')
    value = unicodedata.normalize('NFC', value).strip()
    if len(value) > limit or (required and not any(not ch.isspace() and unicodedata.category(ch) != 'Cf' for ch in value)):
        raise StockError(f'{label}: заполните текст до {limit} символов.')
    return value


def normalize_sku(value):
    if not isinstance(value, str) or len(value) > 128:
        raise StockError('Артикул: от 1 до 32 латинских букв, цифр, точек, дефисов или подчёркиваний.')
    value = value.strip()
    if _SKU.fullmatch(value) is None:
        raise StockError('Артикул: от 1 до 32 латинских букв, цифр, точек, дефисов или подчёркиваний; первый знак — буква или цифра.')
    return value.upper()


def normalize_date(value):
    if not isinstance(value, str) or _DATE.fullmatch(value) is None:
        raise StockError('Дата: укажите календарный день в формате ГГГГ-ММ-ДД.')
    try:
        return calendar_date.fromisoformat(value).isoformat()
    except ValueError:
        raise StockError('Дата: такого календарного дня нет.') from None


def normalize_product(values):
    if not isinstance(values, dict) or set(values) != {'sku','name','reorderAt'}:
        raise StockError('Проверьте обязательные поля товара: артикул, название, порог заказа.')
    reorder_at = values['reorderAt']
    if type(reorder_at) is not int or not 0 <= reorder_at <= MAX_REORDER_AT:
        raise StockError(f'Порог: целое число от 0 до {MAX_REORDER_AT}.')
    return {'sku':normalize_sku(values['sku']), 'name':_text(values['name'],'Название',120), 'reorderAt':reorder_at}


def normalize_reference(value):
    return _text(value,'Источник',120,identity=True)


def normalize_note(value, *, required=False):
    return _text(value,'Комментарий',240,required=required,multiline=True)


def normalize_movement(values):
    required = set(MOVEMENT_FIELDS[:-1])
    if not isinstance(values, dict) or not required <= values.keys() <= set(MOVEMENT_FIELDS):
        raise StockError('Проверьте обязательные поля движения.')
    kind = values['kind']
    if not isinstance(kind,str) or kind not in KINDS:
        raise StockError('Выберите приход, продажу, возврат покупателя или ручную корректировку.')
    quantity = values['quantity']
    if type(quantity) is not int or not 0 < abs(quantity) <= MAX_QUANTITY or (kind != 'correction' and quantity < 0):
        if kind == 'correction':
            raise StockError(f'Корректировка: ненулевое целое количество от −{MAX_QUANTITY} до {MAX_QUANTITY}.')
        raise StockError(f'Количество: положительное целое число до {MAX_QUANTITY}.')
    return {'sku':normalize_sku(values['sku']), 'date':normalize_date(values['date']), 'kind':kind,
            'quantity':quantity,'reference':normalize_reference(values['reference']),
            'note':normalize_note(values.get('note',''),required=kind=='correction')}


def _movement_values(values):
    return {field:values[field] for field in MOVEMENT_FIELDS if field in values}


def reference_key(movement):
    """Canonical scoped idempotency key (requires normalized movement values)."""
    return movement['sku'], unicodedata.normalize('NFC', movement['reference'].casefold())


def movement_content(movement):
    """Compare all fields of normalized events except display reference casing."""
    return tuple(movement[field] for field in ('sku','date','kind','quantity','note'))


def plan_import(existing, incoming):
    """Classify exact repeats and conflicting source keys before any writes."""
    if not isinstance(existing,(list,tuple)) or not isinstance(incoming,(list,tuple)):
        raise StockError('Ожидаются два списка движений.')
    if len(incoming) > MAX_IMPORT_ROWS:
        raise StockError(f'За один импорт допускается до {MAX_IMPORT_ROWS} строк.')
    seen = {}
    for raw in existing:
        if not isinstance(raw,dict):
            raise StockError('Сохранённое движение имеет неверный формат.')
        item = normalize_movement(_movement_values(raw))
        key = reference_key(item)
        if key in seen:
            raise StockError(f'Артикул {item["sku"]}: повтор источника в журнале.',code='source-conflict')
        seen[key] = movement_content(item)
    added, rows = [], []
    for raw in incoming:
        item = normalize_movement(raw)
        key, content = reference_key(item), movement_content(item)
        if key in seen:
            if seen[key] != content:
                raise StockError(f'Артикул {item["sku"]}: этот источник уже содержит другое движение.',code='source-conflict')
            rows.append({**item,'status':'duplicate'})
        else:
            seen[key] = content
            added.append(item)
            rows.append({**item,'status':'added'})
    return {'total':len(rows),'added':added,'duplicates':len(rows)-len(added),'rows':rows}


def _validated_timeline(products, movements):
    """Validate catalogue, source/sequence identities and return ordered rows."""
    if not isinstance(products,(list,tuple)) or not isinstance(movements,(list,tuple)):
        raise StockError('Товары и движения должны быть списками.')
    if len(products) > MAX_PRODUCTS or len(movements) > MAX_MOVEMENTS:
        raise StockError('Превышено допустимое число товаров или движений.')
    catalog = {}
    for raw in products:
        product = normalize_product(raw)
        sku = product['sku']
        if sku in catalog:
            raise StockError('Артикул в каталоге повторяется.')
        catalog[sku] = product

    sequences, sources, timeline = set(), set(), []
    for raw in movements:
        if not isinstance(raw,dict):
            raise StockError('Сохранённое движение имеет неверный формат.')
        row = normalize_movement(_movement_values(raw))
        sequence = raw.get('sequence')
        if type(sequence) is not int or not 1 <= sequence <= MAX_MOVEMENTS or sequence in sequences:
            raise StockError('В журнале повторяется или повреждён номер движения.')
        if row['sku'] not in catalog:
            raise StockError(f'Артикул {row["sku"]} не зарегистрирован в каталоге.')
        source = reference_key(row)
        if source in sources:
            raise StockError(f'Артикул {row["sku"]}: повтор источника в журнале.',code='source-conflict')
        sequences.add(sequence)
        sources.add(source)
        timeline.append((row['date'],sequence,row,raw.get('id')))
    if sequences != set(range(1,len(timeline)+1)):
        raise StockError('В журнале нарушена непрерывная последовательность номеров движений.')

    return catalog, sorted(timeline, key=lambda item: (item[0],item[1]))


def _transitions(catalog, timeline):
    """One stock reducer. Every projection traverses every historical prefix."""
    balance = dict.fromkeys(catalog,0)
    for day, sequence, row, ident in timeline:
        sku = row['sku']
        delta = -row['quantity'] if row['kind']=='sale' else row['quantity']
        before = balance[sku]
        after = before+delta
        if after < 0:
            raise StockError(f'Артикул {sku}: движение {day} оставило бы отрицательный остаток.',code='overdraw')
        balance[sku] = after
        yield day, sequence, row, ident, delta, before, after


def inventory_balances(products, movements, date=None):
    """Read canonical catalogue plus inclusive and all-known balances in one pass."""
    chosen = None if date is None else normalize_date(date)
    catalog, timeline = _validated_timeline(products,movements)
    cutoff = dict.fromkeys(catalog,0)
    current = cutoff.copy()
    for day, _, row, _, _, _, after in _transitions(catalog,timeline):
        sku = row['sku']
        current[sku] = after
        if chosen is None or day <= chosen:
            cutoff[sku] = after
    return chosen, catalog, cutoff, current


def replay(products, movements, date=None):
    """Validate all timeline prefixes; expose inclusive as-of or all-known balances."""
    chosen, catalog, cutoff, _ = inventory_balances(products,movements,date)
    rows = []
    for sku in sorted(catalog):
        product, on_hand = catalog[sku], cutoff[sku]
        shortfall = max(0,product['reorderAt']-on_hand)
        rows.append({**product,'onHand':on_hand,'reorder':shortfall>0,'advisoryQuantity':shortfall})
    return {'date':chosen,'rows':rows}


def trace(products, movements, sku, date=None, offset=0, limit=25):
    """Read one SKU's ordered transitions, sliced after resolving true balances."""
    sku = normalize_sku(sku)
    chosen = None if date is None else normalize_date(date)
    if type(offset) is not int or not 0 <= offset <= MAX_MOVEMENTS:
        raise StockError(f'Смещение: целое число от 0 до {MAX_MOVEMENTS}.')
    if type(limit) is not int or not 1 <= limit <= MAX_TRACE_LIMIT:
        raise StockError(f'Размер страницы: целое число от 1 до {MAX_TRACE_LIMIT}.')
    catalog, timeline = _validated_timeline(products,movements)
    if sku not in catalog:
        raise StockError('Для истории выберите зарегистрированный товар.')
    on_hand, total, rows, ids = 0, 0, [], set()
    for day, sequence, row, ident, delta, before, after in _transitions(catalog,timeline):
        if row['sku'] != sku or (chosen is not None and day > chosen):
            continue
        if not isinstance(ident,str) or _STORED_ID.fullmatch(ident) is None or ident in ids:
            raise StockError('В истории повреждён или повторяется идентификатор движения.')
        ids.add(ident)
        if offset <= total < offset+limit:
            rows.append({'id':ident,'sequence':sequence,'date':day,'kind':row['kind'],'quantity':row['quantity'],
                         'delta':delta,'before':before,'after':after,'reference':row['reference'],'note':row['note']})
        total += 1
        on_hand = after
    return {'sku':sku,'name':catalog[sku]['name'],'date':chosen,'onHand':on_hand,
            'total':total,'offset':offset,'limit':limit,'rows':rows}


def parse_csv(raw):
    """Read an entire bounded UTF-8 movement file, not just valid rows."""
    if not isinstance(raw,(str,bytes)) or len(raw)>MAX_CSV_BYTES:
        raise StockError('CSV должен быть текстом UTF-8 не больше 1 МиБ.')
    try:
        if isinstance(raw,bytes):
            raw = raw.decode('utf-8-sig')
        else:
            if len(raw.encode('utf-8'))>MAX_CSV_BYTES:
                raise StockError('CSV должен быть текстом UTF-8 не больше 1 МиБ.')
            raw = raw.removeprefix('\ufeff')
    except UnicodeError:
        raise StockError('CSV не удалось прочитать в UTF-8.') from None
    reader = csv.reader(io.StringIO(raw,newline=''),delimiter=',',strict=True)
    try:
        headers = [field.strip().lower() for field in next(reader,[])]
        allowed = set(MOVEMENT_FIELDS)
        if not set(MOVEMENT_FIELDS[:-1]) <= set(headers) <= allowed or len(headers)!=len(set(headers)):
            raise StockError('Заголовок CSV: sku,date,kind,quantity,reference и необязательный note.')
        output = []
        for fields in reader:
            if not fields:
                continue
            if len(output) >= MAX_IMPORT_ROWS:
                raise StockError(f'CSV содержит больше {MAX_IMPORT_ROWS} движений.')
            if len(fields)!=len(headers):
                raise StockError(f'CSV, строка {reader.line_num}: число значений не совпадает с заголовком.')
            row = dict(zip(headers,fields))
            numeric = row['quantity'].strip()
            if _CSV_INTEGER.fullmatch(numeric) is None:
                raise StockError(f'CSV, строка {reader.line_num}: количество должно быть целым числом.')
            row['quantity'] = int(numeric)
            try:
                output.append(normalize_movement(row))
            except StockError as error:
                raise StockError(f'CSV, строка {reader.line_num}: {error}',code=error.code) from None
    except csv.Error:
        raise StockError(f'CSV, строка {reader.line_num}: проверьте кавычки и размеры полей.') from None
    return output


def _sheet_text(value):
    head = next((c for c in value if not c.isspace() and unicodedata.category(c)!='Cf'),'')
    return "'"+value if head and head in '=+-@−' else value


def export_csv(snapshot):
    """CSV snapshot (not interchange or backup); guard sheet-interpreted text."""
    target = io.StringIO(newline='')
    writer = csv.writer(target,lineterminator='\r\n')
    writer.writerow(SNAPSHOT_FIELDS)
    for row in snapshot['rows']:
        writer.writerow((snapshot['date'] or '',row['sku'],_sheet_text(row['name']),row['reorderAt'],
                         row['onHand'],'true' if row['reorder'] else 'false',row['advisoryQuantity']))
    return '\ufeff'+target.getvalue()
