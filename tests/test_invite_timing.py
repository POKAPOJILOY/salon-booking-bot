from datetime import datetime, timedelta

import pytest

from database import INVITE_AFTER_DAYS, LOCAL_TZ, SalonDB, UTC, db_time
from scheduler import process_pending


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    yield database, service_id, client_id
    database.close()


def completed_at(database, service_id, client_id, end):
    cursor = database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (1, ?, ?, ?, ?, 'done', 'link', ?, 'Маникюр', 2000, 60)",
        (client_id, service_id, db_time(end - timedelta(hours=1)), db_time(end), db_time(end)),
    )
    return cursor.lastrowid


def daytime(hour: int = 12) -> datetime:
    """Полдень по LOCAL_TZ — внутри разрешённого окна отправки в любом поясе."""
    return datetime.now(LOCAL_TZ).replace(hour=hour, minute=0, second=0, microsecond=0)


@pytest.mark.asyncio
async def test_reinvite_at_exact_21_days_not_before(db):
    database, service_id, client_id = db
    assert database.get_master()["reinvite_days"] == INVITE_AFTER_DAYS == 21
    target = daytime().astimezone(UTC)
    end = target - timedelta(days=INVITE_AFTER_DAYS)
    booking_id = completed_at(database, service_id, client_id, end)
    sent = []

    async def send(bot, booking):
        sent.append(booking["id"])
        return True

    await process_pending(object(), database, 1, now=target - timedelta(seconds=1), reinvite_sender=send)
    assert sent == []
    await process_pending(object(), database, 1, now=target, reinvite_sender=send)
    assert sent == [booking_id]


def test_reinvite_at_midnight_local(db):
    database, service_id, client_id = db
    # 21 день истекает в 23:59:59 локального времени — в списке должников
    # запись появляется ровно в этот момент (отправку регулируют тихие часы).
    end = datetime(2026, 12, 31, 23, 59, 59, tzinfo=LOCAL_TZ).astimezone(UTC)
    completed_at(database, service_id, client_id, end)
    target = end + timedelta(days=21)
    assert target.astimezone(LOCAL_TZ).hour == 23
    assert database.reinvites_due(target - timedelta(milliseconds=1)) == []
    assert len(database.reinvites_due(target)) == 1
