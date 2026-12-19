"""Stage 7 / SB-11: снимки услуги на момент записи.

Запись хранит название, цену и длительность услуги на момент создания;
последующее редактирование прайса не меняет существующие записи.
В боте нет UI редактирования услуги, поэтому правка прайса имитируется
прямым UPDATE services — тем же эффектом обладает любое изменение каталога.
"""

import sqlite3
from datetime import datetime, time, timedelta
from pathlib import Path

import pytest

import texts
from backup import create_backup, restore_backup
from database import LOCAL_TZ, SalonDB, db_time, local_time, utc_now
from webapp import master_day_payload


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


def next_slot(database, service_id, offset=0):
    day = (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()
    return database.available_slots(service_id, day)[offset]


def edit_service(database, service_id, name, price, duration_min):
    """Имитация редактирования услуги в прайсе (UI редактирования в боте нет)."""
    database.conn.execute(
        "UPDATE services SET name = ?, price = ?, duration_min = ? WHERE id = ?",
        (name, price, duration_min, service_id),
    )


def make_legacy_db(path: Path) -> None:
    """Синтетическая БД со схемой Stage 6.1 — bookings без snapshot-колонок."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE masters (
            tg_id INTEGER PRIMARY KEY,
            username TEXT,
            reinvite_days INTEGER NOT NULL DEFAULT 21,
            min_notice_hours INTEGER NOT NULL DEFAULT 2,
            slot_step_min INTEGER NOT NULL DEFAULT 30,
            demo_mode INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE services (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            master_id INTEGER NOT NULL REFERENCES masters(tg_id),
            name TEXT NOT NULL,
            price INTEGER NOT NULL,
            duration_min INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            master_id INTEGER NOT NULL REFERENCES masters(tg_id),
            tg_id INTEGER,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            reinvite_opt_out INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            master_id INTEGER NOT NULL REFERENCES masters(tg_id),
            client_id INTEGER NOT NULL REFERENCES clients(id),
            service_id INTEGER NOT NULL REFERENCES services(id),
            start_at TEXT NOT NULL,
            end_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('active', 'cancelled', 'done')),
            source TEXT NOT NULL CHECK(source IN ('link', 'manual', 'reinvite')),
            reinvited_from_id INTEGER REFERENCES bookings(id),
            created_at TEXT NOT NULL,
            reminder24_sent INTEGER NOT NULL DEFAULT 0,
            reminder1_sent INTEGER NOT NULL DEFAULT 0,
            reinvite_sent INTEGER NOT NULL DEFAULT 0
        );
        """
    )
    now = db_time(utc_now())
    conn.execute("INSERT INTO masters(tg_id, created_at) VALUES (1, ?)", (now,))
    conn.execute(
        "INSERT INTO services(master_id, name, price, duration_min) VALUES (1, 'Маникюр', 2000, 60)"
    )
    conn.execute(
        "INSERT INTO services(master_id, name, price, duration_min) VALUES (1, 'Демо-услуга', 0, 45)"
    )
    conn.execute(
        "INSERT INTO clients(master_id, tg_id, name, phone, created_at)"
        " VALUES (1, 100, 'Анна', '+79990000000', ?)",
        (now,),
    )
    start = db_time(utc_now() - timedelta(days=5))
    end = db_time(utc_now() - timedelta(days=5) + timedelta(hours=1))
    conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at)"
        " VALUES (1, 1, 1, ?, ?, 'done', 'link', ?)",
        (start, end, now),
    )
    conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at)"
        " VALUES (1, 1, 2, ?, ?, 'done', 'link', ?)",
        (start, end, now),
    )
    conn.commit()
    conn.close()


def test_new_db_has_snapshot_columns(db):
    database, _ = db
    columns = {row[1] for row in database.conn.execute("PRAGMA table_info(bookings)")}
    assert {
        "service_name_snapshot",
        "service_price_snapshot",
        "service_duration_min_snapshot",
    } <= columns


