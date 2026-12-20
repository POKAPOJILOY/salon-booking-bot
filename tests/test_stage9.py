"""Stage 9: политика напоминаний.

REMINDER_24 — не более одного раза и только если запись создана не позднее
чем за 24 часа до визита (иначе клиент уже получил подтверждение, а за час
придёт REMINDER_1). REMINDER_1 — не более одного раза. Текст REMINDER_24
соответствует локальной дате визита: «завтра» только для завтрашнего визита.
reschedule_booking копирует reminder24_sent/reminder1_sent, чтобы уже
отправленное напоминание не повторялось после переноса.
"""

from datetime import datetime, timedelta

import pytest

import texts
from database import LOCAL_TZ, SalonDB, UTC, db_time, utc_now
from scheduler import process_pending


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


def active_booking(database, service_id, client_id, start, created) -> int:
    """Активная запись с явным created_at — сценарии не зависят от времени суток."""
    cursor = database.conn.execute(
        """
        INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status,
                             source, created_at,
                             service_name_snapshot, service_price_snapshot,
                             service_duration_min_snapshot)
        VALUES (?, ?, ?, ?, ?, 'active', 'link', ?, 'Маникюр', 2000, 60)
        """,
        (
            1,
            client_id,
            service_id,
            db_time(start),
            db_time(start + timedelta(hours=1)),
            db_time(created),
        ),
    )
    return cursor.lastrowid


def reminder24_texts(bot) -> list[str]:
    return [text for _, text, _ in bot.messages if "через час" not in text]


# --- Создание записи и окна отправки ----------------------------------------


@pytest.mark.asyncio
async def test_booking_created_1_2_hours_before_gets_only_reminder1(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=1, minutes=30))
    bot = FakeBot()
    # До часового окна напоминаний быть не должно: отдельное REMINDER_24
    # для записи, созданной менее чем за сутки, не отправляется.
    for offset in (23, 12, 2):
        await process_pending(bot, database, 1, now=start - timedelta(hours=offset))
    assert bot.messages == []
    assert database.get_booking(booking_id)["reminder24_sent"] == 0
    # REMINDER_1 приходит один раз.
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 in bot.messages[0][1]
    assert database.get_booking(booking_id)["reminder1_sent"] == 1
    assert database.get_booking(booking_id)["reminder24_sent"] == 0


@pytest.mark.asyncio
async def test_booking_created_less_than_hour_before_no_reminder24_no_tomorrow(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(minutes=30))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=2))
    assert bot.messages == []
    await process_pending(bot, database, 1, now=start - timedelta(minutes=20))
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 in bot.messages[0][1]
    assert "завтра" not in bot.messages[0][1]
    assert database.get_booking(booking_id)["reminder24_sent"] == 0


@pytest.mark.asyncio
async def test_exactly_one_hour_before_sends_only_reminder1(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=1)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=base)
    await process_pending(bot, database, 1, now=base)
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 in bot.messages[0][1]
    booking = database.get_booking(booking_id)
    assert booking["reminder1_sent"] == 1
    assert booking["reminder24_sent"] == 0
    # Дальше — ни REMINDER_24, ни дублей.
    await process_pending(bot, database, 1, now=base + timedelta(minutes=30))
    assert len(bot.messages) == 1


@pytest.mark.asyncio
async def test_early_booking_gets_single_reminder24(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=24)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=base)
    await process_pending(bot, database, 1, now=base)
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 not in bot.messages[0][1]
    assert database.get_booking(booking_id)["reminder24_sent"] == 1


