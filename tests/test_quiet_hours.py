from datetime import datetime, timedelta

import pytest

from database import LOCAL_TZ, SalonDB, UTC, db_time
from scheduler import process_pending


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


def local_at(hour: int, minute: int = 0, days_from_today: int = 0) -> datetime:
    moment = datetime.now(LOCAL_TZ).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (moment + timedelta(days=days_from_today)).astimezone(UTC)


def completed_visit(database, service_id, client_id, end):
    cursor = database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (1, ?, ?, ?, ?, 'done', 'link', ?, 'Маникюр', 2000, 60)",
        (client_id, service_id, db_time(end - timedelta(hours=1)), db_time(end), db_time(end)),
    )
    return cursor.lastrowid


def due_visit(database, service_id, now):
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    return completed_visit(database, service_id, client_id, now - timedelta(days=21))


class Sender:
    def __init__(self):
        self.sent = []

    async def __call__(self, bot, booking):
        self.sent.append(booking["id"])
        return True


@pytest.mark.asyncio
async def test_reinvite_sent_during_the_day(db):
    database, service_id = db
    now = local_at(12)
    visit_id = due_visit(database, service_id, now)
    sender = Sender()
    await process_pending(object(), database, 1, now=now, reinvite_sender=sender)
    assert sender.sent == [visit_id]
    assert database.get_booking(visit_id)["reinvite_sent"] == 1


@pytest.mark.asyncio
async def test_reinvite_sent_in_the_evening_before_boundary(db):
    database, service_id = db
    now = local_at(19, 59)
    visit_id = due_visit(database, service_id, now)
    sender = Sender()
    await process_pending(object(), database, 1, now=now, reinvite_sender=sender)
    assert sender.sent == [visit_id]


@pytest.mark.asyncio
async def test_reinvite_not_sent_at_night(db):
    database, service_id = db
    now = local_at(23)
    visit_id = due_visit(database, service_id, now)
    sender = Sender()
    await process_pending(object(), database, 1, now=now, reinvite_sender=sender)
    assert sender.sent == []
    assert database.get_booking(visit_id)["reinvite_sent"] == 0


@pytest.mark.asyncio
async def test_send_window_boundaries(db):
    database, service_id = db
    now = local_at(10)
    morning_id = due_visit(database, service_id, now)
    evening_now = local_at(20)
    evening_id = completed_visit(
        database, service_id,
        database.upsert_client(200, "Мария", "+79990000001"),
        evening_now - timedelta(days=21),
    )
    sender = Sender()
    await process_pending(object(), database, 1, now=now, reinvite_sender=sender)
    assert sender.sent == [morning_id]
    await process_pending(object(), database, 1, now=evening_now, reinvite_sender=sender)
    assert sender.sent == [morning_id]  # 20:00 — уже тихие часы
    assert database.get_booking(evening_id)["reinvite_sent"] == 0


@pytest.mark.asyncio
async def test_night_due_is_deferred_to_next_allowed_time_without_duplicates(db):
    database, service_id = db
    night = local_at(2)
    visit_id = due_visit(database, service_id, night)
    sender = Sender()
    await process_pending(object(), database, 1, now=night, reinvite_sender=sender)
    assert sender.sent == []
    assert database.get_booking(visit_id)["reinvite_sent"] == 0
    morning = local_at(10)
    for _ in range(3):  # повторные тики планировщика не создают дубли
        await process_pending(object(), database, 1, now=morning, reinvite_sender=sender)
    assert sender.sent == [visit_id]
    assert database.get_booking(visit_id)["reinvite_sent"] == 1


@pytest.mark.asyncio
async def test_demo_reinvite_ignores_quiet_hours(db):
    database, service_id = db
    database.update_master(demo_mode=1)
    night = local_at(3)
    client_id = database.create_client(1, "Анна (демо)", "+79990000000", demo=True)
    visit_id = completed_visit(database, service_id, client_id, night - timedelta(seconds=61))
    sender = Sender()
    await process_pending(object(), database, 1, now=night, reinvite_sender=sender)
    assert sender.sent == [visit_id]
