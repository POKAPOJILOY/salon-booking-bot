"""Stage 4.3: SB-03 сбой уведомления клиента, SB-04 падение Mini App,
SB-05 сброс SettingStates, SB-07 человеческий ввод интервалов."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiohttp.test_utils import TestClient, TestServer

import admin
import bot as bot_module
import client as client_module
import config
import texts
from database import SalonDB, local_time
from keyboards import reinvite_keyboard, start_webapp_keyboard
from test_stage4 import (
    DummySession, callback, click, edited_texts, fsm, incoming, message,
)
from test_webapp import (
    BOT_TOKEN, CLIENT, MASTER, FakeBot, first_slot, master_headers, slot_datetime,
)
from webapp import APP_HTML, create_app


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


@pytest.fixture
def env():
    database = SalonDB(":memory:", master_id=MASTER)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", None, None)
    bot = FakeBot()
    app = create_app(bot, database, MASTER, BOT_TOKEN)
    yield database, service_id, bot, app
    database.close()


async def web_client(env):
    client = TestClient(TestServer(env[3]))
    await client.start_server()
    return client


def failing_send():
    return AsyncMock(side_effect=TelegramBadRequest(
        SendMessage(chat_id=CLIENT, text="x"), "Bad Request: chat not found",
    ))


def fsm_key(user_id=1):
    return StorageKey(bot_id=1, chat_id=user_id, user_id=user_id)


def two_bookings_same_weekday(database, service_id, tg_id=42):
    """Две непересекающиеся записи в один день; первая — с tg_id клиента."""
    by_day = {}
    for slot in database.next_slots(service_id, limit=40):
        by_day.setdefault(local_time(slot.isoformat()).date(), []).append(slot)
    for day_slots in by_day.values():
        if len(day_slots) >= 2 and day_slots[-1] - day_slots[0] >= timedelta(minutes=60):
            break
    else:
        raise AssertionError("не нашлось дня с двумя непересекающимися слотами")
    first, second = day_slots[0], next(
        s for s in day_slots[1:] if s - day_slots[0] >= timedelta(minutes=60)
    )
    id1 = database.create_client_with_booking(tg_id, "Анна", "+79990000000", service_id, first)
    id2 = database.create_client_with_booking(None, "Борис", "+79990000001", service_id, second)
    return id1, id2, local_time(first.isoformat()).weekday()


# ------------------------------------------------------------- SB-03, Telegram

@pytest.mark.asyncio
async def test_cancel_with_successful_notification_shows_plain_success(harness):
    database, service_id, bot, session, _, _ = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(CLIENT, "Анна", "+79990000000", service_id, start)
    await dp_cancel(harness, booking_id)
    assert database.get_booking(booking_id)["status"] == "cancelled"
    assert any(isinstance(c, SendMessage) and c.chat_id == CLIENT for c in session.calls)
    assert texts.NOTIFY_FAILED not in edited_texts(session)[-1]


async def dp_cancel(harness, booking_id):
    database, _, bot, _, _, dp = harness
    await dp.feed_update(bot, click(f"admin_cancel_yes:{booking_id}"), db=database, master_id=1)


@pytest.mark.asyncio
async def test_cancel_notify_failure_warns_master(harness, monkeypatch):
    database, service_id, bot, session, _, _ = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(CLIENT, "Анна", "+79990000000", service_id, start)
    monkeypatch.setattr(bot, "send_message", failing_send())
    await dp_cancel(harness, booking_id)
    assert database.get_booking(booking_id)["status"] == "cancelled", "отмена в БД не откатывается"
    assert texts.NOTIFY_FAILED in edited_texts(session)[-1]


@pytest.mark.asyncio
async def test_cancel_without_tg_id_has_no_false_warning(harness):
    database, service_id, bot, session, _, _ = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    await dp_cancel(harness, booking_id)
    assert database.get_booking(booking_id)["status"] == "cancelled"
    assert texts.NOTIFY_FAILED not in edited_texts(session)[-1]
    assert not any(isinstance(c, SendMessage) for c in session.calls)


@pytest.mark.asyncio
async def test_reschedule_notify_failure_warns_master(harness, monkeypatch):
    database, service_id, bot, session, _, dp = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(CLIENT, "Анна", "+79990000000", service_id, start)
    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    day = database.available_dates(service_id)[0]
    await dp.feed_update(bot, click(f"admin_reschedule_date:{day.isoformat()}"), db=database, master_id=1)
    slot = next(s for s in database.available_slots(service_id, day) if s != start)
    monkeypatch.setattr(bot, "send_message", failing_send())
    await dp.feed_update(bot, click(f"admin_reschedule_time:{slot.isoformat()}"), db=database, master_id=1)
    assert database.get_booking(booking_id)["status"] == "cancelled", (
        "старая запись заменена новой — перенос в БД не откатывается"
    )
    assert texts.NOTIFY_FAILED in edited_texts(session)[-1]


@pytest.mark.asyncio
async def test_pending_schedule_kept_and_alert_on_notify_failure(harness, monkeypatch):
    database, service_id, bot, session, storage, dp = harness
    id1, id2, weekday = two_bookings_same_weekday(database, service_id)
    await dp.feed_update(bot, click(f"sched_off:{weekday}"), db=database, master_id=1)
    assert "Нужно решить" in edited_texts(session)[-1]
    monkeypatch.setattr(bot, "send_message", failing_send())
    await dp_cancel(harness, id1)
    assert database.get_booking(id1)["status"] == "cancelled"
    assert "Нужно решить: 1 запись" in edited_texts(session)[-1], (
        "сценарий конфликтов продолжается с актуальным списком"
    )
    answers = [c for c in session.calls if isinstance(c, AnswerCallbackQuery)]
    assert any(a.text == texts.NOTIFY_FAILED_ALERT and a.show_alert for a in answers), (
        "предупреждение не теряется за экраном конфликтов"
    )
    data = await storage.get_data(fsm_key())
    assert data.get("pending_schedule"), "pending_schedule не стёрт"


# ------------------------------------------------------------- SB-03, Mini App

@pytest.mark.asyncio
async def test_day_cancel_returns_notification_failed_flag(env):
    database, service_id, bot, _ = env
    day, start_time = first_slot(database, service_id)
    booking_id = database.create_client_with_booking(
        CLIENT, "Анна", "+79990000000", service_id, slot_datetime(day, start_time),
    )
    bot.send_message = failing_send()
    client = await web_client(env)
    response = await client.post("/api/day/cancel", headers=master_headers(), json={"booking_id": booking_id})
    assert response.status == 200, "действие успешно, HTTP-ошибки нет"
    payload = await response.json()
    assert payload == {"ok": True, "notification_failed": True}
    assert database.get_booking(booking_id)["status"] == "cancelled"
    await client.close()


@pytest.mark.asyncio
async def test_day_cancel_without_tg_id_reports_no_failure(env):
    database, service_id, bot, _ = env
    day, start_time = first_slot(database, service_id)
    booking_id = database.create_client_with_booking(
        None, "Анна", "+79990000000", service_id, slot_datetime(day, start_time),
    )
    client = await web_client(env)
    response = await client.post("/api/day/cancel", headers=master_headers(), json={"booking_id": booking_id})
    assert response.status == 200
    payload = await response.json()
    assert payload == {"ok": True, "notification_failed": False}
    bot.send_message.assert_not_called()
    await client.close()


def test_app_html_handles_notification_failed():
    assert "notification_failed" in APP_HTML, "Mini App показывает предупреждение мастеру"


# ------------------------------------------------------------- SB-04

@pytest.mark.asyncio
async def test_webapp_crash_disables_webapp_links(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")

    async def boom():
        raise RuntimeError("server died")

    task = asyncio.ensure_future(boom())
    task.add_done_callback(bot_module._webapp_crashed)
    with pytest.raises(RuntimeError):
        await task
    await asyncio.sleep(0)
    assert config.WEBAPP_PUBLIC_URL == "", "после падения HTTP-сервера новые экраны — fallback"
    markup = reinvite_keyboard(1)
    assert all(
        not getattr(b, "web_app", None) for row in markup.inline_keyboard for b in row
    )
    assert start_webapp_keyboard() is None


@pytest.mark.asyncio
async def test_webapp_cancellation_is_not_a_crash(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")

    async def sleeper():
        await asyncio.sleep(60)

    task = asyncio.ensure_future(sleeper())
    task.add_done_callback(bot_module._webapp_crashed)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0)
    assert config.WEBAPP_PUBLIC_URL == "https://salon.example"


@pytest.mark.asyncio
async def test_webapp_clean_exit_keeps_url(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")

    async def ok():
        return None

    task = asyncio.ensure_future(ok())
    task.add_done_callback(bot_module._webapp_crashed)
    await task
    await asyncio.sleep(0)
    assert config.WEBAPP_PUBLIC_URL == "https://salon.example"


# ------------------------------------------------------------- SB-05

@pytest.mark.asyncio
async def test_settings_return_resets_input_state(db):
    database, _ = db
    state = fsm()
    await state.update_data(pending_schedule={"weekday": 0, "working": False})
    await admin.setting_start(callback("setting:min_notice_hours"), state)
    assert await state.get_state() == admin.SettingStates.value.state
    await admin.settings(callback("admin_settings"), state, database)
    assert await state.get_state() is None
    data = await state.get_data()
    assert data.get("setting") is None
    assert data.get("pending_schedule") == {"weekday": 0, "working": False}, (
        "данные других сценариев не стираются"
    )


@pytest.mark.asyncio
async def test_settings_back_then_plain_text_does_not_change_setting(harness):
    database, _, bot, _, storage, dp = harness
    before = database.get_master()["min_notice_hours"]
    await dp.feed_update(bot, click("setting:min_notice_hours"), db=database, master_id=1)
    assert await storage.get_state(fsm_key()) == admin.SettingStates.value.state
    await dp.feed_update(bot, click("admin_settings"), db=database, master_id=1)
    assert await storage.get_state(fsm_key()) is None
    await dp.feed_update(bot, incoming("15"), db=database, master_id=1)
    assert database.get_master()["min_notice_hours"] == before


# ------------------------------------------------------------- SB-07

@pytest.mark.parametrize("raw", [
    "9:00-10:00",
    "09:00-10:00",
    "09:00 - 10:00",
    "9:00–10:00",
    "9:00 — 10:00",
    "9:00 - 10:00",
    " 9:00-10:00 ",
])
def test_parse_interval_accepts_human_formats(raw):
    assert admin.parse_interval(raw) == ("09:00", "10:00")


@pytest.mark.parametrize("raw", [
    "25:00-10:00",
    "9:60-10:00",
    "24:00-25:00",
    "10:00-9:00",
    "9:00-9:00",
    "abc",
    "9:00",
    "9:00-10:00 завтра",
    "9:0-10:00",
    "9-00-10-00",
])
def test_parse_interval_rejects_invalid(raw):
    with pytest.raises(ValueError):
        admin.parse_interval(raw)
