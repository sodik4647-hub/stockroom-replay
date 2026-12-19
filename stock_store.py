"""Private inventory state, atomic writes and deterministic chronological replay."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import re
import secrets
from threading import RLock

from stock_data import (
    MAX_MOVEMENTS, MAX_PRODUCTS, StockError, normalize_date, normalize_movement,
    normalize_product, parse_csv, plan_import, reference_key, replay,
)
from stock_disk import DiskError, WorkspaceDisk

MAX_BACKUP_BYTES = 12 * 1024 * 1024
MAX_REVISION = 9_007_199_254_740_991
SCHEMA = 1
MOVE_FIELDS = frozenset({"sku", "date", "kind", "quantity", "reference", "note"})
PRODUCT_FIELDS = frozenset({"sku", "name", "reorderAt"})
ID = re.compile("[0-9a-f]{32}", re.ASCII)


class Rejected(RuntimeError):
    """Expected conflict with the live workspace."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def unique_object(rows):
    result = {}
    for key, value in rows:
        if key in result:
            raise ValueError("Repeated JSON key")
        result[key] = value
    return result


def no_constant(_):
    raise ValueError("Non-finite JSON number")


def empty_state():
    return {"schema": SCHEMA, "revision": 0, "products": [], "movements": []}


def _integer_revision(value):
    if type(value) is not int or not 0 <= value <= MAX_REVISION:
        raise StockError("Ревизия должна быть допустимым целым числом.")
    return value


def _fields(row, expected, message):
    if not isinstance(row, dict) or set(row) != expected:
        raise StockError(message)


def _rows(rows, limit, message):
    if not isinstance(rows, list) or len(rows) > limit:
        raise StockError(message)
    return rows


def _move_values(row):
    return {key: row[key] for key in ("sku", "date", "kind", "quantity", "reference", "note")}


def validate_state(raw):
    """Validate identities and every historical stock prefix before accepting a file."""
    _fields(raw, {"schema", "revision", "products", "movements"}, "Некорректный формат рабочего JSON.")
    if type(raw["schema"]) is not int or raw["schema"] != SCHEMA:
        raise StockError("Эта версия рабочего JSON не поддерживается.")
    revision = _integer_revision(raw["revision"])
    products = []
    sku_ids = set()
    for entry in _rows(raw["products"], MAX_PRODUCTS, "В копии слишком много позиций каталога."):
        _fields(entry, PRODUCT_FIELDS, "В копии повреждена позиция каталога.")
        product = normalize_product(entry)
        if product["sku"] in sku_ids:
            raise StockError("В копии повторяется код товара.")
        sku_ids.add(product["sku"])
        products.append(product)
    movements, used_ids, references = [], set(), set()
    for sequence, entry in enumerate(_rows(raw["movements"], MAX_MOVEMENTS, "В копии слишком много движений."), 1):
        _fields(entry, MOVE_FIELDS | {"id", "sequence"}, "В копии повреждена строка журнала.")
        ident, order = entry["id"], entry["sequence"]
        if not isinstance(ident, str) or not ID.fullmatch(ident) or ident in used_ids:
            raise StockError("В копии повреждён или повторяется идентификатор движения.")
        if type(order) is not int or order != sequence:
            raise StockError("В копии нарушен порядок записи движений.")
        movement = normalize_movement(_move_values(entry))
        key = reference_key(movement)
        if key in references:
            raise StockError("В копии повторяется источник движения.")
        used_ids.add(ident)
        references.add(key)
        movements.append({"id": ident, "sequence": sequence, **movement})
    if revision < len(products) or (not products and (movements or revision)):
        raise StockError("Ревизия не соответствует содержимому копии.")
    replay(products, movements)
    return {"schema": SCHEMA, "revision": revision, "products": products, "movements": movements}


def encode_backup(state):
    return json_bytes(state) + b"\n"


