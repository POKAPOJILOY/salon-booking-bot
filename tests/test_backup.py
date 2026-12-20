"""Stage 6: резервные копии — создание, проверка, ротация, restore, CLI."""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import backup
from backup import (
    BACKUP_INTERVAL,
    BACKUP_KEEP,
    AutoBackup,
    BackupError,
    backup_dir_for,
    backup_timestamp,
    create_backup,
    is_file_db,
    list_backups,
    restore_backup,
    rotate_backups,
    verify_backup,
)
from database import SalonDB, db_time, utc_now
from scheduler import scheduler_tick

UTC = timezone.utc


def make_db(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "salon.db"
    db = SalonDB(str(db_path), master_id=1)
    service_id = db.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        db.set_schedule(weekday, True, "10:00", "19:00", None, None)
    return db, db_path, service_id


def add_booking(db, service_id, name="Анна"):
    slot = db.next_slots(service_id, limit=1)[0]
    client_id = db.upsert_client(None, name, "+79990000000")
    return db.create_booking(client_id, service_id, slot)


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_rows(path, query):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return conn.execute(query).fetchall()
    finally:
        conn.close()


# ------------------------------------------------------------- создание и проверка


def test_create_backup_self_contained(tmp_path):
    db, db_path, service_id = make_db(tmp_path)
    booking_id = add_booking(db, service_id)
    path = create_backup(db_path, now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))
    assert path.name == "salon-20261219T120000Z.db"
    # Нет временных файлов и WAL-остатков: копия самодостаточна.
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
    finally:
        conn.close()
    verify_backup(path)
    rows = read_rows(path, "SELECT id FROM bookings")
    assert rows == [(booking_id,)]
    db.close()


def test_backup_contains_latest_rows(tmp_path):
    db, db_path, service_id = make_db(tmp_path)
    add_booking(db, service_id, "Первая")
    add_booking(db, service_id, "Вторая")
    path = create_backup(db_path)
    rows = read_rows(path, "SELECT name FROM clients ORDER BY id")
    assert rows == [("Первая",), ("Вторая",)]
    db.close()


def test_verify_main_tables(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    path = create_backup(db_path)
    tables = {row[0] for row in read_rows(path, "SELECT name FROM sqlite_master WHERE type='table'")}
    for table in backup.MAIN_TABLES:
        assert table in tables
    db.close()


def test_write_during_backup_stays_consistent(tmp_path, monkeypatch):
    db, db_path, service_id = make_db(tmp_path)
    add_booking(db, service_id)
    real_copy = backup._copy_database

    def copy_with_concurrent_write(source_path, tmp):
        # Параллельная запись в источник «в середине» копирования.
        other = sqlite3.connect(str(db_path), timeout=5)
        try:
            other.execute("UPDATE services SET price = price + 1")
            other.commit()
        finally:
            other.close()
        return real_copy(source_path, tmp)

    monkeypatch.setattr(backup, "_copy_database", copy_with_concurrent_write)
    path = create_backup(db_path)
    # Копия не повреждена: какая бы цена ни попала в копию, целостность на месте.
    verify_backup(path)
    price = read_rows(path, "SELECT price FROM services WHERE id = 1")[0][0]
    assert price in (2000, 2001)
    db.close()


def test_atomic_publish_no_tmp_after_success(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    create_backup(db_path)
    create_backup(db_path, now=datetime(2026, 12, 19, 13, 0, tzinfo=UTC))
    names = [p.name for p in backup_dir_for(db_path).iterdir()]
    assert all(not name.endswith(".tmp") for name in names)
    assert len(list_backups(backup_dir_for(db_path))) == 2
    db.close()


def test_failed_create_keeps_old_backups(tmp_path, monkeypatch):
    db, db_path, _ = make_db(tmp_path)
    good = create_backup(db_path, now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))

    def broken_copy(source_path, tmp):
        raise sqlite3.OperationalError("диск недоступен")

    monkeypatch.setattr(backup, "_copy_database", broken_copy)
    with pytest.raises(sqlite3.OperationalError):
        create_backup(db_path, now=datetime(2026, 12, 19, 13, 0, tzinfo=UTC))
    names = [p.name for p in backup_dir_for(db_path).iterdir()]
    assert names == [good.name], "старая копия не тронута, новой нет, tmp удалён"
    db.close()


def test_failed_verify_not_published(tmp_path, monkeypatch):
    db, db_path, _ = make_db(tmp_path)
    good = create_backup(db_path, now=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))
    real_verify = backup.verify_backup

    def corrupt_then_verify(path):
        from pathlib import Path
        Path(path).write_bytes(b"\x00" * 4096)  # повреждаем tmp до проверки
        return real_verify(path)

    monkeypatch.setattr(backup, "verify_backup", corrupt_then_verify)
    with pytest.raises(BackupError):
        create_backup(db_path, now=datetime(2026, 12, 19, 13, 0, tzinfo=UTC))
    names = [p.name for p in backup_dir_for(db_path).iterdir()]
    assert names == [good.name]
    db.close()


