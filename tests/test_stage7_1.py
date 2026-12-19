"""Stage 7.1: сетка слотов при переносе — по исторической длительности записи
и с исключением самой переносимой записи (SB-11).

Регрессии на дефект: available_slots/available_dates и клавиатуры строились по
текущей services.duration_min и не исключали переносимую запись, из-за чего UI
скрывал допустимое время (60→90) или предлагал заведомо недоступное (90→60),
хотя reschedule_booking уже считал по исторической длительности.
"""

from datetime import datetime, time, timedelta
from types import SimpleNamespace

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, EditMessageCaption, EditMessageText

import admin
import client as client_module
import texts
from database import LOCAL_TZ, SalonDB, SlotUnavailable, local_time, utc_now
from keyboards import times_keyboard
from test_stage4 import DummySession, click, edited_texts, incoming


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


@pytest.fixture
def harness():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    session = DummySession()
    bot = Bot("1:TEST", session=session)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    admin.router._parent_router = None
    client_module.router._parent_router = None
    dp.include_router(admin.router)
    dp.include_router(client_module.router)
    admin._panel_messages.clear()
    yield database, service_id, bot, session, storage, dp
    admin.router._parent_router = None
    client_module.router._parent_router = None
    admin._panel_messages.clear()
    database.close()


def edit_duration(database, service_id, duration_min):
    """Имитация изменения длительности услуги в прайсе (UI редактирования нет)."""
    database.conn.execute(
        "UPDATE services SET duration_min = ? WHERE id = ?", (duration_min, service_id)
    )


def tomorrow():
    return (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()


def at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=LOCAL_TZ)


def booking_at(database, service_id, tg_id, moment, name="Анна"):
    client_id = database.upsert_client(tg_id, name, f"+79990000{tg_id % 1000:03d}")
    return database.create_booking(client_id, service_id, moment)


def keyboard_times(markup):
    return [
        b.text
        for row in markup.inline_keyboard
        for b in row
        if b.callback_data and ":" in b.callback_data
        and b.callback_data.split(":", 1)[0] in {"time", "admin_reschedule_time"}
    ]


def last_edit_markup(session):
    edits = [
        call for call in session.calls
        if isinstance(call, (EditMessageText, EditMessageCaption)) and call.reply_markup
    ]
    return edits[-1].reply_markup


def answers(session):
    return [call.text or "" for call in session.calls if isinstance(call, AnswerCallbackQuery)]


# ------------------------------------------------------------------ DB-уровень

def test_grid_60_to_90_shows_historically_valid_slot(db):
    """История 60 → прайс 90: кнопка 11:00 допустима и видна."""
    database, service_id = db
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, service_id, 90)

    times = keyboard_times(
        times_keyboard(database, service_id, day, duration_min=60, exclude_booking_id=booking_id)
    )
    assert "11:00" in times, "исторические 60 минут: 11:00–12:00 допустимо"
    # Дефектная старая сетка (по актуальным 90 минутам) скрывала этот слот.
    old_grid = keyboard_times(times_keyboard(database, service_id, day))
    assert "11:00" not in old_grid
    dates = database.available_dates(
        service_id, duration_min=60, exclude_booking_id=booking_id
    )
    assert day in dates

    new_id = database.reschedule_booking(booking_id, at(day, 11))
    new = database.get_booking(new_id)
    assert local_time(new["end_at"]) == at(day, 12)
    assert new["service_name_snapshot"] == "Маникюр"
    assert new["service_price_snapshot"] == 2000
    assert new["service_duration_min_snapshot"] == 60


def test_grid_90_to_60_hides_historically_invalid_slot(db):
    """История 90 → прайс 60: кнопка 11:00 недопустима и скрыта, forged безопасен."""
    database, service_id = db
    long_id = database.add_service("Педикюр", 2500, 90)
    day = tomorrow()
    booking_id = booking_at(database, long_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, long_id, 60)

    times = keyboard_times(
        times_keyboard(database, long_id, day, duration_min=90, exclude_booking_id=booking_id)
    )
    assert "11:00" not in times, "исторические 90 минут: 11:00–12:30 конфликтует с 12:00"
    # Дефектная старая сетка (по актуальным 60 минутам) предлагала этот слот.
    old_grid = keyboard_times(
        times_keyboard(database, long_id, day, exclude_booking_id=booking_id)
    )
    assert "11:00" in old_grid

    start_before = database.get_booking(booking_id)["start_at"]
    with pytest.raises(SlotUnavailable):
        database.reschedule_booking(booking_id, at(day, 11))
    old = database.get_booking(booking_id)
    assert old["status"] == "active"
    assert old["start_at"] == start_before


