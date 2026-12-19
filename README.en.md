# Stockroom Replay

[Русский](README.md) · English

A local stock journal for a small workshop. Record receipts, sales, customer returns, and corrections without rewriting old entries. Look up stock as of a date, trace a single SKU, or reconcile opening and closing stock for a period. A low-stock hint shows the gap to a threshold, not a purchase recommendation. The app does not contact suppliers, place orders, or send files.

## Run locally

Install Python 3.9 or newer if it is not already available. From the extracted folder on Linux or macOS:

```sh
sh ./run.sh
```

Open the printed `http://127.0.0.1:…` address in a browser on the same computer. Stop the app with Ctrl+C. The launcher stores the journal outside the source folder. The port can change on restart. Do not expose the server to the internet or run two instances against one journal. The app needs no extra Python packages or account.

## Try the paper workshop demo

These commands restore a separate copy of the bundled synthetic journal. They do not overwrite an existing file.

```sh
mkdir -p "$HOME/Stockroom Replay Examples"
python3 server.py inspect-backup examples/paper-workshop-demo-backup.json
python3 server.py restore-backup examples/paper-workshop-demo-backup.json --db "$HOME/Stockroom Replay Examples/Workshop demo.json"
python3 server.py --db "$HOME/Stockroom Replay Examples/Workshop demo.json" --port 0
```

If the destination already exists, choose a new filename in both the restore and start commands.

The interface is in Russian. In the demo, open **Отчёт за период**, choose **31 Dec 2026** in **С даты** (From), **4 Jan 2027** in **По дату** (Through), and select `NOTE-A` under **Позиция (SKU)**. The date pickers follow your browser locale. Click **Показать отчёт** (Show report). Opening stock (**На начало**) is **12**. The report shows **5** sold, **2** returned, and a downward correction of **3**. Closing stock (**На конец**) is **6**: `12 − 5 + 2 − 3 = 6`. Both dates are inclusive. The receipt of 12 is part of opening stock because it occurred before the first day of this period.

| In English | Control in the interface |
| --- | --- |
| Add a SKU; record a movement | Добавить позицию; Записать операцию |
| Stock as of a date | Остатки → Срез на дату |
| Trace a SKU | История позиции → Показать историю |
| Show or export a period | Отчёт за период → Показать отчёт → Скачать этот период (CSV) |
| Check and confirm a physical count | Пересчёт → Проверить расхождения → Записать корректировки |
| Check and import movement CSV | Импорт → Проверить CSV → Добавить проверенные записи |
| Download a journal backup | Экспорт и копии → Скачать копию JSON |

## Which file do I need?

- **Snapshot CSV** lists quantities at the selected date, not the movements that produced them. **Period CSV** lists opening stock, movement totals, and closing stock for a date range. Neither is a backup or an import file. Neither includes movement IDs, references, or notes, but SKU names and quantities may still be sensitive.
- **Movement CSV** imports events after preview and confirmation. See [the demo import file](examples/paper-movements.csv) for columns. Receipts, sales, and returns use positive whole numbers; sales subtract them. Corrections need a nonzero signed whole number and a reason. References are case-insensitive within each SKU. Exact repeats are skipped; conflicts and a negative historical balance reject the batch. Replay follows the movement date, then recording order within each day, so a late entry appears at its date.
- **Journal JSON** contains the complete catalogue and event history, including references and notes. It is not encrypted. Keep it private. `inspect-backup` checks a downloaded copy. `restore-backup … --db NEWFILE` creates a separate journal, which you can open by starting the server with that path. Do not commit working data to a repository.

## Tests and verification

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
SR_REQUIRE_BROWSER=1 SR_CHROMIUM=/path/to/chromium \
  python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

The second command requires Playwright and an installed Chromium; the app itself does not. The workflow was verified on Linux with Python 3.12 and Chromium, including a read-only install, restart, and restoring an isolated copy. No native macOS or Windows runtime check was performed. Stock advice does not account for demand, supplier lead times, or inventory in transit.