def test_legacy_db_migration_fills_snapshots(tmp_path):
    path = tmp_path / "legacy.db"
    make_legacy_db(path)
    database = SalonDB(path, master_id=1)
    rows = database.conn.execute("SELECT * FROM bookings ORDER BY id").fetchall()
    assert len(rows) == 2
    # Legacy-записи заполнены текущими значениями связанных услуг.
    assert rows[0]["service_name_snapshot"] == "Маникюр"
    assert rows[0]["service_price_snapshot"] == 2000
    assert rows[0]["service_duration_min_snapshot"] == 60
    # Цена 0 ₽ — валидный снимок, а не признак незаполненности.
    assert rows[1]["service_name_snapshot"] == "Демо-услуга"
    assert rows[1]["service_price_snapshot"] == 0
    assert rows[1]["service_duration_min_snapshot"] == 45
    assert database.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert database.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    database.close()


def test_migration_is_idempotent(tmp_path):
    path = tmp_path / "legacy.db"
    make_legacy_db(path)
    database = SalonDB(path, master_id=1)
    database.close()
    # Прайс изменился уже после миграции.
    conn = sqlite3.connect(path)
    conn.execute("UPDATE services SET name = 'Маникюр PRO', price = 2500 WHERE id = 1")
    conn.commit()
    conn.close()
    # Повторный запуск не перезаписывает уже заполненные снимки.
    reopened = SalonDB(path, master_id=1)
    rows = reopened.conn.execute("SELECT * FROM bookings ORDER BY id").fetchall()
    assert rows[0]["service_name_snapshot"] == "Маникюр"
    assert rows[0]["service_price_snapshot"] == 2000
    columns = [
        row[1] for row in reopened.conn.execute("PRAGMA table_info(bookings)")
    ]
    assert columns.count("service_name_snapshot") == 1
    assert reopened.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    reopened.close()


