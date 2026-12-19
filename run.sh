#!/bin/sh
# Run the extracted, single-user Stockroom Replay from its own folder.
set -eu

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

case "$0" in
    /*) launcher=$0 ;;
    *) launcher=$PWD/$0 ;;
esac
[ ! -L "$launcher" ] || fail 'Откройте сам сценарий run.sh в распакованной папке, а не ссылку на него.'
base=$(CDPATH= cd -P "$(dirname "$launcher")" && pwd -P) ||
    fail 'Не удалось открыть папку Stockroom Replay.'
[ -f "$base/server.py" ] && [ -f "$base/assets/index.html" ] ||
    fail 'Распакуйте ZIP целиком. Рядом с run.sh должны быть server.py и папка assets.'

python=$(command -v python3) ||
    fail 'Установите Python 3.9 или новее. Сценарий сам ничего не устанавливает.'
os_name=$(uname -s)
if [ "$os_name" = Darwin ] && [ "$python" = /usr/bin/python3 ] &&
    ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
    fail 'Системный Python недоступен. Укажите установленный Python 3.9+ в PATH.'
fi
"$python" -B -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' ||
    fail 'Нужен работающий Python 3.9 или новее.'

case "${1:-}" in
    inspect-backup|restore-backup|--help|-h)
        exec "$python" -B "$base/server.py" "$@"
        ;;
esac
for argument in "$@"; do
    case "$argument" in --db|--db=*|--data|--data=*)
        exec "$python" -B "$base/server.py" --port 0 "$@" ;;
    esac
done
case "${XDG_DATA_HOME:-}" in
    /*) ledger_home=$XDG_DATA_HOME/stockroom-replay ;;
    *)
        [ -n "${HOME:-}" ] || fail 'Не найдена домашняя папка. Укажите файл через python3 server.py --db FILE.'
        if [ "$os_name" = Darwin ]; then
            ledger_home="$HOME/Library/Application Support/Stockroom Replay"
        else
            ledger_home=$HOME/.local/share/stockroom-replay
        fi
        ;;
esac
umask 077
mkdir -p "$ledger_home" || fail 'Не удалось подготовить отдельную папку данных.'
exec "$python" -B "$base/server.py" --port 0 --db "$ledger_home/workspace.json" "$@"
