"""Stage 4: панель мастера в Telegram, критические исправления."""

import logging
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import EditMessageCaption, EditMessageText, GetMe, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User
from aiohttp.test_utils import TestClient, TestServer

import admin
import client as client_module
import config
import texts
from client import valid_phone
from database import LOCAL_TZ, SalonDB, SlotUnavailable, db_time, local_time, utc_now, service_quote
from keyboards import master_reply_menu
from scheduler import process_pending
from test_webapp import BOT_TOKEN, CLIENT, MASTER, client_headers, first_slot, make_init_data
from webapp import create_app


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


def fsm(user_id=1):
    return FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def callback(data, user_id=1):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(
            edit_text=AsyncMock(),
            delete=AsyncMock(),
            answer=AsyncMock(),
        ),
        answer=AsyncMock(),
    )


def message(text, user_id=1):
    return SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id, username="test"),
        answer=AsyncMock(),
    )


class FakeBot:
    def __init__(self):
        self.send_message = AsyncMock()
        self.methods = []

    async def __call__(self, method):
        self.methods.append(method)
        return SimpleNamespace(message_id=100)


# ------------------------------------------------------------- клавиатура

def test_master_reply_menu_never_uses_webapp_even_with_public_url(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    menu = master_reply_menu()
    assert [button.text for row in menu.keyboard for button in row] == [
        texts.MASTER_PANEL, texts.MASTER_TODAY, texts.MASTER_ADD,
    ]
    assert all(not getattr(button, "web_app", None) for row in menu.keyboard for button in row)


# ------------------------------------------------------------- dispatcher

class DummySession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=len(self.calls), date=datetime.now(),
                chat=Chat(id=method.chat_id, type="private"), text=method.text,
            )
        if isinstance(method, SendPhoto):
            return Message(
                message_id=len(self.calls), date=datetime.now(),
                chat=Chat(id=method.chat_id, type="private"),
                photo=[PhotoSize(file_id="banner_file_id", file_unique_id="u1", width=100, height=100)],
                caption=method.caption,
            )
        if isinstance(method, GetMe):
            return User(id=1, is_bot=True, first_name="salon", username="salon_test_bot")
        return True

    async def stream_content(self, *args, **kwargs):
        raise NotImplementedError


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


def incoming(text, user_id=1):
    return Update(
        update_id=1,
        message=Message(
            message_id=1, date=datetime.now(),
            chat=Chat(id=user_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Мастер"),
            text=text,
        ),
    )


def click(data, user_id=1):
    return Update(
        update_id=2,
        callback_query=CallbackQuery(
            id="q1",
            from_user=User(id=user_id, is_bot=False, first_name="Мастер"),
            chat_instance="chat",
            message=Message(
                message_id=50, date=datetime.now(),
                chat=Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name="Мастер"),
                text="Экран",
            ),
            data=data,
        ),
    )


def sent_texts(session):
    return [call.text for call in session.calls if isinstance(call, SendMessage)]


def edited_texts(session):
    return [
        call.text if isinstance(call, EditMessageText) else call.caption
        for call in session.calls
        if isinstance(call, (EditMessageText, EditMessageCaption))
    ]


def _conflict_button_labels(session):
    """Подписи кнопок conflict_card:* на последнем отредактированном экране."""
    edits = [
        call for call in session.calls
        if isinstance(call, (EditMessageText, EditMessageCaption))
    ]
    return [
        b.text for row in edits[-1].reply_markup.inline_keyboard for b in row
        if b.callback_data and b.callback_data.startswith("conflict_card:")
    ]


@pytest.mark.asyncio
async def test_start_shows_panel_once_and_button_edits_it(harness):
    database, _, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    photos = [call for call in session.calls if isinstance(call, SendPhoto)]
    assert len(photos) == 1
    assert "Сегодня" in photos[0].caption
    await dp.feed_update(bot, incoming(texts.MASTER_PANEL), db=database, master_id=1)
    photos = [call for call in session.calls if isinstance(call, SendPhoto)]
    assert len(photos) == 1, "повторное открытие панели не должно плодить сообщения"
    captions = [call.caption for call in session.calls if isinstance(call, EditMessageCaption)]
    assert any("Сегодня" in caption for caption in captions)


