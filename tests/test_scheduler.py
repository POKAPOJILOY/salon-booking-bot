from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from database import LOCAL_TZ, SalonDB, UTC, db_time, utc_now
from scheduler import process_pending


def daytime_now() -> datetime:
    """Полдень по LOCAL_TZ — приглашения разрешены вне зависимости от времени запуска тестов."""
    return datetime.now(LOCAL_TZ).replace(hour=12, minute=0, second=0, microsecond=0).astimezone(UTC)


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text, kwargs))


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


def completed_visit(database, service_id, client_id, end, source="link"):
    cursor = database.conn.execute(
        """
        INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,
                             service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)
        VALUES (?, ?, ?, ?, ?, 'done', ?, ?, 'Маникюр', 2000, 60)
        """,
        (1, client_id, service_id, db_time(end - timedelta(hours=1)), db_time(end), source, db_time(end)),
    )
    return cursor.lastrowid


@pytest.mark.asyncio
async def test_reminders_are_caught_up_and_sent_exactly_once(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    database.create_booking(client_id, service_id, start, now=start - timedelta(hours=25))
    bot = FakeBot()
    now = start - timedelta(hours=23)
    await process_pending(bot, database, 1, now=now)
    await process_pending(bot, database, 1, now=now)
    assert len(bot.messages) == 1
    assert database.get_booking(1)["reminder24_sent"] == 1
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    assert len(bot.messages) == 2
    assert database.get_booking(1)["reminder1_sent"] == 1


@pytest.mark.asyncio
async def test_reinvite_is_sent_once_after_21_days(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    now = daytime_now()
    visit_id = completed_visit(database, service_id, client_id, now - timedelta(days=21))
    sent = []

    async def send(bot, booking):
        sent.append(booking["id"])
        return True

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert sent == [visit_id]
    assert database.get_booking(visit_id)["reinvite_sent"] == 1


@pytest.mark.asyncio
async def test_reinvite_skips_active_booking_and_opt_out(db):
    database, service_id = db
    active_client = database.upsert_client(100, "Анна", "+79990000000")
    opted_client = database.upsert_client(200, "Мария", "+79990000001")
    now = daytime_now()
    completed_visit(database, service_id, active_client, now - timedelta(days=21))
    completed_visit(database, service_id, opted_client, now - timedelta(days=21))
    start = database.next_slots(service_id, limit=1, now=now)[0]
    database.create_booking(active_client, service_id, start, now=now)
    database.set_reinvite_opt_out(opted_client, True)
    sent = []

    async def send(bot, booking):
        sent.append(booking["client_id"])
        return True

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert sent == []


@pytest.mark.asyncio
async def test_failed_delivery_does_not_mark_reminder_sent(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))

    class FailingBot:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("network down")

    await process_pending(FailingBot(), database, 1, now=start - timedelta(hours=23))
    assert database.get_booking(booking_id)["reminder24_sent"] == 0


def _bad_request(message: str):
    from aiogram.exceptions import TelegramBadRequest

    return TelegramBadRequest(method=SimpleNamespace(), message=message)


@pytest.mark.asyncio
async def test_reinvite_chat_not_found_processed_once_without_opt_out(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    now = daytime_now()
    visit_id = completed_visit(database, service_id, client_id, now - timedelta(days=21))
    calls = []

    async def send(bot, booking):
        calls.append(booking["id"])
        raise _bad_request("Bad Request: chat not found")

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert calls == [visit_id]
    assert database.get_booking(visit_id)["reinvite_sent"] == 1
    # повторный запуск не вызывает отправку
    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert calls == [visit_id]
    # это не пользовательский отказ от уведомлений
    assert database.get_client_by_tg(100)["reinvite_opt_out"] == 0


@pytest.mark.asyncio
async def test_reinvite_other_bad_request_not_marked_processed(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    now = daytime_now()
    visit_id = completed_visit(database, service_id, client_id, now - timedelta(days=21))
    calls = []

    async def send(bot, booking):
        calls.append(booking["id"])
        raise _bad_request("Bad Request: message text is empty")

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert database.get_booking(visit_id)["reinvite_sent"] == 0
    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert calls == [visit_id, visit_id]  # временная ошибка — ретрай разрешён


@pytest.mark.asyncio
async def test_reinvite_forbidden_still_sets_opt_out(db):
    from aiogram.exceptions import TelegramForbiddenError

    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    now = daytime_now()
    visit_id = completed_visit(database, service_id, client_id, now - timedelta(days=21))

    async def send(bot, booking):
        raise TelegramForbiddenError(method=SimpleNamespace(), message="Forbidden: bot was blocked by the user")

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert database.get_client_by_tg(100)["reinvite_opt_out"] == 1
    assert database.get_booking(visit_id)["reinvite_sent"] == 0


@pytest.mark.asyncio
async def test_reinvite_chat_not_found_does_not_stop_queue(db):
    database, service_id = db
    dead_client = database.upsert_client(100, "Анна", "+79990000000")
    ok_client = database.upsert_client(200, "Мария", "+79990000001")
    now = daytime_now()
    dead_visit = completed_visit(database, service_id, dead_client, now - timedelta(days=21))
    ok_visit = completed_visit(database, service_id, ok_client, now - timedelta(days=21))
    sent = []

    async def send(bot, booking):
        if booking["id"] == dead_visit:
            raise _bad_request("Bad Request: chat not found")
        sent.append(booking["id"])
        return True

    await process_pending(FakeBot(), database, 1, now=now, reinvite_sender=send)
    assert sent == [ok_visit]
    assert database.get_booking(dead_visit)["reinvite_sent"] == 1
    assert database.get_booking(ok_visit)["reinvite_sent"] == 1


@pytest.mark.asyncio
async def test_reminder_chat_not_found_marked_without_retry(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start, now=start - timedelta(hours=25))
    calls = []

    class DeadChatBot:
        async def send_message(self, *args, **kwargs):
            calls.append(args)
            raise _bad_request("Bad Request: chat not found")

    await process_pending(DeadChatBot(), database, 1, now=start - timedelta(hours=23))
    assert database.get_booking(booking_id)["reminder24_sent"] == 1
    await process_pending(DeadChatBot(), database, 1, now=start - timedelta(hours=23))
    assert len(calls) == 1  # без бесконечных одинаковых ретраев
