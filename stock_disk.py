"""Private atomic file storage, non-clobbering copy restore, one writer."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile


class DiskError(RuntimeError):
    """Readable local storage error, never a path or a raw workspace value."""


def marker(entry):
    if not stat.S_ISREG(entry.st_mode):
        raise DiskError("Рабочий JSON должен быть обычным файлом, не ссылкой или папкой.")
    return entry.st_dev, entry.st_ino, entry.st_size, entry.st_mtime_ns


class WorkspaceDisk:
    def __init__(self, path, max_bytes):
        target = Path(path).absolute()
        if not target.parent.is_dir():
            raise DiskError("Папка рабочего файла не найдена. Сначала создайте её.")
        self.path = target.parent.resolve() / target.name
        self.max_bytes = max_bytes
        self._mark = None
        self._fd = None
        sidecar = self.path.with_name(self.path.name + ".lock")
        if sidecar.is_symlink():
            raise DiskError("Файл блокировки не может быть ссылкой.")
        try:
            self._fd = os.open(sidecar, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
            marker(os.fstat(self._fd))
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self._fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except PermissionError as exc:
            self.close()
            raise DiskError("Нет права открыть рабочую папку для записи. Выберите доступную папку.") from exc
        except (OSError, DiskError) as exc:
            self.close()
            raise DiskError("Рабочий файл уже открыт другим экземпляром или недоступен.") from exc

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def _entry(self):
        try:
            return self.path.lstat()
        except FileNotFoundError:
            return None

    def load(self):
        if self._fd is None:
            raise DiskError("Рабочий JSON закрыт.")
        if self.path.is_symlink():
            raise DiskError("Рабочий JSON не может быть ссылкой.")
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            try:
                fd = os.open(self.path, flags)
            except FileNotFoundError:
                return None
            with os.fdopen(fd, "rb") as file:
                before = marker(os.fstat(file.fileno()))
                if before[2] > self.max_bytes:
                    raise DiskError("Рабочий JSON слишком большой. Исходный файл не изменён.")
                raw = file.read(self.max_bytes + 1)
                after = marker(os.fstat(file.fileno()))
            live = self._entry()
            if live is None or before != after or after != marker(live):
                raise DiskError("Рабочий JSON изменился во время чтения. Повторите запуск.")
            if len(raw) > self.max_bytes:
                raise DiskError("Рабочий JSON слишком большой. Исходный файл не изменён.")
            self._mark = after
            return raw
        except PermissionError as exc:
            raise DiskError("Нет прав на чтение рабочего JSON. Откройте доступную копию.") from exc
        except OSError as exc:
            raise DiskError("Не удалось прочитать рабочий JSON. Исходный файл не изменён.") from exc

    def _check(self):
        if self._fd is None:
            raise DiskError("Рабочий JSON закрыт.")
        try:
            entry = self._entry()
            current = None if entry is None else marker(entry)
        except OSError as exc:
            raise DiskError("Рабочий файл недоступен на диске. Изменения не записаны.") from exc
        if current != self._mark:
            raise DiskError("Рабочий JSON изменился на диске. Остановите программу и проверьте копию.")
        if entry is not None and (not (entry.st_mode & 0o222) or not os.access(self.path, os.W_OK)):
            raise DiskError("Рабочий JSON доступен только для чтения. Откройте копию с правом записи.")

    def write(self, payload, *, only_new=False):
        if len(payload) > self.max_bytes:
            raise DiskError("Рабочий JSON достиг предельного размера. Изменения не записаны.")
        temporary = None
        try:
            self._check()
            if only_new and self._mark is not None:
                raise DiskError("Этот файл уже существует. Выберите новое имя; исходный файл не изменён.")
            with tempfile.NamedTemporaryFile(mode="wb", prefix=".stockroom-replay-", dir=self.path.parent,
                                             delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            new_marker = marker(temporary.lstat())
            self._check()
            if only_new:
                try:
                    os.link(temporary, self.path)
                except FileExistsError as exc:
                    raise DiskError("Этот файл уже существует. Выберите новое имя; исходный файл не изменён.") from exc
            else:
                os.replace(temporary, self.path)
            self._mark = new_marker
            self._sync()
        except OSError as exc:
            raise DiskError("Не удалось записать рабочий JSON. Проверьте права и свободное место.") from exc
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _sync(self):
        if os.name == "nt":
            return
        try:
            fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            # At this point the replacement has committed already.
            pass


def read_candidate(path, max_bytes):
    try:
        path = Path(path)
        # Read an ordinary bounded file; don't follow a moving target or block on a FIFO.
        if path.is_symlink():
            raise DiskError("Копия не может быть ссылкой.")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as file:
            before = marker(os.fstat(file.fileno()))
            if before[2] > max_bytes:
                raise DiskError("Копия превышает допустимый размер.")
            payload = file.read(max_bytes + 1)
            after = marker(os.fstat(file.fileno()))
        if len(payload) > max_bytes or before != after:
            raise DiskError("Размер копии слишком большой или файл изменился во время чтения.")
        return payload
    except OSError as exc:
        raise DiskError("Не удалось открыть выбранную копию. Проверьте путь и права.") from exc
