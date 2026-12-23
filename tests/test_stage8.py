"""Stage 8: редактирование услуги через Telegram UI мастера.

Карточка услуги получила действия изменения названия, цены и длительности —
каждое поле редактируется отдельным коротким FSM (показать текущее значение →
запросить новое → валидация как при добавлении → сохранить → обновлённая
карточка). Поведение SB-11 не ломается: существующие записи хранят снимки,
новые записи идут по актуальному прайсу, перенос — по исторической
длительности с исключением самой записи.
"""

from datetime import datetime, time, timedelta

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import EditMessageCaption, EditMessageText, SendMessage

import admin
import client as client_module
import texts
from database import LOCAL_TZ, SalonDB, local_time, utc_now
from keyboards import times_keyboard
from test_stage4 import DummySession, click, incoming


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


def fsm_key(user_id=1):
    return StorageKey(bot_id=1, chat_id=user_id, user_id=user_id)


def last_send(session):
    sends = [c for c in session.calls if isinstance(c, SendMessage)]
    return sends[-1]


def last_edit(session):
    edits = [c for c in session.calls if isinstance(c, (EditMessageText, EditMessageCaption))]
    return edits[-1]


def button_data(markup):
    return [
        b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data
    ]


def tomorrow():
    return (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()


def at(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), tzinfo=LOCAL_TZ)


def booking_at(database, service_id, tg_id, moment, name="Анна"):
    client_id = database.upsert_client(tg_id, name, f"+79990000{tg_id % 1000:03d}")
    return database.create_booking(client_id, service_id, moment)


async def open_card(bot, dp, session, database, service_id):
    await dp.feed_update(bot, click(f"service_card:{service_id}"), db=database, master_id=1)
    return last_edit(session)


# ------------------------------------------------------------------ FSM пути

@pytest.mark.asyncio
async def test_edit_duration_60_90_60_full_dispatcher(harness):
    """Полный путь: 60 → 90 → 60 через callback и сообщения мастера."""
    database, service_id, bot, session, storage, dp = harness
    edit = await open_card(bot, dp, session, database, service_id)
    assert "60 минут" in edit.text
    data = button_data(edit.reply_markup)
    assert f"service_edit:duration_min:{service_id}" in data

    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    prompt = last_edit(session)
    assert "Текущая длительность: 60 минут" in prompt.text
    assert await storage.get_state(fsm_key()) is not None

    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)
    card = last_send(session)
    assert "90 минут" in card.text
    assert database.get_service(service_id)["duration_min"] == 90
    assert await storage.get_state(fsm_key()) is None, "FSM очищен после сохранения"

    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    assert "Текущая длительность: 90 минут" in last_edit(session).text
    await dp.feed_update(bot, incoming("60"), db=database, master_id=1)
    assert "60 минут" in last_send(session).text
    assert database.get_service(service_id)["duration_min"] == 60


@pytest.mark.asyncio
async def test_edit_name_and_price_via_handlers(harness):
    """Название и цена редактируются через реальные handlers; остальное цело."""
    database, service_id, bot, session, _, dp = harness

    await dp.feed_update(
        bot, click(f"service_edit:name:{service_id}"), db=database, master_id=1
    )
    assert "Текущее название: Маникюр" in last_edit(session).text
    await dp.feed_update(bot, incoming("  Маникюр PRO  "), db=database, master_id=1)
    card = last_send(session)
    assert "Маникюр PRO" in card.text
    service = database.get_service(service_id)
    assert service["name"] == "Маникюр PRO", "пробелы обрезаны"
    assert service["price"] == 2000 and service["duration_min"] == 60

    await dp.feed_update(
        bot, click(f"service_edit:price:{service_id}"), db=database, master_id=1
    )
    assert "Текущая цена: 2 000" in last_edit(session).text
    await dp.feed_update(bot, incoming("2500"), db=database, master_id=1)
    card = last_send(session)
    assert "2 500" in card.text
    service = database.get_service(service_id)
    assert service["price"] == 2500
    assert service["name"] == "Маникюр PRO" and service["duration_min"] == 60


# ------------------------------------------------------------------ SB-11

