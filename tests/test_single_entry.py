from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import config
import texts
import widget
from client import BookingStates, client_start, show_services, start_booking, start_booking_message, start_reinvite
from database import SalonDB, db_time, utc_now

WEBAPP_URL = "https://salon.example"


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


@pytest.fixture
def webapp(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", WEBAPP_URL)


def message(text="/start", user_id=100):
    return SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id),
        answer=AsyncMock(),
        edit_text=AsyncMock(),
    )


def callback(data, user_id=100):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock()),
        answer=AsyncMock(),
    )


def fsm(user_id=100):
    return FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def answered_markups(msg):
    return [call.kwargs.get("reply_markup") for call in msg.answer.await_args_list]


def webapp_buttons(markup):
    if markup is None or not hasattr(markup, "inline_keyboard"):
        return []
    return [button for row in markup.inline_keyboard for button in row if button.web_app]


def last_call(mock_message):
    """Последний ответ бота независимо от того, ушёл он через answer или edit_text."""
    if mock_message.edit_text.await_count:
        return mock_message.edit_text.await_args
    return mock_message.answer.await_args


def completed_visit(database, service_id, tg_id=100):
    client_id = database.upsert_client(tg_id, "Анна", "+79990000000")
    now = utc_now()
    cursor = database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (1, ?, ?, ?, ?, 'done', 'link', ?, 'Маникюр', 2000, 60)",
        (client_id, service_id, db_time(now - timedelta(days=22)), db_time(now - timedelta(days=21)), db_time(now)),
    )
    return cursor.lastrowid


@pytest.mark.asyncio
async def test_start_in_webapp_mode_offers_single_mini_app_entry(db, webapp):
    database, _ = db
    msg = message()
    state = fsm()
    await client_start(msg, state, database, 1)
    buttons = [b for markup in answered_markups(msg) for b in webapp_buttons(markup)]
    assert len(buttons) == 1
    assert buttons[0].web_app.url == f"{WEBAPP_URL}/app"
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_new_client_never_sees_reinvite_headline(db, webapp):
    database, _ = db
    msg = message()
    await client_start(msg, fsm(), database, 1)
    all_text = " ".join(call.args[0] for call in msg.answer.await_args_list)
    assert texts.WIDGET_HEADLINE not in all_text
    assert texts.WELCOME in all_text


@pytest.mark.asyncio
async def test_start_fallback_without_webapp_shows_reply_menu_only(db):
    database, _ = db
    assert not config.WEBAPP_PUBLIC_URL
    msg = message()
    await client_start(msg, fsm(), database, 1)
    assert msg.answer.await_count == 1
    markup = msg.answer.await_args.kwargs["reply_markup"]
    assert [[button.text for button in row] for row in markup.keyboard] == [
        [texts.CLIENT_BOOK, texts.CLIENT_BOOKINGS]
    ]
    assert not webapp_buttons(markup)


@pytest.mark.asyncio
async def test_book_reply_button_routes_to_mini_app(db, webapp):
    database, _ = db
    msg = message(texts.CLIENT_BOOK)
    state = fsm()
    await start_booking_message(msg, state, database)
    buttons = webapp_buttons(last_call(msg).kwargs["reply_markup"])
    assert len(buttons) == 1
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_book_reply_button_fallback_starts_chat_dialog(db):
    database, service_id = db
    msg = message(texts.CLIENT_BOOK)
    state = fsm()
    await start_booking_message(msg, state, database)
    assert await state.get_state() == BookingStates.service
    markup = msg.answer.await_args.kwargs["reply_markup"]
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert callbacks == [f"service:{service_id}"]


@pytest.mark.asyncio
async def test_book_inline_callback_routes_to_mini_app(db, webapp):
    database, _ = db
    query = callback("book")
    state = fsm()
    await start_booking(query, state, database)
    markup = query.message.edit_text.await_args.kwargs["reply_markup"]
    buttons = webapp_buttons(markup)
    assert len(buttons) == 1
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_book_inline_callback_fallback_shows_services(db):
    database, service_id = db
    query = callback("book")
    state = fsm()
    await start_booking(query, state, database)
    assert await state.get_state() == BookingStates.service
    assert query.message.edit_text.await_args.args[0] == texts.CHOOSE_SERVICE


@pytest.mark.asyncio
async def test_reinvite_caption_mentions_disabled_service_without_promising_it(db, webapp):
    database, service_id = db
    database.add_service("Педикюр", 2500, 90)
    old_id = completed_visit(database, service_id)
    database.set_service_active(service_id, False)
    bot = SimpleNamespace(send_message=AsyncMock(), __call__=AsyncMock())
    booking = database.get_booking(old_id)
    assert await widget.send_reinvite_message(bot, database, booking)
    caption = bot.send_message.await_args.args[1]
    assert booking["service_name"] in caption
    assert "больше нет в прайсе" in caption
    assert f"{texts.money(booking['price'])} — выберите" not in caption
    buttons = webapp_buttons(bot.send_message.await_args.kwargs["reply_markup"])
    assert buttons and buttons[0].web_app.url.endswith(f"/app?invite={old_id}")


@pytest.mark.asyncio
async def test_reinvite_not_sent_when_no_active_services(db):
    database, service_id = db
    old_id = completed_visit(database, service_id)
    database.set_service_active(service_id, False)
    bot = SimpleNamespace(send_message=AsyncMock(), __call__=AsyncMock())
    assert not await widget.send_reinvite_message(bot, database, database.get_booking(old_id))
    bot.send_message.assert_not_awaited()
    assert database.get_booking(old_id)["reinvite_sent"] == 0


@pytest.mark.asyncio
async def test_show_services_without_active_services_explains_and_clears_state(db):
    database, service_id = db
    database.set_service_active(service_id, False)
    msg = message(texts.CLIENT_BOOK)
    state = fsm()
    await show_services(msg, state, database)
    assert last_call(msg).args[0] == texts.NO_SERVICES
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_fallback_reinvite_with_disabled_service_offers_actual_services(db):
    database, service_id = db
    other_id = database.add_service("Педикюр", 2500, 90)
    old_id = completed_visit(database, service_id)
    database.set_service_active(service_id, False)
    query = callback(f"reinvite:{old_id}")
    state = fsm()
    await start_reinvite(query, state, database)
    markup = last_call(query.message).kwargs["reply_markup"]
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert callbacks == [f"service:{other_id}"]
    assert await state.get_state() == BookingStates.service


@pytest.mark.asyncio
async def test_fallback_reinvite_without_any_services_does_not_dead_end(db):
    database, service_id = db
    old_id = completed_visit(database, service_id)
    database.set_service_active(service_id, False)
    query = callback(f"reinvite:{old_id}")
    state = fsm()
    await start_reinvite(query, state, database)
    text = last_call(query.message).args[0]
    assert text == texts.NO_SERVICES
    assert await state.get_state() is None