def test_same_day_excludes_only_rescheduled_booking(db):
    """Same-day: своё освобождаемое время доступно, чужая запись блокирует."""
    database, service_id = db
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")

    times = keyboard_times(
        times_keyboard(database, service_id, day, duration_min=60, exclude_booking_id=booking_id)
    )
    assert "10:00" in times and "10:30" in times, "своё освобождаемое время доступно"
    assert "11:30" not in times, "чужая запись 12:00 продолжает блокировать"
    without_exclusion = keyboard_times(times_keyboard(database, service_id, day, duration_min=60))
    assert "10:00" not in without_exclusion, "без исключения своё время заблокировано"


def test_available_dates_historical_duration_keeps_single_slot_day(db):
    """День с единственным историческим окном не скрывается из списка дат."""
    database, service_id = db
    day = tomorrow()
    database.add_block(day, "10:00", "15:00", "Занято")
    database.add_block(day, "16:00", "19:00", "Занято")
    # Единственное окно 15:00–16:00: 60 минут помещаются, 90 — нет.
    dates_60 = database.available_dates(service_id, duration_min=60)
    dates_90 = database.available_dates(service_id, duration_min=90)
    assert day in dates_60
    assert day not in dates_90


def test_new_booking_grid_uses_current_duration(db):
    """Новая запись и reinvite: сетка по-прежнему по актуальной длительности."""
    database, service_id = db
    day = tomorrow()
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, service_id, 90)
    times = keyboard_times(times_keyboard(database, service_id, day))
    assert "11:00" not in times, "без параметров сетка по актуальным 90 минутам"
    next_slots = database.next_slots(service_id, limit=40)
    slot_day = [s for s in next_slots if s.astimezone(LOCAL_TZ).date() == day]
    assert at(day, 11).astimezone(LOCAL_TZ) not in [s.astimezone(LOCAL_TZ) for s in slot_day]


# ------------------------------------------------------- клиентский dispatcher

@pytest.mark.asyncio
async def test_client_reschedule_flow_60_to_90(harness):
    """Кнопка 11:00 видна клиенту, полный перенос через dispatcher успешен."""
    database, service_id, bot, session, _, dp = harness
    uid = 100
    day = tomorrow()
    booking_id = booking_at(database, service_id, uid, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, service_id, 90)

    await dp.feed_update(bot, click(f"reschedule:{booking_id}", user_id=uid), db=database, master_id=1)
    dates_markup = last_edit_markup(session)
    assert any(day.isoformat() in (b.callback_data or "") for row in dates_markup.inline_keyboard for b in row)

    await dp.feed_update(bot, click(f"date:{day.isoformat()}", user_id=uid), db=database, master_id=1)
    times_markup = last_edit_markup(session)
    assert "11:00" in keyboard_times(times_markup), "клиентская кнопка 11:00 видна"

    slot = at(day, 11).astimezone(LOCAL_TZ).isoformat()
    await dp.feed_update(bot, click(f"time:{slot}", user_id=uid), db=database, master_id=1)
    assert database.get_booking(booking_id)["status"] == "active", "до подтверждения запись не тронута"
    await dp.feed_update(bot, click("reschedule_confirm", user_id=uid), db=database, master_id=1)

    old = database.get_booking(booking_id)
    assert old["status"] == "cancelled"
    new = database.conn.execute(
        "SELECT * FROM bookings WHERE client_id = ? AND status = 'active'", (old["client_id"],)
    ).fetchone()
    assert local_time(new["end_at"]) == at(day, 12)
    assert new["service_duration_min_snapshot"] == 60
    assert any("перенесена" in text for text in edited_texts(session))


