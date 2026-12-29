"""Stage 9.4: статистика переносов (цепочки booking_reschedules), /healthz.

Цепочка переносов — один логический визит: источник и created_at берутся из
первоначальной записи, статус и цена — из актуального листа. Поведение
напоминаний (Stage 9/9.1) не меняется: флаги перемещаются на новую запись,
created_at новой строки — время переноса. Переносы до Stage 9.4 не имеют
связей и считаются по-старому — старые данные не реконструируются.
"""

from datetime import datetime, time as time_type, timedelta
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from backup import create_backup, restore_backup, verify_backup
from database import LOCAL_TZ, SalonDB, utc_now
from demo import cleanup_demo_data
from scheduler import process_pending
from test_webapp import BOT_TOKEN, MASTER
from webapp import create_app


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "00:00", "23:59", None, None)
    yield database, service_id
    database.close()


def snap(dt, duration_min=60):
    """Округление вниз на 30-минутную сетку слотов; визит не должен уходить за полночь."""
    local = dt.astimezone(LOCAL_TZ).replace(second=0, microsecond=0)
    local = local.replace(minute=(local.minute // 30) * 30)
    while (local + timedelta(minutes=duration_min)).date() != local.date():
        local -= timedelta(minutes=30)
    return local


def make_booking(database, service_id, start, created=None, tg=100, name="Анна"):
    client_id = database.upsert_client(tg, name, f"+79990000{tg % 1000:03d}")
    return database.create_booking(client_id, service_id, snap(start), now=created)


class FakeBot:
    def __init__(self):
        self.send_message = AsyncMock()

    async def __call__(self, method):
        return None


def reminder_texts(bot):
    return [call.args[1] for call in bot.send_message.await_args_list if "Напоминаем" in call.args[1]]


def r24_count(bot):
    return sum("через час" not in text for text in reminder_texts(bot))


def r1_count(bot):
    return sum("через час" in text for text in reminder_texts(bot))


def links(database):
    return database.conn.execute(
        "SELECT old_booking_id, new_booking_id FROM booking_reschedules ORDER BY rowid"
    ).fetchall()


# ------------------------------------------------------------- статистика переносов

def test_old_booking_rescheduled_keeps_single_visit(db):
    database, service_id = db
    created = utc_now() - timedelta(days=40)
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=30), created=created)
    before = database.statistics()
    assert before["all"]["link"] == 1 and before["last30"]["link"] == 0
    database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=31)))
    after = database.statistics()
    assert after["all"]["link"] == 1
    assert after["all"]["cancelled"] == 0, "перенос не должен создавать отмену"
    assert after["last30"]["link"] == 0, "старая запись не попадает в last30 после переноса"
    assert after["last30"]["cancelled"] == 0
    assert len(links(database)) == 1


def test_recent_booking_rescheduled_counts_once_in_last30(db):
    database, service_id = db
    created = utc_now() - timedelta(days=5)
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10), created=created)
    database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    stats = database.statistics()
    assert stats["all"]["link"] == 1
    assert stats["last30"]["link"] == 1
    assert stats["all"]["cancelled"] == 0


def test_multiple_reschedules_single_chain(db):
    database, service_id = db
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10))
    second = database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    third = database.reschedule_booking(second, snap(utc_now() + timedelta(days=12)))
    stats = database.statistics()
    assert stats["all"]["link"] == 1
    assert stats["all"]["cancelled"] == 0
    assert stats["all"]["revenue"] == 0
    assert [(l["old_booking_id"], l["new_booking_id"]) for l in links(database)] == [
        (booking_id, second), (second, third),
    ]


def test_cancel_after_reschedule_counts_once(db):
    database, service_id = db
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10))
    new_id = database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    database.cancel_booking(new_id)
    stats = database.statistics()
    assert stats["all"]["cancelled"] == 1
    assert stats["all"]["link"] == 0