@pytest.mark.asyncio
async def test_old_reply_labels_still_work_as_aliases(harness):
    database, _, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming(texts.MASTER_SCHEDULE), db=database, master_id=1)
    assert any(texts.WEEK_SCHEDULE_TITLE in text for text in sent_texts(session))
    await dp.feed_update(bot, incoming(texts.MASTER_SETTINGS), db=database, master_id=1)
    assert any("Настройки" in text for text in sent_texts(session))
    await dp.feed_update(bot, incoming(texts.MASTER_ADD), db=database, master_id=1)
    assert any(texts.MANUAL_TITLE in text for text in sent_texts(session))
    # Подписи из самых первых клавиатур с эмодзи — тоже alias.
    await dp.feed_update(bot, incoming("🎛 Панель мастера"), db=database, master_id=1)
    assert any(isinstance(call, SendPhoto) for call in session.calls)
    await dp.feed_update(bot, incoming("📅 Сегодня"), db=database, master_id=1)
    # conftest включает WIDGETS_ENABLED: экран дня уходит виджетом.
    assert any(type(call).__name__ == "SendWidget" for call in session.calls)


@pytest.mark.asyncio
async def test_panel_sections_navigate_by_editing_single_message(harness):
    database, _, bot, session, _, dp = harness
    await dp.feed_update(bot, click("panel:schedule"), db=database, master_id=1)
    assert texts.WEEK_SCHEDULE_TITLE in edited_texts(session)[-1]
    await dp.feed_update(bot, click("sched_day:1"), db=database, master_id=1)
    assert "Вторник" in edited_texts(session)[-1]
    await dp.feed_update(bot, click("panel:schedule"), db=database, master_id=1)
    assert texts.WEEK_SCHEDULE_TITLE in edited_texts(session)[-1]
    await dp.feed_update(bot, click("panel:services"), db=database, master_id=1)
    assert "Услуги" in edited_texts(session)[-1]
    await dp.feed_update(bot, click("panel:blocks"), db=database, master_id=1)
    assert texts.BLOCKS_EMPTY in edited_texts(session)[-1]
    await dp.feed_update(bot, click("panel:settings"), db=database, master_id=1)
    assert "Настройки" in edited_texts(session)[-1]
    await dp.feed_update(bot, click("panel"), db=database, master_id=1)
    assert "Сегодня" in edited_texts(session)[-1]


@pytest.mark.asyncio
async def test_manual_booking_full_path_via_dispatcher(harness):
    database, service_id, bot, session, _, dp = harness
    await dp.feed_update(bot, click("panel:manual"), db=database, master_id=1)
    assert texts.MANUAL_TITLE in edited_texts(session)[-1]
    assert "шаг" not in edited_texts(session)[-1]
    await dp.feed_update(bot, click(f"manual_service:{service_id}"), db=database, master_id=1)
    assert texts.CHOOSE_DATE in edited_texts(session)[-1]
    start = database.next_slots(service_id, limit=1)[0]
    day = start.astimezone(LOCAL_TZ).date()
    await dp.feed_update(bot, click(f"manual_date:{day.isoformat()}"), db=database, master_id=1)
    assert texts.CHOOSE_TIME in edited_texts(session)[-1]
    await dp.feed_update(bot, click(f"manual_time:{start.isoformat()}"), db=database, master_id=1)
    assert texts.ADMIN_MANUAL_NAME.split("\n")[0] in edited_texts(session)[-1]
    await dp.feed_update(bot, incoming("Мария"), db=database, master_id=1)
    assert texts.ADMIN_MANUAL_PHONE.split("\n")[0] in sent_texts(session)[-1]
    await dp.feed_update(bot, incoming("+79990000000"), db=database, master_id=1)
    assert texts.ADMIN_MANUAL_CONFIRM in sent_texts(session)[-1]
    await dp.feed_update(bot, click("manual_confirm"), db=database, master_id=1)
    booking = database.get_booking(1)
    assert booking["source"] == "manual"
    assert booking["client_name"] == "Мария"