@pytest.mark.asyncio
async def test_client_reschedule_flow_90_to_60_forged_is_safe(harness):
    """Кнопки 11:00 нет; поддельный callback отклоняется без изменения записи."""
    database, service_id, bot, session, _, dp = harness
    long_id = database.add_service("Педикюр", 2500, 90)
    uid = 100
    day = tomorrow()
    booking_id = booking_at(database, long_id, uid, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, long_id, 60)

    await dp.feed_update(bot, click(f"reschedule:{booking_id}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click(f"date:{day.isoformat()}", user_id=uid), db=database, master_id=1)
    times_markup = last_edit_markup(session)
    assert "11:00" not in keyboard_times(times_markup), "клиентской кнопки 11:00 нет"

    # Поддельный callback: обходит клавиатуру и доходит до финальной проверки.
    forged = at(day, 11).astimezone(LOCAL_TZ).isoformat()
    await dp.feed_update(bot, click(f"time:{forged}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click("reschedule_confirm", user_id=uid), db=database, master_id=1)

    assert any(texts.SLOT_TAKEN in text for text in answers(session)), "SLOT_TAKEN без traceback"
    old = database.get_booking(booking_id)
    assert old["status"] == "active"
    assert local_time(old["start_at"]) == at(day, 10), "старая запись не изменилась"
    assert edited_texts(session), "экран дат показан заново"
    assert texts.CHOOSE_DATE in edited_texts(session)[-1]


# -------------------------------------------------------- мастерский dispatcher

@pytest.mark.asyncio
async def test_admin_reschedule_flow_60_to_90(harness):
    """Мастер: кнопка 11:00 видна, перенос через dispatcher успешен."""
    database, service_id, bot, session, _, dp = harness
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, service_id, 90)

    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    dates_markup = last_edit_markup(session)
    assert any(day.isoformat() in (b.callback_data or "") for row in dates_markup.inline_keyboard for b in row)

    await dp.feed_update(bot, click(f"admin_reschedule_date:{day.isoformat()}"), db=database, master_id=1)
    times_markup = last_edit_markup(session)
    assert "11:00" in keyboard_times(times_markup), "мастерская кнопка 11:00 видна"

    slot = at(day, 11).astimezone(LOCAL_TZ).isoformat()
    await dp.feed_update(bot, click(f"admin_reschedule_time:{slot}"), db=database, master_id=1)
    old = database.get_booking(booking_id)
    assert old["status"] == "cancelled"
    new = database.conn.execute(
        "SELECT * FROM bookings WHERE client_id = ? AND status = 'active'", (old["client_id"],)
    ).fetchone()
    assert local_time(new["end_at"]) == at(day, 12)
    assert new["service_duration_min_snapshot"] == 60


@pytest.mark.asyncio
async def test_admin_reschedule_flow_90_to_60_forged_is_safe(harness):
    """Мастер: кнопки 11:00 нет; поддельный callback отклоняется, запись цела."""
    database, service_id, bot, session, _, dp = harness
    long_id = database.add_service("Педикюр", 2500, 90)
    day = tomorrow()
    booking_id = booking_at(database, long_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    edit_duration(database, long_id, 60)

    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_reschedule_date:{day.isoformat()}"), db=database, master_id=1)
    times_markup = last_edit_markup(session)
    assert "11:00" not in keyboard_times(times_markup), "мастерской кнопки 11:00 нет"

    forged = at(day, 11).astimezone(LOCAL_TZ).isoformat()
    await dp.feed_update(bot, click(f"admin_reschedule_time:{forged}"), db=database, master_id=1)
    assert any(texts.SLOT_TAKEN in text for text in answers(session)), "SLOT_TAKEN без traceback"
    old = database.get_booking(booking_id)
    assert old["status"] == "active"
    assert local_time(old["start_at"]) == at(day, 10), "старая запись не изменилась"
    active = database.conn.execute(
        "SELECT COUNT(*) AS n FROM bookings WHERE client_id = ? AND status = 'active'",
        (old["client_id"],),
    ).fetchone()["n"]
    assert active == 1, "дубликатов и частичного переноса нет"