def test_done_after_reschedule_revenue_once(db):
    database, service_id = db
    # Дневной слот через два дня: тест не зависит от времени суток запуска
    # (около полуночи «через 3 часа» пересекало бы границу дня).
    day = (utc_now() + timedelta(days=2)).astimezone(LOCAL_TZ).date()
    start = datetime.combine(day, time_type(12, 0), tzinfo=LOCAL_TZ)
    booking_id = make_booking(database, service_id, start)
    new_id = database.reschedule_booking(booking_id, start + timedelta(hours=1))
    database.conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (new_id,))
    stats = database.statistics()
    assert stats["all"]["revenue"] == 2000
    assert stats["all"]["link"] == 1


def test_legacy_reschedule_without_link_counts_as_before(db):
    """Переносы до Stage 9.4 (без связи) считаются отдельными строками, как раньше."""
    database, service_id = db
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10))
    database.conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
    make_booking(database, service_id, utc_now() + timedelta(days=11))
    stats = database.statistics()
    assert stats["all"]["cancelled"] == 1
    assert stats["all"]["link"] == 1


def test_reminder_stats_survive_reschedule_and_cancel(db):
    database, service_id = db
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10))
    database.mark_reminder_sent(booking_id, "reminder24_sent")
    new_id = database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    assert database.statistics()["all"]["reminders"] == 1
    database.cancel_booking(new_id)
    assert database.statistics()["all"]["reminders"] == 1, "факт отправки сохраняется после отмены"


# ------------------------------------------------------------- напоминания после переноса

@pytest.mark.asyncio
async def test_reschedule_before_reminder24_single_each(db):
    """Перенос до REMINDER_24 на время позднее 24ч: один REMINDER_24, затем один REMINDER_1."""
    database, service_id = db
    bot = FakeBot()
    start = snap(utc_now() + timedelta(hours=30))
    booking_id = make_booking(database, service_id, start)
    new_start = snap(utc_now() + timedelta(hours=26))
    database.reschedule_booking(booking_id, new_start)
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    assert r24_count(bot) == 1
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert r24_count(bot) == 1 and r1_count(bot) == 1


@pytest.mark.asyncio
async def test_reminder24_sent_then_reschedule_no_repeat(db):
    """После отправленного REMINDER_24 перенос не повторяет его; REMINDER_1 по новому времени."""
    database, service_id = db
    bot = FakeBot()
    start = snap(utc_now() + timedelta(hours=30))
    booking_id = make_booking(database, service_id, start)
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert r24_count(bot) == 1
    new_start = snap(utc_now() + timedelta(hours=34))
    database.reschedule_booking(booking_id, new_start)
    await process_pending(bot, database, 1, now=new_start - timedelta(hours=23))
    assert r24_count(bot) == 1, "повторного REMINDER_24 быть не должно"
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert r1_count(bot) == 1


@pytest.mark.asyncio
async def test_reschedule_within_24h_skips_reminder24(db):
    """Перенос на время раньше чем через 24ч: REMINDER_24 нет, REMINDER_1 работает."""
    database, service_id = db
    bot = FakeBot()
    booking_id = make_booking(database, service_id, utc_now() + timedelta(hours=30))
    new_start = snap(utc_now() + timedelta(hours=12))
    database.reschedule_booking(booking_id, new_start)
    await process_pending(bot, database, 1, now=new_start - timedelta(minutes=30))
    assert r24_count(bot) == 0
    assert r1_count(bot) == 1


@pytest.mark.asyncio
async def test_multiple_reschedules_keep_flags_no_duplicates(db):
    database, service_id = db
    bot = FakeBot()
    # Одна зафиксированная базовая точка на безопасном локальном полудне
    # (не около полуночи, чтобы snap() не сдвигал визит на предыдущий день).
    base_day = (utc_now().astimezone(LOCAL_TZ) + timedelta(days=3)).date()
    base = datetime.combine(base_day, time_type(12, 0), tzinfo=LOCAL_TZ)
    start = snap(base + timedelta(hours=30))
    booking_id = make_booking(database, service_id, start)
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert r24_count(bot) == 1
    second = database.reschedule_booking(booking_id, snap(base + timedelta(hours=34)))
    third = database.reschedule_booking(second, snap(base + timedelta(hours=40)))
    leaf = database.get_booking(third)
    assert leaf["reminder24_sent"] == 1 and leaf["reminder1_sent"] == 0
    await process_pending(bot, database, 1, now=base + timedelta(hours=17))
    assert r24_count(bot) == 1
    await process_pending(bot, database, 1, now=base + timedelta(hours=39, minutes=30))
    assert r1_count(bot) == 1
    assert r24_count(bot) == 1