def test_corrupt_file_fails_verify(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    path = create_backup(db_path)
    data = bytearray(path.read_bytes())
    data[2048:4096] = b"\xff" * 2048  # портим страницу данных, заголовок цел
    path.write_bytes(bytes(data))
    with pytest.raises(BackupError):
        verify_backup(path)
    db.close()


def test_missing_file_fails_verify(tmp_path):
    with pytest.raises(BackupError):
        verify_backup(tmp_path / "salon-20261219T120000Z.db")


# ------------------------------------------------------------- ротация


def test_rotation_keeps_10_newest(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    base = datetime(2026, 12, 1, tzinfo=UTC)
    for index in range(12):
        create_backup(db_path, now=base + timedelta(hours=index))
    removed = rotate_backups(backup_dir_for(db_path))
    left = list_backups(backup_dir_for(db_path))
    assert len(left) == BACKUP_KEEP
    assert len(removed) == 2
    # Остались самые свежие копии.
    assert backup_timestamp(left[0]) == base + timedelta(hours=2)
    assert backup_timestamp(left[-1]) == base + timedelta(hours=11)
    db.close()


def test_no_rotation_on_failed_create(tmp_path, monkeypatch):
    db, db_path, _ = make_db(tmp_path)
    base = datetime(2026, 12, 1, tzinfo=UTC)
    for index in range(10):
        create_backup(db_path, now=base + timedelta(hours=index))
    monkeypatch.setattr(
        backup, "_copy_database",
        lambda source_path, tmp: (_ for _ in ()).throw(sqlite3.OperationalError("нет места")),
    )
    with pytest.raises(sqlite3.OperationalError):
        create_backup(db_path, now=base + timedelta(hours=11))
    assert len(list_backups(backup_dir_for(db_path))) == 10
    db.close()


# ------------------------------------------------------------- AutoBackup / планировщик


@pytest.mark.asyncio
async def test_autobackup_interval_and_first_copy(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    runner = AutoBackup(db_path)
    assert runner.due(datetime.now(UTC)), "при отсутствии копий — пора"
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    first = await runner.backup_if_due(now=now)
    assert first is not None
    assert not runner.due(now + timedelta(hours=1)), "свежая копия — дубликат не нужен"
    assert await runner.backup_if_due(now=now + timedelta(hours=1)) is None
    assert len(list_backups(backup_dir_for(db_path))) == 1
    second = await runner.backup_if_due(now=now + BACKUP_INTERVAL + timedelta(seconds=1))
    assert second is not None
    assert len(list_backups(backup_dir_for(db_path))) == 2
    db.close()


@pytest.mark.asyncio
async def test_autobackup_backoff_after_error(tmp_path, monkeypatch):
    db, db_path, _ = make_db(tmp_path)
    runner = AutoBackup(db_path)
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise sqlite3.OperationalError("диск недоступен")

    monkeypatch.setattr(backup, "create_backup", broken)
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    assert await runner.backup_if_due(now=now) is None
    assert await runner.backup_if_due(now=now + timedelta(minutes=1)) is None
    assert len(calls) == 1, "backoff: нет повторной попытки через минуту"
    assert await runner.backup_if_due(now=now + timedelta(minutes=16)) is None
    assert len(calls) == 2, "после backoff попытка повторяется"
    db.close()


@pytest.mark.asyncio
async def test_autobackup_disabled_for_memory_db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert not is_file_db(":memory:")
    runner = AutoBackup(":memory:")
    assert await runner.backup_if_due() is None
    assert not (tmp_path / "backups").exists(), "для :memory: каталог не создаётся"


@pytest.mark.asyncio
async def test_scheduler_continues_on_backup_error(tmp_path):
    """Напоминания отправляются, даже если резервное копирование падает."""
    db, db_path, service_id = make_db(tmp_path)
    client_id = db.upsert_client(100, "Анна", "+79990000000")
    start = utc_now() + timedelta(hours=23)
    db.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at,"
        " status, source, created_at, service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (?, ?, ?, ?, ?, 'active', 'link', ?, 'Маникюр', 2000, 60)",
        (1, client_id, service_id, db_time(start),
         db_time(start + timedelta(hours=1)), db_time(utc_now() - timedelta(hours=1))),
    )

    class FailingBackup:
        calls = 0

        async def backup_if_due(self):
            self.calls += 1
            raise RuntimeError("диск недоступен")

    class FakeBot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, **kwargs):
            self.messages.append((chat_id, text, kwargs))

    bot = FakeBot()
    runner = FailingBackup()
    await scheduler_tick(bot, db, 1, backup_runner=runner)
    assert runner.calls == 1
    assert len(bot.messages) == 1, "напоминание ушло несмотря на сбой бэкапа"
    db.close()


# ------------------------------------------------------------- восстановление


def test_restore_preserves_data_and_source(tmp_path):
    db, db_path, service_id = make_db(tmp_path)
    booking_id = add_booking(db, service_id)
    copy_path = create_backup(db_path)
    source_hash = file_hash(copy_path)
    # Меняем исходную базу после копии.
    db.add_service("Педикюр", 2500, 90)
    target = tmp_path / "restored" / "salon.db"
    result = restore_backup(copy_path, target)
    assert result == target
    rows = read_rows(target, "SELECT COUNT(*) FROM bookings")
    assert rows == [(1,)], "запись на момент бэкапа восстановлена"
    rows = read_rows(target, "SELECT COUNT(*) FROM services")
    assert rows == [(1,)], "изменения после бэкапа не попали в восстановленную базу"
    assert file_hash(copy_path) == source_hash, "исходная копия не изменилась"
    db.close()


def test_restore_refuses_overwrite_without_flag(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    copy_path = create_backup(db_path)
    target = tmp_path / "existing.db"
    target.write_bytes("важные данные".encode())
    with pytest.raises(BackupError):
        restore_backup(copy_path, target)
    assert target.read_bytes() == "важные данные".encode(), "target не тронут"
    db.close()


def test_restore_overwrite_with_flag(tmp_path):
    db, db_path, service_id = make_db(tmp_path)
    add_booking(db, service_id)
    copy_path = create_backup(db_path)
    target = tmp_path / "existing.db"
    target.write_bytes("старая база".encode())
    restore_backup(copy_path, target, overwrite=True)
    rows = read_rows(target, "SELECT COUNT(*) FROM bookings")
    assert rows == [(1,)]
    db.close()


def test_restore_failure_leaves_no_partial_target(tmp_path, monkeypatch):
    db, db_path, _ = make_db(tmp_path)
    copy_path = create_backup(db_path)
    target = tmp_path / "restored.db"

    def corrupt_copy(source, dest):
        from pathlib import Path
        Path(dest).write_bytes(b"\x00" * 4096)  # обрыв копирования

    monkeypatch.setattr(backup.shutil, "copyfile", corrupt_copy)
    with pytest.raises(BackupError):
        restore_backup(copy_path, target)
    assert not target.exists(), "частично восстановленной базы нет"
    assert not (tmp_path / "restored.db.tmp").exists(), "временный файл удалён"
    db.close()


def test_restore_rejects_corrupt_source(tmp_path):
    db, db_path, _ = make_db(tmp_path)
    copy_path = create_backup(db_path)
    copy_path.write_bytes(b"\x00" * 4096)
    target = tmp_path / "restored.db"
    with pytest.raises(BackupError):
        restore_backup(copy_path, target)
    assert not target.exists()
    db.close()


# ------------------------------------------------------------- CLI


def test_cli_create_list_verify_restore(tmp_path, capsys):
    db, db_path, service_id = make_db(tmp_path)
    add_booking(db, service_id)
    assert backup.main(["create", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "Создана и проверена копия" in out
    assert backup.main(["list", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "salon-" in out and "байт" in out and "UTC" in out
    copy_path = list_backups(backup_dir_for(db_path))[0]
    assert backup.main(["verify", str(copy_path)]) == 0
    assert "прошла проверку" in capsys.readouterr().out
    target = tmp_path / "cli-restored.db"
    assert backup.main(["restore", str(copy_path), "--target", str(target)]) == 0
    assert read_rows(target, "SELECT COUNT(*) FROM bookings") == [(1,)]
    db.close()


def test_cli_verify_rejects_corrupt(tmp_path, capsys):
    bad = tmp_path / "salon-bad.db"
    bad.write_bytes(b"\x00" * 4096)
    assert backup.main(["verify", str(bad)]) == 1
    assert "Ошибка" in capsys.readouterr().err


def test_cli_restore_refuses_overwrite(tmp_path, capsys):
    db, db_path, _ = make_db(tmp_path)
    copy_path = create_backup(db_path)
    target = tmp_path / "existing.db"
    target.write_bytes("занято".encode())
    assert backup.main(["restore", str(copy_path), "--target", str(target)]) == 1
    assert target.read_bytes() == "занято".encode()
    # Явный флаг + второе подтверждение (в тесте — через --yes).
    assert backup.main(
        ["restore", str(copy_path), "--target", str(target), "--force", "--yes"]
    ) == 0
    verify_backup(target)
    db.close()


def test_cli_restore_overwrite_interactive_confirm(tmp_path, monkeypatch, capsys):
    db, db_path, _ = make_db(tmp_path)
    copy_path = create_backup(db_path)
    target = tmp_path / "existing.db"
    target.write_bytes("занято".encode())
    monkeypatch.setattr("builtins.input", lambda prompt="": "нет")
    assert backup.main(["restore", str(copy_path), "--target", str(target), "--force"]) == 1
    assert target.read_bytes() == "занято".encode(), "без подтверждения перезаписи нет"
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert backup.main(["restore", str(copy_path), "--target", str(target), "--force"]) == 0
    verify_backup(target)
    db.close()


# --------------------------------------------- sidecar-файлы (Stage 6.1, fail-closed)


def make_live_wal_db(directory):
    """Живая WAL-база со «старыми» данными и существующим -wal файлом."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "salon.db"
    conn = sqlite3.connect(str(target))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE services(id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO services(name) VALUES ('Старая')")
    conn.commit()
    assert (directory / "salon.db-wal").exists(), "WAL-файл должен существовать"
    return conn, target


def test_restore_refuses_stale_wal_scenario(tmp_path):
    """Реальный stale-WAL: restore обязан отказаться, а не вернуть старые данные."""
    db, db_path, service_id = make_db(tmp_path / "src")
    add_booking(db, service_id, "Новая")
    copy_path = create_backup(db_path)
    live, target = make_live_wal_db(tmp_path / "target")
    with pytest.raises(BackupError, match="sidecar"):
        restore_backup(copy_path, target, overwrite=True)
    # Целевая база нетронута: видны именно СТАРЫЕ данные, а не «успех» с подменой.
    assert live.execute("SELECT name FROM services").fetchall() == [("Старая",)]
    live.close()
    db.close()


def test_sidecars_untouched_after_refusal(tmp_path):
    """После отказа target и все sidecar-файлы неизменны побайтово, tmp нет."""
    db, db_path, _ = make_db(tmp_path / "src")
    copy_path = create_backup(db_path)
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    target = target_dir / "salon.db"
    sidecars = {}
    for name, content in (
        ("salon.db", b"main-db-bytes"),
        ("salon.db-wal", b"wal-bytes"),
        ("salon.db-shm", b"shm-bytes"),
        ("salon.db-journal", b"journal-bytes"),
    ):
        path = target_dir / name
        path.write_bytes(content)
        sidecars[name] = content
    with pytest.raises(BackupError, match="sidecar"):
        restore_backup(copy_path, target, overwrite=True)
    for name, content in sidecars.items():
        assert (target_dir / name).read_bytes() == content, f"{name} изменился"
    assert not (target_dir / "salon.db.tmp").exists()
    db.close()


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_missing_target_with_stale_sidecar_refused(tmp_path, suffix):
    """Target отсутствует, но рядом остался stale sidecar — отказ."""
    db, db_path, _ = make_db(tmp_path / "src")
    copy_path = create_backup(db_path)
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    target = target_dir / "salon.db"
    sidecar = Path(str(target) + suffix)
    sidecar.write_bytes(b"stale")
    with pytest.raises(BackupError, match="sidecar"):
        restore_backup(copy_path, target)
    assert not target.exists()
    assert sidecar.read_bytes() == b"stale"
    db.close()


def test_force_and_yes_do_not_bypass_sidecar_refusal(tmp_path, capsys):
    """CLI --force --yes: код 1, понятная ошибка без traceback, файлы целы."""
    db, db_path, _ = make_db(tmp_path / "src")
    copy_path = create_backup(db_path)
    target_dir = tmp_path / "target"
    target_dir.mkdir()
    target = target_dir / "salon.db"
    target.write_bytes(b"old-main")
    (target_dir / "salon.db-wal").write_bytes(b"old-wal")
    code = backup.main(
        ["restore", str(copy_path), "--target", str(target), "--force", "--yes"]
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "Ошибка" in captured.err and "sidecar" in captured.err
    assert "Traceback" not in captured.err + captured.out
    assert target.read_bytes() == b"old-main"
    assert (target_dir / "salon.db-wal").read_bytes() == b"old-wal"
    assert not (target_dir / "salon.db.tmp").exists()
    db.close()


def test_restore_succeeds_after_sidecars_saved_and_removed(tmp_path):
    """Sidecar-файлы сохранены и убраны из каталога target — restore успешен,
    открываются именно данные копии."""
    db, db_path, service_id = make_db(tmp_path / "src")
    add_booking(db, service_id, "Новая")
    copy_path = create_backup(db_path)
    live, target = make_live_wal_db(tmp_path / "target")
    live.close()  # приложение «остановлено»: WAL сcheckpointился в основной файл
    # Остатки sidecar-файлов (например, после сбоя) — сохраняем и убираем.
    wal = Path(str(target) + "-wal")
    shm = Path(str(target) + "-shm")
    wal.write_bytes(b"stale-wal")
    shm.write_bytes(b"stale-shm")
    saved = tmp_path / "saved"
    saved.mkdir()
    wal.replace(saved / wal.name)
    shm.replace(saved / shm.name)
    assert (saved / "salon.db-wal").read_bytes() == b"stale-wal", "sidecar сохранён, а не удалён"
    restore_backup(copy_path, target, overwrite=True)
    verify_backup(target)
    rows = read_rows(target, "SELECT name FROM clients")
    assert rows == [("Новая",)], "открываются данные копии, а не старые"
    rows = read_rows(target, "SELECT name FROM sqlite_master WHERE name='services'")
    assert len(rows) == 1
    db.close()


def test_restore_overwrite_without_sidecars_still_works(tmp_path):
    """Обычная перезапись target без sidecar-файлов продолжает работать."""
    db, db_path, service_id = make_db(tmp_path / "src")
    add_booking(db, service_id)
    copy_path = create_backup(db_path)
    target = tmp_path / "existing.db"
    target.write_bytes("старая база".encode())
    restore_backup(copy_path, target, overwrite=True)
    assert read_rows(target, "SELECT COUNT(*) FROM bookings") == [(1,)]
    db.close()
