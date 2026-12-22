"""Резервные копии SQLite: Online Backup API, проверка, ротация и CLI.

Автоматическая копия создаётся планировщиком не чаще раза в сутки в
<каталог DB_PATH>/backups (в production — /data/backups), хранится 10
последних проверенных копий. Копия пишется во временный файл, проверяется
(integrity_check + основные таблицы) и только потом атомарно публикуется.
В логи не выводятся данные клиентов — только имена файлов и причины ошибок.

CLI:
    python -m backup create
    python -m backup list
    python -m backup verify ПУТЬ_К_КОПИИ
    python -m backup restore ПУТЬ_К_КОПИИ --target ПУТЬ_К_НОВОЙ_БАЗЕ
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import DB_PATH

UTC = timezone.utc

BACKUP_INTERVAL = timedelta(hours=24)
BACKUP_KEEP = 10
BACKUP_RETRY_AFTER = timedelta(minutes=15)

MAIN_TABLES = ("masters", "services", "schedules", "clients", "bookings", "blocks", "booking_reschedules")
# Обязательный состав любой копии, включая legacy до Stage 9.4 (Stage 9.4.1):
# booking_reschedules — таблица новой версии: отсутствие в старой копии не
# ошибка, при наличии она проверяется чтением, как и основные.
BASE_TABLES = ("masters", "services", "schedules", "clients", "bookings", "blocks")

_NAME_RE = re.compile(r"^salon-(\d{8}T\d{6}Z)(?:-\d+)?\.db$")


class BackupError(RuntimeError):
    pass


def is_file_db(db_path) -> bool:
    """Автоматические файловые копии отключены для :memory: и пустого пути."""
    text = str(db_path)
    return bool(text) and text != ":memory:"


def backup_dir_for(db_path) -> Path:
    return Path(db_path).parent / "backups"


def backup_timestamp(path: Path) -> datetime | None:
    match = _NAME_RE.match(path.name)
    if not match:
        return None
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def list_backups(backup_dir) -> list[Path]:
    """Проверенные копии по возрастанию даты; временные файлы не считаются."""
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return []
    return sorted(
        (p for p in backup_dir.glob("salon-*.db") if backup_timestamp(p) is not None),
        key=lambda p: p.name,
    )


def latest_backup(backup_dir) -> Path | None:
    backups = list_backups(backup_dir)
    return backups[-1] if backups else None


def _unique_name(backup_dir: Path, now: datetime) -> Path:
    base = backup_dir / f"salon-{now:%Y%m%dT%H%M%SZ}.db"
    candidate = base
    counter = 1
    while candidate.exists():
        candidate = base.with_name(f"{base.stem}-{counter}.db")
        counter += 1
    return candidate


def verify_backup(path) -> None:
    """Проверка копии в режиме только для чтения; файл не изменяется."""
    path = Path(path)
    if not path.is_file():
        raise BackupError(f"копия не найдена: {path.name}")
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise BackupError(f"копию нельзя открыть: {exc}") from exc
    try:
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as exc:
            raise BackupError(f"integrity_check не выполнен: {exc}") from exc
        if not result or result[0] != "ok":
            raise BackupError("integrity_check не пройден")
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing = [table for table in BASE_TABLES if table not in tables]
        if missing:
            raise BackupError("нет основных таблиц: " + ", ".join(sorted(missing)))
        present = [table for table in MAIN_TABLES if table in tables]
        for table in present:
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    finally:
        conn.close()


def _copy_database(db_path: Path, tmp: Path) -> None:
    """Online Backup API: отдельные подключения для источника и назначения."""
    source = sqlite3.connect(str(db_path), timeout=30)
    try:
        dest = sqlite3.connect(str(tmp))
        try:
            source.backup(dest)
            # Копия должна быть самодостаточной: без WAL-файла рядом.
            dest.execute("PRAGMA journal_mode=DELETE")
        finally:
            dest.close()
    finally:
        source.close()


def create_backup(db_path, backup_dir=None, now: datetime | None = None) -> Path:
    """Самодостаточная копия через Online Backup API + проверка + os.replace."""
    if not is_file_db(db_path):
        raise BackupError("автоматические копии доступны только для файловой БД")
    db_path = Path(db_path)
    if not db_path.is_file():
        raise BackupError("файл базы данных не найден")
    backup_dir = Path(backup_dir) if backup_dir else backup_dir_for(db_path)
    backup_dir.mkdir(parents=True, exist_ok=True)
    now = (now or datetime.now(UTC)).astimezone(UTC)
    final = _unique_name(backup_dir, now)
    tmp = final.with_name(final.name + ".tmp")
    try:
        # Существующее подключение SalonDB не трогаем.
        _copy_database(db_path, tmp)
        verify_backup(tmp)
        os.replace(tmp, final)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return final


def rotate_backups(backup_dir, keep: int = BACKUP_KEEP) -> list[Path]:
    """Удаляет лишние копии; запускать только после успешной новой копии."""
    backups = list_backups(backup_dir)
    removed = []
    for old in backups[:-keep] if keep > 0 else backups:
        old.unlink(missing_ok=True)
        removed.append(old)
    return removed


SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def target_sidecars(target) -> list[Path]:
    """Живые sidecar-файлы SQLite рядом с target (WAL/SHM/journal)."""
    return [
        sidecar
        for suffix in SIDECAR_SUFFIXES
        if (sidecar := Path(str(target) + suffix)).exists()
    ]


def restore_backup(source, target, overwrite: bool = False) -> Path:
    """Восстановление из проверенной копии; исходник не изменяется.

    Сначала копирует во временный файл, проверяет его и только потом
    атомарно заменяет target — частично восстановленной базы не остаётся.
    Fail-closed: если рядом с target есть sidecar-файлы (WAL/SHM/journal),
    восстановление отклоняется — иначе SQLite применил бы старый WAL и
    показал старые данные. Sidecar-файлы автоматически не удаляются: в них
    могут быть последние данные, не попавшие в основной файл.
    """
    source = Path(source)
    target = Path(target)
    verify_backup(source)
    if target.exists() and not overwrite:
        raise BackupError("файл назначения уже существует (нужен явный флаг перезаписи)")
    sidecars = target_sidecars(target)
    if sidecars:
        names = ", ".join(p.name for p in sidecars)
        raise BackupError(
            f"рядом с целевой базой есть sidecar-файлы ({names}): "
            "сохраните их в отдельное место и уберите из каталога target "
            "перед восстановлением"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        shutil.copyfile(source, tmp)
        verify_backup(tmp)
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return target


class AutoBackup:
    """Плановые копии: раз в сутки, backoff после ошибки, ротация после успеха."""

    def __init__(
        self,
        db_path,
        backup_dir=None,
        interval: timedelta = BACKUP_INTERVAL,
        keep: int = BACKUP_KEEP,
        retry_after: timedelta = BACKUP_RETRY_AFTER,
    ):
        self.db_path = db_path
        self.backup_dir = Path(backup_dir) if backup_dir else backup_dir_for(db_path)
        self.interval = interval
        self.keep = keep
        self.retry_after = retry_after
        self._last_attempt: datetime | None = None

    def due(self, now: datetime) -> bool:
        if self._last_attempt and now - self._last_attempt < self.retry_after:
            return False
        latest = latest_backup(self.backup_dir)
        if latest is None:
            return True
        return now - backup_timestamp(latest) >= self.interval

    async def backup_if_due(self, now: datetime | None = None) -> Path | None:
        """Копия при наступлении срока. Ошибка логируется и не роняет бота."""
        if not is_file_db(self.db_path):
            return None
        now = (now or datetime.now(UTC)).astimezone(UTC)
        if not self.due(now):
            return None
        self._last_attempt = now
        try:
            # Тяжёлая синхронная операция — вне event loop, polling не блокируем.
            path = await asyncio.to_thread(create_backup, self.db_path, self.backup_dir, now)
            await asyncio.to_thread(rotate_backups, self.backup_dir, self.keep)
        except Exception:
            logging.exception(
                "Резервное копирование не удалось; повтор не ранее чем через %s",
                self.retry_after,
            )
            return None
        logging.info("Создана резервная копия: %s", path.name)
        return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backup", description="Резервные копии базы салона"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "list"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--db", default=str(DB_PATH))
        cmd.add_argument("--dir", default=None)
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("path")
    p_restore = sub.add_parser("restore")
    p_restore.add_argument("path")
    p_restore.add_argument("--target", required=True)
    p_restore.add_argument("--force", action="store_true",
                           help="разрешить перезапись существующего файла")
    p_restore.add_argument("--yes", action="store_true",
                           help="подтвердить перезапись без интерактивного вопроса")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            directory = Path(args.dir) if args.dir else backup_dir_for(args.db)
            path = create_backup(args.db, directory)
            rotate_backups(directory)
            print(f"Создана и проверена копия: {path}")
        elif args.command == "list":
            directory = Path(args.dir) if args.dir else backup_dir_for(args.db)
            for path in list_backups(directory):
                stamp = backup_timestamp(path)
                print(f"{path.name}\t{path.stat().st_size} байт\t{stamp:%Y-%m-%d %H:%M:%S} UTC")
        elif args.command == "verify":
            verify_backup(args.path)
            print("Копия прошла проверку")
        elif args.command == "restore":
            target = Path(args.target)
            if target.exists() and args.force and not args.yes:
                answer = input(f"Перезаписать существующий файл {target}? Введите 'yes': ")
                if answer.strip() != "yes":
                    print("Отменено: перезапись не подтверждена.", file=sys.stderr)
                    return 1
            restore_backup(args.path, target, overwrite=args.force)
            print(f"Восстановлено: {target}")
    except BackupError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