@pytest.mark.asyncio
async def test_cancel_after_reschedule_stops_reminders(db):
    database, service_id = db
    bot = FakeBot()
    start = snap(utc_now() + timedelta(hours=30))
    booking_id = make_booking(database, service_id, start)
    await process_pending(bot, database, 1, now=start - timedelta(hours=23))
    assert r24_count(bot) == 1
    new_id = database.reschedule_booking(booking_id, snap(utc_now() + timedelta(hours=26)))
    database.cancel_booking(new_id)
    bot.send_message.reset_mock()
    await process_pending(bot, database, 1, now=utc_now() + timedelta(hours=25))
    await process_pending(bot, database, 1, now=utc_now() + timedelta(hours=25, minutes=30))
    assert reminder_texts(bot) == []
    assert database.statistics()["all"]["reminders"] == 1


# ------------------------------------------------------------- связи: backup и demo-очистка

def test_backup_restore_preserves_reschedule_links(tmp_path):
    db_path = tmp_path / "salon.db"
    database = SalonDB(str(db_path), master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "00:00", "23:59", None, None)
    booking_id = make_booking(database, service_id, utc_now() + timedelta(days=10))
    database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    database.close()
    backup_path = create_backup(db_path)
    verify_backup(backup_path)
    target = tmp_path / "restored.db"
    restore_backup(backup_path, target)
    restored = SalonDB(str(target), master_id=1)
    try:
        assert len(links(restored)) == 1
        stats = restored.statistics()
        assert stats["all"]["link"] == 1 and stats["all"]["cancelled"] == 0
    finally:
        restored.close()


def test_demo_cleanup_with_reschedule_links(db):
    database, service_id = db
    client_id = database.create_client(1, "Ольга (демо)", "+79990000555", demo=True)
    booking_id = database.create_booking(client_id, service_id, snap(utc_now() + timedelta(days=10)))
    database.reschedule_booking(booking_id, snap(utc_now() + timedelta(days=11)))
    cleanup_demo_data(database)  # не должно падать с FOREIGN KEY ошибкой
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
    assert len(links(database)) == 0


# ------------------------------------------------------------- /healthz

@pytest.fixture
def app_env():
    database = SalonDB(":memory:", master_id=MASTER)
    service_id = database.add_service("Маникюр", 2000, 60)
    assert service_id
    bot = FakeBot()
    app = create_app(bot, database, MASTER, BOT_TOKEN)
    yield database, app
    database.close()


@pytest.mark.asyncio
async def test_healthz_ok_without_auth(app_env):
    _, app = app_env
    client = TestClient(TestServer(app))
    await client.start_server()
    response = await client.get("/healthz")  # без initData
    payload = await response.json()
    await client.close()
    assert response.status == 200
    assert payload == {"status": "ok"}


@pytest.mark.asyncio
async def test_healthz_503_without_internals(app_env):
    database, app = app_env
    database.close()  # сломанное соединение
    client = TestClient(TestServer(app))
    await client.start_server()
    response = await client.get("/healthz")
    body = await response.text()
    await client.close()
    assert response.status == 503
    assert "SELECT" not in body and "Traceback" not in body
    assert ":memory:" not in body and BOT_TOKEN not in body


@pytest.mark.asyncio
async def test_api_still_requires_init_data(app_env):
    _, app = app_env
    client = TestClient(TestServer(app))
    await client.start_server()
    response = await client.get("/api/services")
    await client.close()
    assert response.status == 401
