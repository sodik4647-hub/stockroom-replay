# Stockroom Replay — local contract

Offline inventory journal. No orders, notifications, procurement or external visibility. Work and demo data are synthetic. Units are discrete, never floating point.

Run `python3 server.py --db FILE --port 0` (alias `--data`). Stdout first line `Stockroom Replay: http://127.0.0.1:<port>`. Only localhost. `run.sh` selects a separate default file in the user's data directory. No dependency installation. Same-origin trusted browser and CLI only.

## Data

Exact stored v1 workspace: `{schema:1,revision,products,movements}`. IDs, source rows, sequence and revision are carried through an exact canonical backup. `GET /api/state` adds computed `snapshot`; persistence omits it. All writes atomically compare current integer `revision`. Identical product updates, exact duplicate movements, and all-duplicate imports are deliberate no-ops. Products can update display name/reorder threshold but a SKU never auto-created, renamed, or deleted. Movement rows are append-only and never edited/deleted after commit.

- Product: `{sku,name,reorderAt}`; SKU 1–32 ASCII letters/digits/period/underscore/hyphen, first alphanumeric, canonical uppercase. Name up to 120 Unicode characters, required, NFC. Reorder threshold integer 0..1000000.
- Input movement: `{sku,date,kind,quantity,reference,note}`. Date is canonical local calendar `YYYY-MM-DD` (inclusive as-of, no UTC conversion). Kind is `receipt`, `sale`, `customer_return`, or `correction`. Receipt/sale/customer return have positive integer quantity up to 100000; sale deducts. Correction uses signed, nonzero integer magnitude up to 100000 and a required note explaining the discrepancy. Note otherwise may be empty; cap 240 Unicode chars. Required `reference` cap 120; repeated refs distinguished by normalized reference casefold within a SKU. Exact repeat means same normalized SKU/date/kind/quantity/note and identity reference (the first display spelling is kept). Same reference with different content is a conflict, not a way to rewrite.
- Persisted movement adds stable lowercase hex32 `id` and monotonic `sequence` equal to append position starting 1. Replay groups date and sequence, sorted `(date,sequence)`; same day retains append order. Even backdated receipts/sales/corrections must leave every historical prefix nonnegative; as-of read never writes.
- Limits: 500 products, 5000 movements, 500 CSV file rows and ≤1 MiB UTF-8 encoded CSV. CSV columns `sku,date,kind,quantity,reference,note`: first five required; optional note column; optional UTF-8 BOM; malformed row, conflicting canonical identity, unknown SKU or impossible stock rejects the whole batch. No external fetch.
- Snapshot `{date:null|string,rows:[{sku,name,reorderAt,onHand,reorder,advisoryQuantity}]}`. Sort rows by SKU. Date null/missing means all recorded movements (including future-dated if present). An explicit date includes that day, even if future. Display names/reorder thresholds use current catalogue; movement quantities are replayed as of date. Reorder means stock strictly below the threshold; equality is sufficient and a zero threshold opts out. Advisory units are `max(0,reorderAt-onHand)`, never a purchase. New registered SKU with no movements shows zero.

## Transport

| Method | Path | Input | Success |
| --- | --- | --- | --- |
| GET | /api/state | none | v1 state + snapshot of all movements |
| PUT | /api/products | `{revision,sku,name,reorderAt}` | state; upsert one stable SKU |
| POST | /api/movements | `{revision,sku,date,kind,quantity,reference,note}` | state; append one or exact repeat no-op |
| POST | /api/snapshot | `{revision,date?,format?}` | default JSON `{revision,snapshot}` or `format:"csv"` attachment `stockroom-snapshot.csv` |
| POST | /api/import/preview | `{revision,csv}` | `{revision,preview:{total,added,duplicates,rows:[{sku,date,kind,quantity,reference,note,status}]},confirmation}` |
| POST | /api/import | `{revision,csv,confirmation}` | state plus `report:{total,added,duplicates}`; one revision only when at least one new movement |
| GET | /api/backup | none | `stockroom-workspace.json` attachment, persisted v1 data, no computed fields |

Both CSV requests re-evaluate the exact revision and complete normalized rows; tokens are tied to the preview's rows and revision and invalidate after edit/restart. `status` is `added` or `duplicate` in preview; preview never creates persisted IDs or writes. Preview/commit validate all chronological prefixes, not just at end, including existing history after a backdate. Canonically equivalent CSV may match the same token; different order/fields/content or a stale revision is refused. Exact duplicate within file counts once as a new movement, then as duplicate; conflicting duplicate spoils the entire file. Oversized slots reject before a write.

Errors `{error,message}`. Invalid fields or unknown SKU 400 `invalid`; stale 409 `stale`; insufficient historical stock 409 `overdraw`; conflicting unique movement 409 `duplicate-conflict`; invalid/expired preview token 409 `preview-required`. Invalid MIME 415, body too large 413, storage unavailable 503. These operations never auto-fix input or silently accept partial imports.

`python3 server.py inspect-backup FILE` uses same strict validator as startup and prints `{schema,revision,productCount,movementCount,totalOnHand,reorderCount}`, no labels/SKUs/notes/refs. `python3 server.py restore-backup FILE --db NEWFILE` validates then writes new path only; no overwrite/mix/reset. Standard downloaded backups stay canonical byte-exact. Max backup 12 MiB, local read only, no shell side effects on original.

