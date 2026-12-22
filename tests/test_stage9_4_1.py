"""Stage 9.4.1 (hotfix): verify_backup/restore_backup совместимы с legacy-копиями.

Регрессия Stage 9.4: booking_reschedules попала в обязательный состав
verify_backup, и копии, созданные до Stage 9.4 (без этой таблицы), отклонялись.
Теперь базовые таблицы (masters, services, schedules, clients, bookings,
blocks) обязательны всегда, а booking_reschedules проверяется при наличии.
Все базы — временные; production и реальные копии не используются.
"""

import sqlite3
from datetime import timedelta

import pytest

from backup import BackupError, create_backup, restore_backup, verify_backup
from database import SalonDB, utc_now
from test_stage9_4 import make_booking, snap


def make_db(tmp_path):
    db_path = tmp_path / "salon.db"
    db = SalonDB(str(db_path), master_id=1)
    service_id = db.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        db.set_schedule(weekday, True, "00:00", "23:59", None, None)
    return db, db_path, service_id


def make_legacy_copy(tmp_path):
    """Корректная копия «до Stage 9.4»: всё есть, кроме booking_reschedules."""
    db, db_path, service_id = make_db(tmp_path)
    booking_id = make_booking(db, service_id, utc_now() + timedelta(days=10))
    stats_before = db.statistics()
    db.close()
    backup_path = create_backup(db_path)
    conn = sqlite3.connect(backup_path)
    try:
        conn.execute("DROP TABLE booking_reschedules")
        conn.commit()
    finally:
        conn.close()
    return backup_path, booking_id, stats_before


def table_names(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_legacy_backup_without_reschedules_passes_verify(tmp_path):
    backup_path, _, _ = make_legacy_copy(tmp_path)
    assert "booking_reschedules" not in table_names(backup_path)
    verify_backup(backup_path)  # не должно быть BackupError


def test_legacy_backup_restores_and_init_adds_table(tmp_path):
    backup_path, booking_id, stats_before = make_legacy_copy(tmp_path)
    target = tmp_path / "restored.db"
    restore_backup(backup_path, target)
    restored = SalonDB(str(target), master_id=1)
    try:
        # Штатная идемпотентная инициализация создала новую таблицу.
        assert "booking_reschedules" in table_names(target)
        # Данные сохранены: записи, клиенты, услуги, снимки SB-11.
        booking = restored.get_booking(booking_id)
        assert booking is not None
        assert booking["service_name"] == "Маникюр"
        assert booking["price"] == 2000 and booking["duration_min"] == 60
        assert restored.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 1
        # Записи без связей: прежняя (legacy) статистика не изменилась.
        assert restored.statistics() == stats_before
    finally:
        restored.close()


def test_new_backup_with_reschedules_still_verified(tmp_path):
    db, db_path, service_id = make_db(tmp_path)
    booking_id = make_booking(db, service_id, utc_now() + timedelta(days=10))
    db.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    db.close()
    backup_path = create_backup(db_path)
    verify_backup(backup_path)
    rows = sqlite3.connect(backup_path).execute("SELECT COUNT(*) FROM booking_reschedules").fetchone()
    assert rows[0] == 1, "связи переносов сохраняются в новой копии"


def test_missing_base_table_still_rejected(tmp_path):
    backup_path, _, _ = make_legacy_copy(tmp_path)
    conn = sqlite3.connect(backup_path)
    try:
        conn.execute("DROP TABLE blocks")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(BackupError, match="нет основных таблиц"):
        verify_backup(backup_path)


def test_unreadable_reschedules_table_not_ignored(tmp_path):
    """booking_reschedules присутствует, но чтение ломается — проверка не молчит."""
    db, db_path, _ = make_db(tmp_path)
    db.close()
    backup_path = create_backup(db_path)
    conn = sqlite3.connect(backup_path)
    try:
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute(
            "UPDATE sqlite_master SET sql='CREATE TABLE booking_reschedules(' "
            "WHERE name='booking_reschedules'"
        )
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(BackupError):
        verify_backup(backup_path)


def test_truncated_copy_rejected(tmp_path):
    backup_path, _, _ = make_legacy_copy(tmp_path)
    data = backup_path.read_bytes()
    backup_path.write_bytes(data[: len(data) // 2])
    with pytest.raises(BackupError):
        verify_backup(backup_path)