def decode_backup(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_BACKUP_BYTES:
        raise StockError("Размер рабочего JSON превышает предел.")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object, parse_constant=no_constant)
    except (ValueError, RecursionError) as exc:
        raise StockError("Рабочий JSON не удалось прочитать в UTF-8.") from exc
    return validate_state(value)


def inspect_summary(state):
    rows = replay(state["products"], state["movements"])["rows"]
    return {"schema":state["schema"], "revision":state["revision"], "productCount":len(state["products"]),
            "movementCount":len(state["movements"]), "totalOnHand":sum(row["onHand"] for row in rows),
            "reorderCount":sum(row["reorder"] for row in rows)}


class StockStore:
    """Compare-and-set updates; no state appears in memory until a disk commit succeeds."""
    def __init__(self, path):
        self._lock = RLock()
        self._nonce = secrets.token_bytes(32)
        self._disk = WorkspaceDisk(path, MAX_BACKUP_BYTES)
        try:
            raw = self._disk.load()
            self._state = empty_state() if raw is None else decode_backup(raw)
            self._snapshot = replay(self._state["products"], self._state["movements"])
        except StockError as exc:
            self._disk.close()
            raise DiskError("Рабочий JSON не прошёл проверку. Исходный файл не изменён. Проверьте копию.") from exc
        except BaseException:
            self._disk.close()
            raise

    def close(self):
        with self._lock:
            self._disk.close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _checked(self, revision):
        if _integer_revision(revision) != self._state["revision"]:
            raise Rejected("stale", "Рабочий журнал уже изменился. Обновите данные и повторите действие.")

    def _public(self):
        return copy.deepcopy({**self._state,"snapshot":self._snapshot})

    def get(self):
        with self._lock:
            return self._public()

    def _commit(self, *, products=None, movements=None, snapshot=None):
        revision = self._state["revision"] + 1
        if revision > MAX_REVISION:
            raise DiskError("Исчерпан диапазон ревизий рабочего файла.")
        products = self._state["products"] if products is None else products
        movements = self._state["movements"] if movements is None else movements
        if snapshot is None:
            snapshot = replay(products, movements)
        state = {"schema": SCHEMA, "revision": revision, "products": products, "movements": movements}
        self._disk.write(encode_backup(state))
        self._state, self._snapshot = state, snapshot

    def put_product(self, revision, **values):
        with self._lock:
            self._checked(revision)
            product = normalize_product(values)
            products = self._state["products"]
            index = next((i for i,row in enumerate(products) if row["sku"] == product["sku"]), None)
            if index is None:
                if len(products) >= MAX_PRODUCTS:
                    raise StockError("Достигнут предел позиций каталога.")
                self._commit(products=products+[product])
            elif products[index] != product:
                self._commit(products=products[:index]+[product]+products[index+1:])
            return self._public()

    def _plan(self, incoming):
        recorded = self._state["movements"]
        plan = plan_import([_move_values(row) for row in recorded], incoming)
        if len(recorded) + len(plan["added"]) > MAX_MOVEMENTS:
            raise StockError("Достигнут предел движений рабочего журнала.")
        skus = {row["sku"] for row in self._state["products"]}
        if any(row["sku"] not in skus for row in plan["rows"]):
            raise StockError("Для одного из движений товар не найден. Сначала добавьте его в каталог.")
        prospective = recorded + [
            {"sequence":sequence, **row}
            for sequence,row in enumerate(plan["added"],len(recorded)+1)
        ]
        snapshot = replay(self._state["products"], prospective)
        counts = {"total":plan["total"], "added":len(plan["added"]), "duplicates":plan["duplicates"]}
        return prospective,snapshot,counts,plan["rows"]

    def _apply(self, prospective, snapshot, added):
        if not added:
            return self._public()
        start = len(self._state["movements"])
        ids = {row["id"] for row in self._state["movements"]}
        new = []
        for row in prospective[start:]:
            ident = secrets.token_hex(16)
            while ident in ids:
                ident = secrets.token_hex(16)
            ids.add(ident)
            new.append({"id":ident, **row})
        self._commit(movements=prospective[:start]+new,snapshot=snapshot)
        return self._public()

    def movement(self, revision, **values):
        with self._lock:
            self._checked(revision)
            prospective,snapshot,report,_ = self._plan([normalize_movement(values)])
            return self._apply(prospective,snapshot,report["added"])

    def _confirmation(self, revision, payload, domain="stockroom-import-v1"):
        return hmac.new(self._nonce,json_bytes([domain,revision,payload]),hashlib.sha256).hexdigest()

    def _matches_confirmation(self, token, revision, payload, domain="stockroom-import-v1"):
        return (isinstance(token,str) and re.fullmatch("[a-f0-9]{64}",token) is not None and
                hmac.compare_digest(self._confirmation(revision,payload,domain),token))

    def preview_import(self, revision, csv):
        with self._lock:
            self._checked(revision)
            incoming = parse_csv(csv)
            _,_,report,rows = self._plan(incoming)
            return {"revision":revision, "preview":{**report,"rows":rows}, "confirmation":self._confirmation(revision,incoming)}

    def commit_import(self, revision, csv, confirmation):
        with self._lock:
            self._checked(revision)
            incoming = parse_csv(csv)
            if not self._matches_confirmation(confirmation,revision,incoming):
                raise Rejected("preview-required","Сначала проверьте именно этот CSV в предпросмотре.")
            prospective,snapshot,report,_ = self._plan(incoming)
            return {**self._apply(prospective,snapshot,report["added"]), "report":report}

    def _count_plan(self, normalized):
        from stock_count import plan_count

        outcome = plan_count(self._state["products"],self._state["movements"],normalized)
        preview = outcome["preview"]
        prospective,snapshot,report,_ = self._plan(outcome["movements"])
        if report["added"] != preview["adjusted"] or report["duplicates"]:
            raise StockError("Не удалось однозначно сверить корректировки пересчёта.")
        return preview,prospective,snapshot

    def preview_count(self, revision, **values):
        from stock_count import normalize_count

        with self._lock:
            self._checked(revision)
            payload = normalize_count(values)
            preview,_,_ = self._count_plan(payload)
            return {"revision":revision,"preview":preview,
                    "confirmation":self._confirmation(revision,payload,"stockroom-count-v1")}

    def commit_count(self, revision, confirmation, **values):
        from stock_count import normalize_count

        with self._lock:
            self._checked(revision)
            payload = normalize_count(values)
            if not self._matches_confirmation(confirmation,revision,payload,"stockroom-count-v1"):
                raise Rejected("preview-required","Сначала проверьте именно этот пересчёт в предпросмотре.")
            preview,prospective,snapshot = self._count_plan(payload)
            report = {key:preview[key] for key in ("total","adjusted","unchanged")}
            return {**self._apply(prospective,snapshot,preview["adjusted"]),"report":report}

    def snapshot(self, revision, date=None):
        with self._lock:
            self._checked(revision)
            if date is None:
                result=self._snapshot
            else:
                result=replay(self._state["products"],self._state["movements"], normalize_date(date))
            return {"revision":revision,"snapshot":copy.deepcopy(result)}

    def inventory_trace(self, revision, sku, date=None, offset=0, limit=25):
        from stock_data import trace

        with self._lock:
            self._checked(revision)
            result = trace(self._state["products"],self._state["movements"],sku,date,offset,limit)
            return {"revision":revision,"trace":result}

    def inventory_period(self, revision, fromDate, toDate, sku=None):
        from stock_period import build_period

        with self._lock:
            self._checked(revision)
            period = build_period(self._state["products"],self._state["movements"],fromDate,toDate,sku)
            return {"revision":revision,"period":period}

    def backup(self):
        with self._lock:
            return encode_backup(self._state)
