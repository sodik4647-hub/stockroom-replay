# Проверка Stockroom Replay

Проверки поднимают реальный локальный сервер на случайном порту. Склад, партии, ссылки и заметки вымышлены; рабочий журнал в тесты не передаётся.

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

Для обязательного прогона интерфейса используйте Python с Playwright и установленный Chromium:

```sh
SR_REQUIRE_BROWSER=1 SR_CHROMIUM="/path/to/chromium" \
  python3 -B -m unittest discover -s tests -p 'test_*.py' -v
```

Без `SR_REQUIRE_BROWSER=1` браузерные проверки могут быть пропущены, если Chromium или Playwright недоступны. Пропущенная проверка не засчитывается как успешная. `SR_SERVER_PYTHON` выбирает версию Python именно для проверяемого отдельно сервера, а `SR_SCREENSHOTS` сохраняет снимки вымышленных окон в указанную папку.