@pytest.mark.asyncio
async def test_new_booking_after_ui_edit_uses_new_params(harness):
    """Новая запись после 60 → 90 получает 90 минут и актуальные снимки."""
    database, service_id, bot, session, _, dp = harness
    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)
    await dp.feed_update(
        bot, click(f"service_edit:name:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("Маникюр PRO"), db=database, master_id=1)
    await dp.feed_update(
        bot, click(f"service_edit:price:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("2500"), db=database, master_id=1)

    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    booking = database.get_booking(booking_id)
    assert booking["service_name_snapshot"] == "Маникюр PRO"
    assert booking["service_price_snapshot"] == 2500
    assert booking["service_duration_min_snapshot"] == 90
    assert local_time(booking["end_at"]) == local_time(booking["start_at"]) + timedelta(minutes=90)


@pytest.mark.asyncio
async def test_old_booking_keeps_snapshots_after_ui_edit(harness):
    """Старая 60-минутная запись после смены прайса хранит прежние снимки."""
    database, service_id, bot, session, _, dp = harness
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)
    await dp.feed_update(
        bot, click(f"service_edit:price:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("2500"), db=database, master_id=1)

    booking = database.get_booking(booking_id)
    assert booking["service_name"] == "Маникюр"
    assert booking["price"] == 2000
    assert booking["duration_min"] == 60
    card = texts.client_card(booking)
    assert "Маникюр" in card and "2 000" in card
    stats = database.statistics()
    database.conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (booking_id,))
    assert database.statistics()["all"]["revenue"] == 2000


@pytest.mark.asyncio
async def test_reschedule_after_ui_edit_stays_historical(harness):
    """Перенос старой записи после 60 → 90 остаётся 60-минутным; same-day
    сетка исключает собственную запись."""
    database, service_id, bot, session, _, dp = harness
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    booking_at(database, service_id, 200, at(day, 12), name="Ольга")
    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)

    markup = times_keyboard(
        database, service_id, day,
        duration_min=database.get_booking(booking_id)["service_duration_min_snapshot"],
        exclude_booking_id=booking_id,
    )
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "11:00" in labels, "исторические 60 минут: 11:00–12:00 допустимо"
    assert "10:00" in labels, "своя запись исключена из конфликтов"

    new_id = database.reschedule_booking(booking_id, at(day, 11))
    new = database.get_booking(new_id)
    assert local_time(new["end_at"]) == at(day, 12)
    assert new["service_duration_min_snapshot"] == 60


@pytest.mark.asyncio
async def test_revert_90_to_60_affects_only_new_bookings(harness):
    """Обратное изменение 90 → 60 влияет только на новые записи."""
    database, service_id, bot, session, _, dp = harness
    day = tomorrow()
    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)
    long_id = booking_at(database, service_id, 100, at(day, 10))

    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("60"), db=database, master_id=1)
    short_id = booking_at(database, service_id, 200, at(day, 14), name="Ольга")

    long_booking = database.get_booking(long_id)
    assert long_booking["service_duration_min_snapshot"] == 90
    assert local_time(long_booking["end_at"]) == local_time(long_booking["start_at"]) + timedelta(minutes=90)
    short_booking = database.get_booking(short_id)
    assert short_booking["service_duration_min_snapshot"] == 60
    assert local_time(short_booking["end_at"]) == local_time(short_booking["start_at"]) + timedelta(minutes=60)


# ------------------------------------------------------------------ валидация

@pytest.mark.asyncio
async def test_invalid_inputs_not_saved_and_state_kept(harness):
    """Некорректные значения не сохраняются; состояние не очищается."""
    database, service_id, bot, session, storage, dp = harness

    # Название: пустое и слишком длинное отклоняются, валидное затем сохраняется.
    await dp.feed_update(
        bot, click(f"service_edit:name:{service_id}"), db=database, master_id=1
    )
    await dp.feed_update(bot, incoming("   "), db=database, master_id=1)
    await dp.feed_update(bot, incoming("Я" * 101), db=database, master_id=1)
    assert database.get_service(service_id)["name"] == "Маникюр"
    assert await storage.get_state(fsm_key()) is not None, "FSM не очищен при ошибке"
    await dp.feed_update(bot, incoming("Маникюр люкс"), db=database, master_id=1)
    assert database.get_service(service_id)["name"] == "Маникюр люкс"

    # Цена: отрицательная, выше максимума и не число отклоняются.
    await dp.feed_update(
        bot, click(f"service_edit:price:{service_id}"), db=database, master_id=1
    )
    for bad in ("-1", "1000001", "abc"):
        await dp.feed_update(bot, incoming(bad), db=database, master_id=1)
    assert database.get_service(service_id)["price"] == 2000
    assert await storage.get_state(fsm_key()) is not None
    await dp.feed_update(bot, incoming("0"), db=database, master_id=1)
    assert database.get_service(service_id)["price"] == 0, "0 ₽ — валидная цена"

    # Длительность: ниже минимума и выше максимума отклоняются.
    await dp.feed_update(
        bot, click(f"service_edit:duration_min:{service_id}"), db=database, master_id=1
    )
    for bad in ("4", "721", "abc"):
        await dp.feed_update(bot, incoming(bad), db=database, master_id=1)
    assert database.get_service(service_id)["duration_min"] == 60
    assert await storage.get_state(fsm_key()) is not None
    await dp.feed_update(bot, incoming("45"), db=database, master_id=1)
    assert database.get_service(service_id)["duration_min"] == 45


@pytest.mark.asyncio
async def test_cancel_returns_to_same_card_and_clears_state(harness):
    """«Отмена» очищает FSM и возвращает в карточку той же услуги."""
    database, service_id, bot, session, storage, dp = harness
    await dp.feed_update(
        bot, click(f"service_edit:name:{service_id}"), db=database, master_id=1
    )
    assert await storage.get_state(fsm_key()) is not None
    await dp.feed_update(
        bot, click(f"service_edit_cancel:{service_id}"), db=database, master_id=1
    )
    assert await storage.get_state(fsm_key()) is None
    card = last_edit(session)
    assert "Маникюр" in card.text
    assert f"service_edit:name:{service_id}" in button_data(card.reply_markup)
    assert database.get_service(service_id)["name"] == "Маникюр"


@pytest.mark.asyncio
async def test_stale_and_missing_service_are_safe(harness):
    """Устаревший callback, отсутствующая услуга и ввод без состояния."""
    database, service_id, bot, session, storage, dp = harness
    other_id = database.add_service("Педикюр", 2500, 90)

    # Кнопка редактирования удалённой услуги.
    await dp.feed_update(
        bot, click("service_edit:name:9999"), db=database, master_id=1
    )
    assert texts.STALE_SCREEN in last_edit(session).text

    # Услуга удалена между открытием редактирования и вводом.
    await dp.feed_update(
        bot, click(f"service_edit:name:{service_id}"), db=database, master_id=1
    )
    database.delete_service(service_id)
    database.conn.execute("DELETE FROM services WHERE id = ?", (service_id,))
    await dp.feed_update(bot, incoming("Новое имя"), db=database, master_id=1)
    assert await storage.get_state(fsm_key()) is None
    other = database.get_service(other_id)
    assert other["name"] == "Педикюр", "другая услуга не изменена"
    assert database.conn.execute("SELECT COUNT(*) AS n FROM services").fetchone()["n"] == 1


# ------------------------------------------------------------- прежние сценарии

@pytest.mark.asyncio
async def test_add_toggle_delete_still_work(harness):
    """Добавление, отключение, включение и удаление услуги не сломаны."""
    database, _, bot, session, storage, dp = harness
    await dp.feed_update(bot, click("service_add"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("Педикюр"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("2500"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("90"), db=database, master_id=1)
    service = database.conn.execute(
        "SELECT * FROM services WHERE name = 'Педикюр'"
    ).fetchone()
    assert service is not None and service["price"] == 2500 and service["duration_min"] == 90
    assert await storage.get_state(fsm_key()) is None

    await dp.feed_update(
        bot, click(f"service_toggle:{service['id']}:False"), db=database, master_id=1
    )
    assert database.get_service(service["id"])["is_active"] == 1, "только подтверждение удаляет"
    assert "Удалить услугу" in last_edit(session).text
    await dp.feed_update(
        bot, click(f"service_toggle:{service['id']}:True"), db=database, master_id=1
    )
    assert database.get_service(service["id"])["is_active"] == 1
    await dp.feed_update(
        bot, click(f"service_delete:{service['id']}"), db=database, master_id=1
    )
    assert database.get_service(service["id"])["is_active"] == 1, "сначала подтверждение"
    assert "Удалить услугу" in last_edit(session).text
    await dp.feed_update(
        bot, click(f"service_delete_confirm:{service['id']}"), db=database, master_id=1
    )
    assert database.get_service(service["id"])["is_active"] == 0, "мягкое удаление"
    await dp.feed_update(
        bot, click(f"service_toggle:{service['id']}:True"), db=database, master_id=1
    )
    assert database.get_service(service["id"])["is_active"] == 0, "старый True не восстанавливает"


def test_update_service_whitelist():
    """Белый список полей update_service: чужие поля и пустое обновление отклоняются."""
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    updated = database.update_service(service_id, duration_min=90)
    assert updated["duration_min"] == 90
    assert updated["name"] == "Маникюр" and updated["price"] == 2000
    with pytest.raises(ValueError):
        database.update_service(service_id, is_active=0)
    with pytest.raises(ValueError):
        database.update_service(service_id, master_id=2)
    with pytest.raises(ValueError):
        database.update_service(service_id)
    with pytest.raises(ValueError):
        database.update_service(9999, name="Нет такой")
    with pytest.raises(ValueError):
        database.update_service(service_id, name="")
    assert database.get_service(service_id)["name"] == "Маникюр"
    database.close()