@pytest.mark.asyncio
async def test_schedule_day_hours_and_break_via_dispatcher(harness):
    database, _, bot, session, _, dp = harness
    await dp.feed_update(bot, click("sched_day:2"), db=database, master_id=1)
    assert "Среда" in edited_texts(session)[-1]
    await dp.feed_update(bot, click("sched_hours:2"), db=database, master_id=1)
    await dp.feed_update(bot, click("sched_set:2:09:00-18:00"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == 2)
    assert row["work_start"] == "09:00" and row["work_end"] == "18:00"
    await dp.feed_update(bot, click("sched_break:2"), db=database, master_id=1)
    await dp.feed_update(bot, click("sched_setbreak:2:13:00-13:30"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == 2)
    assert row["break_start"] == "13:00" and row["break_end"] == "13:30"
    await dp.feed_update(bot, click("sched_off:2"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == 2)
    assert row["is_working"] == 0
    await dp.feed_update(bot, click("sched_work:2"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == 2)
    assert row["is_working"] == 1


# ------------------------------------------------------------- сетка слотов

def test_off_grid_start_rejected_on_grid_accepted(db):
    database, service_id = db
    tomorrow = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    client_id = database.create_client(None, "Анна", "+79990000000")
    off_grid = datetime.combine(tomorrow, time(10, 7), LOCAL_TZ)
    with pytest.raises(SlotUnavailable):
        database.create_booking(client_id, service_id, off_grid, now=utc_now())
    on_grid = datetime.combine(tomorrow, time(10, 30), LOCAL_TZ)
    booking_id = database.create_booking(client_id, service_id, on_grid, now=utc_now())
    assert database.get_booking(booking_id)


def test_grid_counts_from_work_start_not_midnight(db):
    database, service_id = db
    tomorrow = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    database.set_schedule(tomorrow.weekday(), True, "10:15", "19:00", None, None)
    client_id = database.create_client(None, "Анна", "+79990000000")
    with pytest.raises(SlotUnavailable):
        database.create_booking(
            client_id, service_id, datetime.combine(tomorrow, time(10, 30), LOCAL_TZ), now=utc_now()
        )
    booking_id = database.create_booking(
        client_id, service_id, datetime.combine(tomorrow, time(10, 45), LOCAL_TZ), now=utc_now()
    )
    assert database.get_booking(booking_id)


# ------------------------------------------------------------- блоки

def test_block_overlapping_active_booking_rejected(db):
    database, service_id = db
    tomorrow = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    start = datetime.combine(tomorrow, time(12, 0), LOCAL_TZ)
    client_id = database.create_client(None, "Анна", "+79990000000")
    database.create_booking(client_id, service_id, start, now=utc_now())
    with pytest.raises(ValueError, match="Анна"):
        database.add_block(tomorrow, "12:30", "13:30", "Обед")
    database.add_block(tomorrow, "15:00", "16:00", "Обед")


def test_cancelled_booking_does_not_block_block(db):
    database, service_id = db
    tomorrow = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    start = datetime.combine(tomorrow, time(12, 0), LOCAL_TZ)
    client_id = database.create_client(None, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, start, now=utc_now())
    database.cancel_booking(booking_id)
    database.add_block(tomorrow, "12:30", "13:30", "Обед")


# ------------------------------------------------------------- конфликты расписания

def test_schedule_conflicts_find_only_future_active_bookings(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    local = local_time(start.isoformat())
    database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    weekday = local.weekday()
    conflicts = database.schedule_conflicts(weekday, False, "10:00", "19:00")
    assert [row["client_name"] for row in conflicts] == ["Анна"]
    database.cancel_booking(1)
    assert database.schedule_conflicts(weekday, False, "10:00", "19:00") == []


def test_done_and_past_bookings_do_not_conflict(db):
    database, service_id = db
    now = utc_now()
    client_id = database.create_client(None, "Анна", "+79990000000")
    past = now - timedelta(days=3)
    weekday = local_time(db_time(past)).weekday()
    database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (1, ?, ?, ?, ?, 'done', 'link', ?, 'Маникюр', 2000, 60)",
        (client_id, service_id, db_time(past), db_time(past + timedelta(hours=1)), db_time(past)),
    )
    assert database.schedule_conflicts(weekday, False, "10:00", "19:00") == []


@pytest.mark.asyncio
async def test_conflicting_schedule_not_saved_then_retry_saves(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    local = local_time(start.isoformat())
    database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    weekday = local.weekday()
    state = fsm()
    query = callback(f"sched_off:{weekday}")
    await admin.schedule_make_off(query, state, database)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 1, "расписание с конфликтом не должно сохраняться"
    text = query.message.edit_text.await_args.args[0]
    assert "Нужно решить: 1 запись" in text and "Анна" not in text
    # запись доступна кнопкой
    markup = query.message.edit_text.await_args.kwargs["reply_markup"]
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("Анна" in label for label in labels)
    database.cancel_booking(1)
    retry = callback("sched_retry")
    await admin.schedule_retry(retry, state, database)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 0


# ------------------------------------------------------------- валидация

@pytest.mark.parametrize("phone, ok", [
    ("+7 999 123-45-67", True),
    ("8 (999) 123-45-67", True),
    ("89990000000", True),
    ("+79990000000", True),
    ("+123456789012345", True),
    ("abc9990000000", False),
    ("9990000000 доб. 5", False),
    ("+7+9990000000", False),
    ("7(999)000-00-00 доп", False),
    ("12345", False),
    ("", False),
])
def test_phone_validation(phone, ok):
    assert valid_phone(phone) is ok


@pytest.mark.parametrize("name, price, duration, ok", [
    ("Маникюр", 2000, 60, True),
    ("Педикюр", 0, 5, True),
    ("Долгая услуга", 1_000_000, 720, True),
    ("Демо на весь день", 5000, 600, True),
    ("", 100, 60, False),
    ("x" * 101, 100, 60, False),
    ("Маникюр", -1, 60, False),
    ("Маникюр", 1_000_001, 60, False),
    ("Маникюр", 100, 4, False),
    ("Маникюр", 100, 721, False),
])
def test_service_params_validation(db, name, price, duration, ok):
    database, _ = db
    if ok:
        assert database.add_service(name, price, duration)
    else:
        with pytest.raises(ValueError):
            database.add_service(name, price, duration)


# ------------------------------------------------------------- устаревшие кнопки

@pytest.mark.asyncio
async def test_stale_admin_callbacks_show_safe_screen(db):
    database, _ = db
    for data, handler in (
        ("admin_reschedule_date:2026-12-20", admin.admin_reschedule_date),
        ("admin_reschedule_time:2026-12-20T10:00:00+00:00", admin.admin_reschedule_time),
        ("manual_date:2026-12-20", admin.manual_date),
        ("manual_time:2026-12-20T10:00:00+00:00", admin.manual_time),
        ("manual_confirm", admin.manual_confirm),
        ("sched_retry", admin.schedule_retry),
    ):
        query = callback(data)
        if handler is admin.manual_confirm:
            await handler(query, fsm(), database, FakeBot(), 1)
        elif handler is admin.admin_reschedule_time:
            await handler(query, fsm(), database, FakeBot(), 1)
        elif handler is admin.manual_time:
            await handler(query, fsm())
        else:
            await handler(query, fsm(), database)
        text = query.message.edit_text.await_args.args[0]
        assert text == texts.STALE_SCREEN


@pytest.mark.asyncio
async def test_stale_client_callbacks_do_not_raise(db):
    database, _ = db
    query = callback("date:2026-12-20", user_id=100)
    await client_module.choose_date(query, fsm(100), database)
    query.answer.assert_awaited_with(texts.STALE_SCREEN)
    confirm = callback("confirm", user_id=100)
    await client_module.confirm_booking(confirm, fsm(100), database, FakeBot(), 1)
    confirm.answer.assert_awaited_with(texts.STALE_SCREEN)
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_setting_value_without_context_shows_stale_screen(db):
    database, _ = db
    msg = message("5")
    await admin.setting_value(msg, fsm(), database)
    assert msg.answer.await_args.args[0] == texts.STALE_SCREEN


# ------------------------------------------------------------- атомарность

def test_busy_slot_does_not_create_client_or_change_profile(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    first_id = database.create_client_with_booking(100, "Анна", "+79990000000", service_id, start)
    assert first_id
    with pytest.raises(SlotUnavailable):
        database.create_client_with_booking(100, "Ольга", "+79990000001", service_id, start)
    profile = database.get_client_by_tg(100)
    assert profile["name"] == "Анна" and profile["phone"] == "+79990000000"
    with pytest.raises(SlotUnavailable):
        database.create_client_with_booking(None, "Новый", "+79990000002", service_id, start)
    assert database.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 1
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1


# ------------------------------------------------------------- webapp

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


async def web_client(app):
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.mark.asyncio
async def test_init_data_only_in_url_gets_401(env):
    _, _, _, app = env
    client = await web_client(app)
    response = await client.get("/api/services", params={"init_data": make_init_data(CLIENT)})
    assert response.status == 401
    await client.close()


@pytest.mark.asyncio
async def test_booking_succeeds_even_if_notifications_fail(env, caplog):
    database, service_id, bot, app = env
    bot.send_message = AsyncMock(side_effect=Exception("telegram down"))
    client = await web_client(app)
    day, slot_time = first_slot(database, service_id)
    with caplog.at_level(logging.ERROR):
        response = await client.post("/api/booking", headers=client_headers(), json={
            "service_id": service_id, "quote": service_quote(database.get_service(service_id)), "date": day, "time": slot_time,
            "name": "Анна", "phone": "+79990000000",
        })
    assert response.status == 200
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
    assert any("подтверждение записи" in record.getMessage() for record in caplog.records)
    await client.close()


@pytest.mark.asyncio
async def test_api_busy_slot_keeps_existing_profile(env):
    database, service_id, bot, app = env
    client = await web_client(app)
    day, slot_time = first_slot(database, service_id)
    body = {"service_id": service_id, "quote": service_quote(database.get_service(service_id)), "date": day, "time": slot_time,
            "name": "Анна", "phone": "+79990000000"}
    response = await client.post("/api/booking", headers=client_headers(), json=body)
    assert response.status == 200
    response = await client.post("/api/booking", headers=client_headers(), json={
        **body, "name": "Ольга", "phone": "+79990000001",
    })
    assert response.status == 409
    profile = database.get_client_by_tg(CLIENT)
    assert profile["name"] == "Анна" and profile["phone"] == "+79990000000"
    assert database.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 1
    await client.close()


@pytest.mark.asyncio
async def test_api_block_overlapping_booking_rejected(env):
    database, service_id, bot, app = env
    day, slot_time = first_slot(database, service_id)
    slot = database.next_slots(service_id, limit=1)[0]
    client_id = database.create_client(None, "Анна", "+79990000000")
    database.create_booking(client_id, service_id, slot)
    client = await web_client(app)
    local = local_time(slot.isoformat())
    block_start = (local + timedelta(minutes=15)).strftime("%H:%M")
    block_end = (local + timedelta(minutes=45)).strftime("%H:%M")
    response = await client.post("/api/day/block", headers={
        "X-Telegram-Init-Data": make_init_data(MASTER),
    }, json={"date": day, "start": block_start, "end": block_end, "reason": "Обед"})
    assert response.status == 400
    assert "Анна" in (await response.json())["error"]
    await client.close()


# ------------------------------------------------------------- напоминания at-least-once

@pytest.mark.asyncio
async def test_reminder_resent_if_mark_failed_then_stops(db, monkeypatch):
    """Сбой между отправкой и отметкой: допустим редкий повтор (at-least-once),
    после успешной отметки повторной доставки нет."""
    database, service_id = db
    now = utc_now()
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = now + timedelta(hours=3)
    database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (1, ?, ?, ?, ?, 'active', 'link', ?, 'Маникюр', 2000, 60)",
        (client_id, service_id, db_time(start), db_time(start + timedelta(hours=1)), db_time(now - timedelta(hours=21))),
    )
    bot = FakeBot()
    original_mark = database.mark_reminder_sent
    calls = {"n": 0}

    def flaky_mark(booking_id, kind):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("база недоступна")
        return original_mark(booking_id, kind)

    monkeypatch.setattr(database, "mark_reminder_sent", flaky_mark)
    with pytest.raises(RuntimeError):
        await process_pending(bot, database, 1, now=now)
    await process_pending(bot, database, 1, now=now)
    reminder_sends = [
        call for call in bot.send_message.await_args_list
        if "Напоминаем" in call.args[1]
    ]
    assert len(reminder_sends) == 2, "после сбоя отметки допустима повторная доставка"
    await process_pending(bot, database, 1, now=now)
    reminder_sends = [
        call for call in bot.send_message.await_args_list
        if "Напоминаем" in call.args[1]
    ]
    assert len(reminder_sends) == 2, "после успешной отметки повторной доставки нет"


# --------------------------------------------- приёмка: UX конфликта расписания

def _two_bookings_same_weekday(database, service_id):
    slots = database.next_slots(service_id, limit=40)
    by_day = {}
    for slot in slots:
        by_day.setdefault(local_time(slot.isoformat()).date(), []).append(slot)
    for day_slots in by_day.values():
        if len(day_slots) >= 2 and day_slots[-1] - day_slots[0] >= timedelta(minutes=60):
            break
    else:
        raise AssertionError("не нашлось дня с двумя непересекающимися слотами")
    first, second = day_slots[0], next(
        s for s in day_slots[1:] if s - day_slots[0] >= timedelta(minutes=60)
    )
    id1 = database.create_client_with_booking(None, "Анна", "+79990000001", service_id, first)
    id2 = database.create_client_with_booking(None, "Борис", "+79990000002", service_id, second)
    return id1, id2, local_time(first.isoformat()).weekday()


@pytest.mark.asyncio
async def test_conflict_reschedule_then_retry_via_buttons(harness):
    database, service_id, bot, session, _, dp = harness
    start = database.next_slots(service_id, limit=1)[0]
    weekday = local_time(start.isoformat()).weekday()
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    await dp.feed_update(bot, click(f"sched_off:{weekday}"), db=database, master_id=1)
    assert "Нужно решить" in edited_texts(session)[-1]
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 1, "расписание с конфликтом не сохраняется"
    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    assert texts.CHOOSE_DATE in edited_texts(session)[-1]
    new_day = next(d for d in database.available_dates(service_id) if d.weekday() != weekday)
    await dp.feed_update(bot, click(f"admin_reschedule_date:{new_day.isoformat()}"), db=database, master_id=1)
    assert texts.CHOOSE_TIME in edited_texts(session)[-1]
    slot = database.available_slots(service_id, new_day)[0]
    await dp.feed_update(
        bot, click(f"admin_reschedule_time:{slot.isoformat()}"), db=database, master_id=1
    )
    assert edited_texts(session)[-1] == texts.SCHEDULE_CONFLICTS_RESOLVED, (
        "после переноса единственного конфликта — экран «Сохранить снова»"
    )
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 1, "расписание не сохраняется автоматически"
    await dp.feed_update(bot, click("sched_retry"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 0
    assert texts.WEEK_SCHEDULE_TITLE in edited_texts(session)[-1]


@pytest.mark.asyncio
async def test_conflict_cancel_then_retry_via_buttons(harness):
    database, service_id, bot, session, _, dp = harness
    start = database.next_slots(service_id, limit=1)[0]
    weekday = local_time(start.isoformat()).weekday()
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    await dp.feed_update(bot, click(f"sched_off:{weekday}"), db=database, master_id=1)
    assert "Нужно решить" in edited_texts(session)[-1]
    await dp.feed_update(bot, click(f"admin_cancel:{booking_id}"), db=database, master_id=1)
    assert "Анна" in edited_texts(session)[-1]
    await dp.feed_update(bot, click(f"admin_cancel_yes:{booking_id}"), db=database, master_id=1)
    assert database.get_booking(booking_id)["status"] == "cancelled"
    assert edited_texts(session)[-1] == texts.SCHEDULE_CONFLICTS_RESOLVED
    await dp.feed_update(bot, click("sched_retry"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 0


@pytest.mark.asyncio
async def test_multiple_conflicts_partial_resolution_keeps_screen(harness):
    database, service_id, bot, session, _, dp = harness
    id1, id2, weekday = _two_bookings_same_weekday(database, service_id)
    await dp.feed_update(bot, click(f"sched_off:{weekday}"), db=database, master_id=1)
    screen = edited_texts(session)[-1]
    assert "Нужно решить: 2 записи" in screen
    labels = _conflict_button_labels(session)
    assert any("Анна" in label for label in labels)
    assert any("Борис" in label for label in labels)
    await dp.feed_update(bot, click(f"admin_cancel:{id1}"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_cancel_yes:{id1}"), db=database, master_id=1)
    screen = edited_texts(session)[-1]
    assert "Нужно решить: 1 запись" in screen, (
        "остался один конфликт — экран конфликтов, а не «Сохранить снова»"
    )
    labels = _conflict_button_labels(session)
    assert any("Борис" in label for label in labels)
    assert not any("Анна" in label for label in labels)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 1
    await dp.feed_update(bot, click(f"admin_cancel:{id2}"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_cancel_yes:{id2}"), db=database, master_id=1)
    assert edited_texts(session)[-1] == texts.SCHEDULE_CONFLICTS_RESOLVED
    await dp.feed_update(bot, click("sched_retry"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 0


# ------------------------------------------------------- устаревшие состояния

@pytest.mark.asyncio
async def test_back_to_dates_empty_fsm_shows_stale_screen(harness):
    database, _, bot, session, _, dp = harness
    await dp.feed_update(bot, click("dates", user_id=2), db=database, master_id=1)
    answers = [c for c in session.calls if type(c).__name__ == "AnswerCallbackQuery"]
    assert any(a.text == texts.STALE_SCREEN for a in answers)
    assert any(texts.CHOOSE_SERVICE in t for t in sent_texts(session))


@pytest.mark.asyncio
async def test_admin_reschedule_time_with_missing_booking_shows_stale(harness):
    database, service_id, bot, session, _, dp = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    database.conn.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))
    slot = database.available_slots(service_id, database.available_dates(service_id)[0])[0]
    await dp.feed_update(
        bot, click(f"admin_reschedule_time:{slot.isoformat()}"), db=database, master_id=1
    )
    assert edited_texts(session)[-1] == texts.STALE_SCREEN


@pytest.mark.asyncio
async def test_admin_reschedule_time_with_cancelled_booking_shows_stale(harness):
    database, service_id, bot, session, _, dp = harness
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    database.cancel_booking(booking_id)
    slot = database.available_slots(service_id, database.available_dates(service_id)[0])[0]
    await dp.feed_update(
        bot, click(f"admin_reschedule_time:{slot.isoformat()}"), db=database, master_id=1
    )
    assert edited_texts(session)[-1] == texts.STALE_SCREEN


@pytest.mark.asyncio
async def test_conflict_card_two_step_flow_via_buttons(harness):
    """Конфликт → карточка записи → перенос/возврат → актуальный список → retry."""
    database, service_id, bot, session, _, dp = harness
    id1, id2, weekday = _two_bookings_same_weekday(database, service_id)
    await dp.feed_update(bot, click(f"sched_off:{weekday}"), db=database, master_id=1)
    assert "Нужно решить" in edited_texts(session)[-1]

    # Шаг 1: карточка конфликтной записи.
    await dp.feed_update(bot, click(f"conflict_card:{id1}:0"), db=database, master_id=1)
    assert "Анна" in edited_texts(session)[-1]

    # «Оставить запись» в сценарии конфликтов возвращает к списку, а не к дню.
    await dp.feed_update(bot, click(f"admin_cancel:{id1}"), db=database, master_id=1)
    day1 = local_time(database.get_booking(id1)["start_at"]).date().isoformat()
    await dp.feed_update(bot, click(f"admin_cancel_no:{day1}"), db=database, master_id=1)
    screen = edited_texts(session)[-1]
    assert "Нужно решить" in screen, "возврат из подтверждения — к конфликтам"
    labels = _conflict_button_labels(session)
    assert any("Анна" in label for label in labels)
    assert any("Борис" in label for label in labels)

    # Кнопка «К конфликтам» из карточки.
    await dp.feed_update(bot, click(f"conflict_card:{id2}:0"), db=database, master_id=1)
    await dp.feed_update(bot, click("sched_conflicts:0"), db=database, master_id=1)
    assert "Нужно решить" in edited_texts(session)[-1]

    # Перенос из карточки → актуальный список конфликтов с оставшейся записью.
    await dp.feed_update(bot, click(f"conflict_card:{id1}:0"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_reschedule:{id1}"), db=database, master_id=1)
    new_day = next(d for d in database.available_dates(service_id) if d.weekday() != weekday)
    await dp.feed_update(
        bot, click(f"admin_reschedule_date:{new_day.isoformat()}"), db=database, master_id=1
    )
    slot = database.available_slots(service_id, new_day)[0]
    await dp.feed_update(
        bot, click(f"admin_reschedule_time:{slot.isoformat()}"), db=database, master_id=1
    )
    screen = edited_texts(session)[-1]
    assert "Нужно решить: 1 запись" in screen
    labels = _conflict_button_labels(session)
    assert any("Борис" in label for label in labels)
    assert not any("Анна" in label for label in labels)

    # Отмена последнего конфликта → «Сохранить снова» → расписание сохранено.
    await dp.feed_update(bot, click(f"admin_cancel:{id2}"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_cancel_yes:{id2}"), db=database, master_id=1)
    assert edited_texts(session)[-1] == texts.SCHEDULE_CONFLICTS_RESOLVED
    await dp.feed_update(bot, click("sched_retry"), db=database, master_id=1)
    row = next(r for r in database.get_schedules() if r["weekday"] == weekday)
    assert row["is_working"] == 0


@pytest.mark.asyncio
async def test_conflicts_pagination_via_buttons(harness):
    """40 конфликтов: страницы по кнопкам, caption в лимите, записи не дублируются."""
    database, service_id, bot, session, _, dp = harness
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    booked, week = 0, 0
    while booked < 40:
        base = day + timedelta(weeks=week)
        for hour in range(10, 19):
            if booked >= 40:
                break
            start = datetime.combine(base, time(hour), tzinfo=LOCAL_TZ)
            database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
            booked += 1
        week += 1
    await dp.feed_update(bot, click(f"sched_off:{day.weekday()}"), db=database, master_id=1)
    first = edited_texts(session)[-1]
    assert "Нужно решить: 40 записей" in first and len(first) <= 1024

    def screen_ids():
        edits = [
            call for call in session.calls
            if isinstance(call, (EditMessageText, EditMessageCaption))
        ]
        markup = edits[-1].reply_markup
        return [
            int(b.callback_data.split(":")[1])
            for row in markup.inline_keyboard for b in row
            if b.callback_data and b.callback_data.startswith("conflict_card:")
        ]

    page0_ids = screen_ids()
    await dp.feed_update(bot, click("sched_conflicts:1"), db=database, master_id=1)
    second = edited_texts(session)[-1]
    assert "Страница 2 из" in second and len(second) <= 1024
    page1_ids = screen_ids()
    assert page0_ids and page1_ids and not set(page0_ids) & set(page1_ids)
    # Карточка со второй страницы ведёт обратно на неё же.
    await dp.feed_update(
        bot, click(f"conflict_card:{page1_ids[0]}:1"), db=database, master_id=1
    )
    edits = [
        call for call in session.calls
        if isinstance(call, (EditMessageText, EditMessageCaption))
    ]
    backs = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row]
    assert "sched_conflicts:1" in backs


@pytest.mark.asyncio
async def test_conflict_screens_without_pending_are_stale(harness):
    """sched_conflicts и conflict_card без pending_schedule → STALE_SCREEN."""
    database, service_id, bot, session, _, dp = harness
    await dp.feed_update(bot, click("sched_conflicts:0"), db=database, master_id=1)
    assert edited_texts(session)[-1] == texts.STALE_SCREEN
    # Несуществующая запись и нет pending_schedule — тоже stale.
    await dp.feed_update(bot, click("conflict_card:99999:0"), db=database, master_id=1)
    assert edited_texts(session)[-1] == texts.STALE_SCREEN