def test_new_booking_saves_snapshot_and_end(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = next_slot(database, service_id)
    booking_id = database.create_booking(client_id, service_id, start)
    booking = database.get_booking(booking_id)
    assert booking["service_name_snapshot"] == "Маникюр"
    assert booking["service_price_snapshot"] == 2000
    assert booking["service_duration_min_snapshot"] == 60
    # Алиасы чтения совпадают со снимком.
    assert booking["service_name"] == "Маникюр"
    assert booking["price"] == 2000
    assert booking["duration_min"] == 60
    assert local_time(booking["end_at"]) == local_time(booking["start_at"]) + timedelta(minutes=60)


def test_create_client_with_booking_saves_snapshot(db):
    database, service_id = db
    start = next_slot(database, service_id)
    booking_id = database.create_client_with_booking(
        100, "Анна", "+79990000000", service_id, start
    )
    booking = database.get_booking(booking_id)
    assert booking["service_name_snapshot"] == "Маникюр"
    assert booking["service_price_snapshot"] == 2000
    assert booking["service_duration_min_snapshot"] == 60


def test_old_booking_keeps_snapshot_after_service_edit(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, next_slot(database, service_id))
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    booking = database.get_booking(booking_id)
    assert booking["service_name"] == "Маникюр"
    assert booking["price"] == 2000
    assert booking["duration_min"] == 60
    # Карточка клиента показывает исторический снимок.
    card = texts.client_card(booking)
    assert "Маникюр" in card
    assert "2 000" in card
    assert "PRO" not in card


def test_new_booking_uses_updated_service_params(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    booking_id = database.create_booking(client_id, service_id, next_slot(database, service_id))
    booking = database.get_booking(booking_id)
    assert booking["service_name"] == "Маникюр PRO"
    assert booking["price"] == 2500
    assert booking["duration_min"] == 90
    assert local_time(booking["end_at"]) == local_time(booking["start_at"]) + timedelta(minutes=90)


def test_disabled_service_keeps_history_visible(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, next_slot(database, service_id))
    database.set_service_active(service_id, False)
    booking = database.get_booking(booking_id)
    assert booking["is_active"] == 0
    assert booking["service_name"] == "Маникюр"
    assert booking["price"] == 2000
    assert booking["duration_min"] == 60


def test_reschedule_keeps_historical_snapshots_and_duration(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    other_id = database.upsert_client(200, "Ольга", "+79990000001")
    day = (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()
    start = datetime.combine(day, time(10), tzinfo=LOCAL_TZ)
    blocker_start = datetime.combine(day, time(12), tzinfo=LOCAL_TZ)
    booking_id = database.create_booking(client_id, service_id, start)
    database.create_booking(other_id, service_id, blocker_start)
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)

    # Перенос на 11:00: исторические 60 минут заканчиваются ровно к записи в 12:00;
    # новые 90 минут конфликтовали бы с ней.
    new_start = datetime.combine(day, time(11), tzinfo=LOCAL_TZ)
    new_id = database.reschedule_booking(booking_id, new_start)
    old = database.get_booking(booking_id)
    new = database.get_booking(new_id)
    for row in (old, new):
        assert row["service_name_snapshot"] == "Маникюр"
        assert row["service_price_snapshot"] == 2000
        assert row["service_duration_min_snapshot"] == 60
        assert row["service_name"] == "Маникюр"
    assert old["status"] == "cancelled"
    assert local_time(new["end_at"]) == local_time(new["start_at"]) + timedelta(minutes=60)
    # Экран «было/станет» показывает исторические название и длительность.
    card = texts.reschedule_confirm_card(new, db_time(new_start))
    assert "Маникюр" in card
    assert "PRO" not in card


def test_reinvite_uses_current_service_snapshot(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    old_id = database.create_booking(client_id, service_id, next_slot(database, service_id))
    database.conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (old_id,))
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    new_id = database.create_booking(
        client_id, service_id, next_slot(database, service_id, offset=1),
        source="reinvite", reinvited_from_id=old_id,
    )
    old = database.get_booking(old_id)
    new = database.get_booking(new_id)
    # Историческая запись, из которой возникло приглашение, не меняется.
    assert old["service_name"] == "Маникюр"
    assert old["price"] == 2000
    # Reinvite — новая запись: снимок из актуальной услуги.
    assert new["service_name"] == "Маникюр PRO"
    assert new["price"] == 2500
    assert new["duration_min"] == 90
    assert new["reinvited_from_id"] == old_id


def test_master_day_payload_uses_snapshots(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = next_slot(database, service_id)
    database.create_booking(client_id, service_id, start)
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    day = start.astimezone(LOCAL_TZ).date()
    payload = master_day_payload(database, day, now=start - timedelta(hours=1))
    items = [item for item in payload["items"] if item["type"] == "booking"]
    assert len(items) == 1
    assert items[0]["service"] == "Маникюр"
    assert items[0]["duration_min"] == 60
    assert items[0]["price"] == texts.money(2000)


def test_revenue_uses_historical_price(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, next_slot(database, service_id))
    database.conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (booking_id,))
    before = database.statistics()
    assert before["all"]["revenue"] == 2000
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    after = database.statistics()
    assert after["all"]["revenue"] == 2000


def test_backup_restore_preserves_snapshots(tmp_path):
    db_path = tmp_path / "salon.db"
    database = SalonDB(db_path, master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    day = (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()
    database.create_booking(
        client_id, service_id, datetime.combine(day, time(10), tzinfo=LOCAL_TZ)
    )
    edit_service(database, service_id, "Маникюр PRO", 2500, 90)
    database.close()

    backup_path = create_backup(db_path)
    target = tmp_path / "restore" / "salon.db"
    restore_backup(backup_path, target)
    restored = SalonDB(target, master_id=1)
    booking = restored.get_booking(1)
    assert booking["service_name_snapshot"] == "Маникюр"
    assert booking["service_price_snapshot"] == 2000
    assert booking["service_duration_min_snapshot"] == 60
    assert booking["service_name"] == "Маникюр"
    # Каталог услуг при этом актуальный.
    service = restored.get_service(service_id)
    assert service["name"] == "Маникюр PRO"
    assert restored.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    restored.close()
