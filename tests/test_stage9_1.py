"""Stage 9.1: регрессия статистики после переноса.

reschedule_booking перемещает reminder-флаги на новую запись и обнуляет их на
старой cancelled-строке: statistics()["reminders"] считает каждое фактически
отправленное сообщение ровно один раз независимо от числа переносов. Отмена
новой записи факт отправки в статистике сохраняет. Политика Stage 9
(REMINDER_24/REMINDER_1, запрет повторных напоминаний) не изменена.
"""

from datetime import datetime, timedelta

import pytest

import texts
from database import SalonDB, db_time, utc_now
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


def slot(database, service_id, earliest: datetime) -> datetime:
    for candidate in database.next_slots(service_id, limit=60, days=14, now=utc_now()):
        if candidate >= earliest:
            return candidate
    raise AssertionError("Нет подходящего слота для переноса")


def reminders_count(database) -> int:
    return database.statistics()["all"]["reminders"]


@pytest.mark.asyncio
async def test_reminder24_counted_once_around_reschedule(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert len(bot.messages) == 1
    assert reminders_count(database) == 1
    new_id = database.reschedule_booking(booking_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    assert reminders_count(database) == 1  # одно сообщение не считается дважды
    old = database.get_booking(booking_id)
    new = database.get_booking(new_id)
    assert (old["reminder24_sent"], old["reminder1_sent"]) == (0, 0)
    assert (new["reminder24_sent"], new["reminder1_sent"]) == (1, 0)


@pytest.mark.asyncio
async def test_reminder24_and_1_counted_twice_around_reschedule(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=start - timedelta(minutes=30))
    assert len(bot.messages) == 2
    assert reminders_count(database) == 2
    new_id = database.reschedule_booking(booking_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    assert reminders_count(database) == 2
    old = database.get_booking(booking_id)
    new = database.get_booking(new_id)
    assert (old["reminder24_sent"], old["reminder1_sent"]) == (0, 0)
    assert (new["reminder24_sent"], new["reminder1_sent"]) == (1, 1)
    # Оба напоминания уже отправлены: после переноса новых сообщений нет.
    await process_pending(bot, database, 1, now=datetime.fromisoformat(new["start_at"]).astimezone() - timedelta(hours=23))
    await process_pending(bot, database, 1, now=datetime.fromisoformat(new["start_at"]).astimezone() - timedelta(minutes=30))
    assert len(bot.messages) == 2


@pytest.mark.asyncio
async def test_repeated_reschedules_do_not_inflate_counter_or_resend(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert reminders_count(database) == 1
    first_id = database.reschedule_booking(booking_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    assert reminders_count(database) == 1
    second_id = database.reschedule_booking(first_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    assert reminders_count(database) == 1
    chain = [database.get_booking(bid) for bid in (booking_id, first_id, second_id)]
    assert [(row["reminder24_sent"], row["reminder1_sent"]) for row in chain] == [(0, 0), (0, 0), (1, 0)]
    # Повторных REMINDER_24 нет; REMINDER_1 приходит один раз по новому времени.
    final_start = datetime.fromisoformat(chain[-1]["start_at"]).astimezone()
    await process_pending(bot, database, 1, now=final_start - timedelta(hours=23))
    assert len(bot.messages) == 1  # только самое первое REMINDER_24
    await process_pending(bot, database, 1, now=final_start - timedelta(minutes=30))
    await process_pending(bot, database, 1, now=final_start - timedelta(minutes=30))
    assert len(bot.messages) == 2
    assert texts.REMINDER_1 in bot.messages[-1][1]
    assert reminders_count(database) == 2


@pytest.mark.asyncio
async def test_cancel_after_reschedule_keeps_fact_in_statistics(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=26)
    booking_id = active_booking(database, service_id, client_id, start, created=start - timedelta(hours=25))
    bot = FakeBot()
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    new_id = database.reschedule_booking(booking_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    database.cancel_booking(new_id)
    # Факт отправленного напоминания остаётся в статистике (запись отменена
    # уже после отправки), но новых отправок нет.
    assert reminders_count(database) == 1
    final_start = datetime.fromisoformat(database.get_booking(new_id)["start_at"]).astimezone()
    await process_pending(bot, database, 1, now=final_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=final_start - timedelta(minutes=30))
    assert len(bot.messages) == 1


@pytest.mark.asyncio
async def test_reschedule_before_reminders_keeps_zero_flags_and_stats(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    base = utc_now().replace(microsecond=0)
    start = base + timedelta(hours=30)
    booking_id = active_booking(database, service_id, client_id, start, created=base - timedelta(hours=2))
    assert reminders_count(database) == 0
    new_id = database.reschedule_booking(booking_id, slot(database, service_id, utc_now() + timedelta(hours=25)))
    assert reminders_count(database) == 0
    old = database.get_booking(booking_id)
    new = database.get_booking(new_id)
    assert (old["reminder24_sent"], old["reminder1_sent"]) == (0, 0)
    assert (new["reminder24_sent"], new["reminder1_sent"]) == (0, 0)
    # Новая запись получает напоминания по правилам Stage 9.
    bot = FakeBot()
    new_start = datetime.fromisoformat(new["start_at"]).astimezone()
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    assert len(bot.messages) == 1
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert len(bot.messages) == 2
    assert reminders_count(database) == 2