@pytest.mark.asyncio
async def test_scheduler_ticks_do_not_duplicate_reminders(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    for _ in range(3):
        await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert len(bot.messages) == 1
    for _ in range(3):
        await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    assert len(bot.messages) == 2


# --- Текст соответствует локальной дате визита -------------------------------


def test_reminder24_text_today_visit_never_says_tomorrow():
    now_local = datetime.now(LOCAL_TZ).replace(microsecond=0)
    start = now_local.replace(hour=0, minute=0)  # сегодня, дата важнее времени
    text = texts.reminder24_text({"start_at": db_time(start)})
    assert text == texts.REMINDER_24_TODAY
    assert "сегодня" in text
    assert "завтра" not in text


def test_reminder24_text_tomorrow_visit_says_tomorrow():
    now_local = datetime.now(LOCAL_TZ).replace(microsecond=0)
    start = (now_local + timedelta(days=1)).replace(hour=12, minute=0)
    text = texts.reminder24_text({"start_at": db_time(start)})
    assert text == texts.REMINDER_24
    assert "завтра" in text


def test_reminder24_text_later_visit_is_neutral():
    now_local = datetime.now(LOCAL_TZ).replace(microsecond=0)
    start = (now_local + timedelta(days=3)).replace(hour=12, minute=0)
    text = texts.reminder24_text({"start_at": db_time(start)})
    assert text == texts.REMINDER_24_SOON
    assert "завтра" not in text
    assert "сегодня" not in text


@pytest.mark.asyncio
async def test_sent_reminder24_text_matches_visit_local_date(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=22)
    active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=base)
    assert len(bot.messages) == 1
    text = bot.messages[0][1]
    visit_date = start.astimezone(LOCAL_TZ).date()
    today = datetime.now(LOCAL_TZ).date()
    if visit_date == today:
        assert "завтра" not in text
        assert "сегодня" in text
    elif visit_date == today + timedelta(days=1):
        assert "завтра" in text
    else:
        assert "завтра" not in text and "сегодня" not in text


# --- Перенос копирует флаги напоминаний -------------------------------------


def _slot(database, service_id, earliest: datetime) -> datetime:
    for slot in database.next_slots(service_id, limit=60, days=14, now=utc_now()):
        if slot >= earliest:
            return slot
    raise AssertionError("Нет подходящего слота для переноса")


@pytest.mark.asyncio
async def test_reschedule_after_reminder24_does_not_resend(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=30)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=2))
    database.mark_reminder_sent(booking_id, "reminder24_sent")
    new_start = _slot(database, service_id, utc_now() + timedelta(hours=25))
    new_id = database.reschedule_booking(booking_id, new_start)
    new_booking = database.get_booking(new_id)
    assert new_booking["reminder24_sent"] == 1
    assert new_booking["reminder1_sent"] == 0
    bot = FakeBot()
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    assert bot.messages == []  # повторного REMINDER_24 нет
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 in bot.messages[0][1]
    # Старая запись отменена и в напоминаниях не участвует.
    assert database.get_booking(booking_id)["status"] == "cancelled"


@pytest.mark.asyncio
async def test_reschedule_after_reminder1_does_not_resend(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=4)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=20))
    database.mark_reminder_sent(booking_id, "reminder24_sent")
    database.mark_reminder_sent(booking_id, "reminder1_sent")
    new_start = _slot(database, service_id, utc_now() + timedelta(hours=3))
    new_id = database.reschedule_booking(booking_id, new_start)
    new_booking = database.get_booking(new_id)
    assert new_booking["reminder24_sent"] == 1
    assert new_booking["reminder1_sent"] == 1
    bot = FakeBot()
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=5))
    assert bot.messages == []


@pytest.mark.asyncio
async def test_reschedule_before_reminders_keeps_flags_and_uses_new_time(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=30)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=2))
    new_start = _slot(database, service_id, utc_now() + timedelta(hours=25))
    new_id = database.reschedule_booking(booking_id, new_start)
    new_booking = database.get_booking(new_id)
    assert new_booking["reminder24_sent"] == 0
    assert new_booking["reminder1_sent"] == 0
    bot = FakeBot()
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    assert len(bot.messages) == 1
    assert texts.REMINDER_1 not in bot.messages[0][1]
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert len(bot.messages) == 2
    assert texts.REMINDER_1 in bot.messages[1][1]


# --- Отменённые записи не получают напоминания --------------------------------


@pytest.mark.asyncio
async def test_cancelled_booking_gets_no_reminders(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=2))
    database.cancel_booking(booking_id)
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    assert bot.messages == []


@pytest.mark.asyncio
async def test_cancel_after_reschedule_gets_no_reminders(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=30)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=2))
    new_start = _slot(database, service_id, utc_now() + timedelta(hours=25))
    new_id = database.reschedule_booking(booking_id, new_start)
    database.cancel_booking(new_id)
    bot = FakeBot()
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert bot.messages == []
    # Отменённая старая запись также не попадает в должники.
    due24 = {row["id"] for row in database.due_reminders("reminder24_sent", new_start - timedelta(hours=23))}
    due1 = {row["id"] for row in database.due_reminders("reminder1_sent", new_start - timedelta(minutes=30))}
    assert booking_id not in due24 | due1
    assert new_id not in due24 | due1