## Explain one SKU's stock (V2)

`POST /api/trace` reads `{revision,sku,date?,offset?,limit?}` at the exact current workspace revision. Canonical SKU must exist; date is optional ISO inclusive up to that local day (`null` or absent includes every recorded date). Offset is an integer 0..5000, default 0. Limit is an integer 1..100, default 25. Response:

```text
{revision,trace:{
  sku,name,date,onHand,total,offset,limit,
  rows:[{id,sequence,date,kind,quantity,delta,before,after,reference,note}]
}}
```

`total` is the count of eligible movements for this SKU before pagination; `onHand` covers the full chosen date scope, not just this page. Rows are sorted by calendar date and then original append sequence. `before` and `after` carry the authoritative stock from the start of that chronological journal, never restart at a page boundary; `delta=after-before` (sales negative, corrections retain their sign). A late earlier receipt changes the calculated ordering without modifying any stored ID or original event. A registered SKU or a page without movements returns an empty `rows` list. This projection uses the same validated transition logic as the stock snapshot. Product name comes from current catalogue. No other SKU's move or notes appear in output. SKU or bounds invalid: 400; revision stale: 409 `stale`. No writes, confirmation token, recalculation command or backup schema changes.

## Physical recount (V3)

`POST /api/count/preview` with `{revision,date,reference,note,items:[{sku,counted}]}` uses 1..50 distinct registered SKUs. The date is required ISO local calendar day, inclusive **after all recorded movements of that day**. `counted` is a JSON integer 0..500000000; reason `note` mandatory (≤240 Unicode characters), and audit `reference` mandatory (≤120). Every nonzero difference must fit one standard correction (signed magnitude ≤100000). Lowercase/NFC/outer-whitespace inputs normalize just as movement and catalogue inputs do.

```text
{revision,preview:{
  date,reference,total,adjusted,unchanged,
  rows:[{sku,name,expected,counted,delta,currentBefore,currentAfter}]
},confirmation}
```

Expected balance is replayed through the count date. `delta=counted-expected`. Current values are across all recorded dates, even future-dated moves; `currentAfter=currentBefore+delta` is proposed, not saved. Input order is retained. If any later historical prefix would become negative, preview fails 409 `overdraw` without generating tokens or proposing partial writes.

`POST /api/count` takes the same data plus `confirmation`. It verifies the exact revision and normalized ordered input, recomputes the entire count, checks chronology again, then atomically appends one ordinary `correction` per nonzero difference with its original SKU/date/reference/reason. Response is full state plus `report:{total,adjusted,unchanged}`. No differences means no writes/revision change. Old events and IDs are not rewritten; no resulting order or outside message. If a nonzero planned correction would reuse an existing reference for the same SKU, 409 `duplicate-conflict` even if other movement fields coincide. A zero delta does not create a record or reserve a reference.

Missing/edited/foreign/expired confirmation 409 `preview-required`. Confirmation is specific to count (CSV preview is not acceptable), ordered normalized input, current revision, and current server process. Other invalid values 400, stale revision 409 `stale`, all failure paths atomic. Backup remains exact schema 1: a recount adds ordinary immutable correction rows, with no stored draft or separate cycle-count table.

## Explain an inventory period (V4)

`POST /api/period` accepts required `{revision,fromDate,toDate}` and optional `{sku,format}`. Dates are strict local calendar days YYYY-MM-DD, `fromDate <= toDate`; each boundary is included in movement totals. Unknown/blank explicit SKU is invalid. If `sku` is missing or null, scope is the whole current catalogue sorted by canonical SKU; a registered but never moved item remains a zero row. An explicit SKU is normalized and yields only that row. No extra calendar span cap; ordinary 500 SKU/5000 movement limits still apply.

```text
{revision,period:{
  fromDate,toDate,sku:null|canonicalSKU,
  totals:{opening,received,sold,returned,correctionIn,correctionOut,closing,movementCount},
  rows:[{sku,name,opening,received,sold,returned,correctionIn,correctionOut,closing,movementCount}]
}}
```

All metrics are nonnegative integer unit counts. Opening is stock strictly before `fromDate`; closing is stock through `toDate`; movements beyond the window do not enter its metrics. Actual history still validates each chronological prefix through the same reducer as V1–V3. In each row and totals, `closing = opening + received - sold + returned + correctionIn - correctionOut`. Reductions are displayed as positive magnitudes in their separate columns; a correction isn't mistaken for a receipt or sale. `movementCount` counts only movements inside these bounds. Totals sum the corresponding columns over all scoped rows. The display name reflects the current catalogue.

`format` defaults to `"json"`; `"csv"` separately returns attachment `stockroom-period.csv` (UTF-8 BOM, `fromDate,toDate,sku,name,opening,received,sold,returned,correctionIn,correctionOut,closing,movementCount`; product names spreadsheet-literal as needed). There is no totals pseudo-SKU row. Neither representation includes individual references, notes, movement IDs, reorder advice, or any order/valuation. Both verify current exact revision without writes, including CSV; stale is 409 `stale`, invalid bounds/SKU/format 400. Prior snapshot/trace/backup fields unchanged.
