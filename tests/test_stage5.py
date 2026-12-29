"""Stage 5: клиентский Telegram-интерфейс — список записей, карточка,
перенос/отмена, редактирование контактов на подтверждении (SB-12)."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import SendMessage
from aiogram.types import Chat, Contact, Message, ReplyKeyboardMarkup, Update, User

import client as client_module
import config
import texts
from client import (
    BookingStates,
    cancel_no,
    cancel_request,
    cancel_yes,
    choose_time,
    confirm_booking,
    confirm_back,
    confirm_reschedule,
    edit_name,
    edit_phone,
    my_bookings,
    open_booking,
    open_client_booking,
    reschedule,
    save_name,
    save_phone,
    show_confirmation,
)
from database import SalonDB, local_time, service_quote
from keyboards import phone_keyboard
from test_stage4 import DummySession, FakeBot, click, incoming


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
    client_module.router._parent_router = None
    dp.include_router(client_module.router)
    yield database, service_id, bot, session, storage, dp
    client_module.router._parent_router = None
    database.close()


def fsm(user_id=100):
    from aiogram.fsm.context import FSMContext
    return FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=user_id, user_id=user_id))


def callback(data, user_id=100):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id, full_name="Анна"),
        message=SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock(), delete=AsyncMock()),
        answer=AsyncMock(),
    )


def message(text=None, user_id=100, contact=None):
    return SimpleNamespace(
        text=text,
        contact=contact,
        from_user=SimpleNamespace(id=user_id),
        answer=AsyncMock(),
        edit_text=AsyncMock(),
    )


def active_booking(database, service_id, tg_id=100, name="Анна", slot=None):
    slot = slot or database.next_slots(service_id, limit=1)[0]
    client_id = database.upsert_client(tg_id, name, "+79990000000")
    return database.create_booking(client_id, service_id, slot)


def confirm_state(database, service_id, **extra):
    state = fsm()
    data = {
        "service_id": service_id, "quote": service_quote(database.get_service(service_id)),
        "start_at": database.next_slots(service_id, limit=1)[0].isoformat(),
        "name": "Анна",
        "phone": "+79990000000",
        "source": "link",
        "reinvited_from_id": None,
        "client_id": 7,
    }
    data.update(extra)
    return state, data


async def fill_confirm_state(state, data):
    await state.set_data(data)
    await state.set_state(BookingStates.confirm)


def last_edit_text(query):
    return query.message.edit_text.await_args.args[0]


def last_markup(query):
    return query.message.edit_text.await_args.kwargs["reply_markup"]


# ------------------------------------------------------------- fallback / Mini App

@pytest.mark.asyncio
async def test_open_booking_fallback_without_url(db, monkeypatch):
    database, service_id = db
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    query = callback("book")
    state = fsm()
    await open_booking(query.message, state, database, edit=True)
    text = last_edit_text(query)
    assert text == texts.CHOOSE_SERVICE
    labels = [b.text for row in last_markup(query).inline_keyboard for b in row]
    assert any("Маникюр" in label for label in labels)
    assert all(not getattr(b, "web_app", None) for row in last_markup(query).inline_keyboard for b in row)


@pytest.mark.asyncio
async def test_open_booking_webapp_when_url_set(db, monkeypatch):
    database, _ = db
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    query = callback("book")
    state = fsm()
    await open_booking(query.message, state, database, edit=True)
    assert last_edit_text(query) == texts.BOOK_VIA_WEBAPP
    buttons = [b for row in last_markup(query).inline_keyboard for b in row]
    assert buttons[0].web_app.url == "https://salon.example/app"


@pytest.mark.asyncio
async def test_runtime_webapp_toggle_switches_entry(db, monkeypatch):
    """SB-04: значение читается динамически — после сброса URL новые экраны = fallback."""
    database, _ = db
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    query = callback("book")
    await open_booking(query.message, fsm(), database, edit=True)
    assert last_edit_text(query) == texts.BOOK_VIA_WEBAPP
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    query2 = callback("book")
    await open_booking(query2.message, fsm(), database, edit=True)
    assert last_edit_text(query2) == texts.CHOOSE_SERVICE


@pytest.mark.asyncio
async def test_full_fallback_flow_via_dispatcher(harness, monkeypatch):
    """услуга → дата → время → имя → телефон → подтверждение → запись создана."""
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database, service_id, bot, session, storage, dp = harness
    uid = 100
    await dp.feed_update(bot, incoming(texts.CLIENT_BOOK, user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click(f"service:{service_id}", user_id=uid), db=database, master_id=1)
    start = database.next_slots(service_id, limit=1)[0]
    day = local_time(start.isoformat()).date()
    await dp.feed_update(bot, click(f"date:{day.isoformat()}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click(f"time:{start.isoformat()}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, incoming("Анна", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, incoming("+79990000000", user_id=uid), db=database, master_id=1)
    key = StorageKey(bot_id=1, chat_id=uid, user_id=uid)
    assert await storage.get_state(key) == BookingStates.confirm.state
    await dp.feed_update(bot, click("confirm", user_id=uid), db=database, master_id=1)
    booking = database.get_booking(1)
    assert booking["client_name"] == "Анна"
    assert booking["status"] == "active"
    assert any(isinstance(c, SendMessage) and c.chat_id == 1 for c in session.calls), (
        "мастер уведомлён о новой записи"
    )


# ------------------------------------------------------------- Мои записи

@pytest.mark.asyncio
async def test_my_bookings_empty_state(db):
    database, _ = db
    msg = message(texts.CLIENT_BOOKINGS)
    await my_bookings(msg, database)
    assert msg.answer.await_args.args[0] == texts.CLIENT_NO_BOOKINGS
    callbacks = [b.callback_data for row in msg.answer.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    assert callbacks == ["book"]


@pytest.mark.asyncio
async def test_my_bookings_sorted_by_nearest(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    later, sooner = slots[-1], slots[0]
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    database.create_booking(client_id, service_id, later)
    database.create_booking(client_id, service_id, sooner)
    msg = message(texts.CLIENT_BOOKINGS)
    await my_bookings(msg, database)
    assert "2 записи" in msg.answer.await_args.args[0]
    markup = msg.answer.await_args.kwargs["reply_markup"]
    labels = [b.text for row in markup.inline_keyboard for b in row]
    first_time = local_time(sooner.isoformat()).strftime("%H:%M")
    assert labels[0].startswith(""), labels[0]
    assert first_time in labels[0], "ближайшая запись первая"
    assert labels[-1] == texts.CLIENT_BOOK


@pytest.mark.asyncio
async def test_open_client_booking_shows_card(db):
    database, service_id = db
    booking_id = active_booking(database, service_id)
    query = callback(f"cbooking:{booking_id}")
    await open_client_booking(query, database)
    card = last_edit_text(query)
    assert "Маникюр" in card and "2 000 ₽" in card
    callbacks = [b.callback_data for row in last_markup(query).inline_keyboard for b in row]
    assert callbacks == [f"reschedule:{booking_id}", f"cancel:{booking_id}", "client_bookings"]


@pytest.mark.asyncio
async def test_foreign_booking_callbacks_rejected(db):
    database, service_id = db
    booking_id = active_booking(database, service_id, tg_id=100)
    for handler, data in (
        (open_client_booking, f"cbooking:{booking_id}"),
        (reschedule, f"reschedule:{booking_id}"),
        (cancel_request, f"cancel:{booking_id}"),
        (cancel_no, f"cancel_no:{booking_id}"),
    ):
        query = callback(data, user_id=999)
        if handler is reschedule:
            await handler(query, fsm(user_id=999), database)
        else:
            await handler(query, database)
        query.answer.assert_awaited_with(texts.BOOKING_NOT_FOUND, show_alert=True)
        query.message.edit_text.assert_not_called()
    query = callback(f"cancel_yes:{booking_id}", user_id=999)
    await cancel_yes(query, database, FakeBot(), 1)
    query.answer.assert_awaited_with(texts.BOOKING_NOT_FOUND, show_alert=True)
    assert database.get_booking(booking_id)["status"] == "active"


@pytest.mark.asyncio
async def test_stale_cancel_yes_after_cancel(db):
    database, service_id = db
    booking_id = active_booking(database, service_id)
    database.cancel_booking(booking_id)
    query = callback(f"cancel_yes:{booking_id}")
    await cancel_yes(query, database, FakeBot(), 1)
    query.answer.assert_awaited_with(texts.BOOKING_NOT_FOUND, show_alert=True)


# ------------------------------------------------------------- перенос и отмена

@pytest.mark.asyncio
async def test_reschedule_success_shows_updated_card(db):
    """SB-01: выбор времени показывает подтверждение, перенос — после «Подтвердить»."""
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state = fsm()
    await reschedule(callback(f"reschedule:{booking_id}"), state, database)
    data = await state.get_data()
    assert data["reschedule_id"] == booking_id
    assert data["name"] == "Анна" and data["phone"] == "+79990000000"
    query = callback(f"time:{slots[3].isoformat()}")
    await choose_time(query, state, database, FakeBot(), 1)
    # Запись ещё не изменилась: экран подтверждения со старым и новым временем.
    assert database.get_booking(booking_id)["start_at"] == slots[0].isoformat()
    assert await state.get_state() == BookingStates.reschedule_confirm.state
    text = last_edit_text(query)
    old_time = local_time(slots[0].isoformat()).strftime("%H:%M")
    new_time = local_time(slots[3].isoformat()).strftime("%H:%M")
    assert "перенос" in text.lower() and old_time in text and new_time in text
    # Подтверждение выполняет перенос и показывает обновлённую карточку.
    confirm_query = callback("reschedule_confirm")
    await confirm_reschedule(confirm_query, state, database, FakeBot(), 1)
    text = last_edit_text(confirm_query)
    assert "перенесена" in text and new_time in text
    callbacks = [b.callback_data for row in last_markup(confirm_query).inline_keyboard for b in row]
    assert f"reschedule:{booking_id + 1}" in callbacks or "client_bookings" in callbacks
    assert (await state.get_data()) == {}


@pytest.mark.asyncio
async def test_reschedule_slot_taken_keeps_booking(db):
    """SB-01: слот заняли между выбором времени и подтверждением переноса."""
    database, service_id = db
    slots = database.next_slots(service_id, limit=3)
    booking_id = active_booking(database, service_id, slot=slots[0])
    active_booking(database, service_id, tg_id=200, slot=slots[2])
    state = fsm()
    await reschedule(callback(f"reschedule:{booking_id}"), state, database)
    query = callback(f"time:{slots[2].isoformat()}")
    await choose_time(query, state, database, FakeBot(), 1)
    # На выборе времени записи ещё не трогаем: ошибка всплывёт на подтверждении.
    assert database.get_booking(booking_id)["start_at"] == slots[0].isoformat()
    confirm_query = callback("reschedule_confirm")
    await confirm_reschedule(confirm_query, state, database, FakeBot(), 1)
    confirm_query.answer.assert_awaited_with(texts.SLOT_TAKEN, show_alert=True)
    booking = database.get_booking(booking_id)
    assert booking["status"] == "active"
    assert booking["start_at"] == slots[0].isoformat()


@pytest.mark.asyncio
async def test_cancel_two_step_and_back(db):
    database, service_id = db
    booking_id = active_booking(database, service_id)
    query = callback(f"cancel:{booking_id}")
    await cancel_request(query, database)
    assert texts.CANCEL_QUESTION in last_edit_text(query)
    buttons = [b.text for row in last_markup(query).inline_keyboard for b in row]
    assert buttons == ["Да, отменить", texts.CANCEL_NO]
    back = callback(f"cancel_no:{booking_id}")
    await cancel_no(back, database)
    assert database.get_booking(booking_id)["status"] == "active", "возврат без отмены"
    assert "Маникюр" in last_edit_text(back)
    yes = callback(f"cancel_yes:{booking_id}")
    await cancel_yes(yes, database, FakeBot(), 1)
    assert database.get_booking(booking_id)["status"] == "cancelled"
    assert "отменена" in last_edit_text(yes)


# ------------------------------------------------------------- подтверждение и SB-12

@pytest.mark.asyncio
async def test_confirmation_shows_all_details_and_edit_buttons(db):
    database, service_id = db
    state, data = await _prepared(database, service_id)
    query = callback("time:x")
    await show_confirmation(query.message, state, database)
    text = last_edit_text(query)
    for fragment in ("Маникюр", "2 000 ₽", "Анна", "+79990000000"):
        assert fragment in text
    callbacks = [b.callback_data for row in last_markup(query).inline_keyboard for b in row]
    assert callbacks == ["confirm", "edit_name", "edit_phone"]


async def _prepared(database, service_id, **extra):
    state, data = confirm_state(database, service_id, **extra)
    await fill_confirm_state(state, data)
    return state, data


@pytest.mark.asyncio
async def test_double_confirm_creates_single_booking(db):
    database, service_id = db
    state, _ = await _prepared(database, service_id)
    first = callback("confirm")
    await confirm_booking(first, state, database, FakeBot(), 1)
    second = callback("confirm")
    await confirm_booking(second, state, database, FakeBot(), 1)
    rows = database.conn.execute("SELECT id FROM bookings").fetchall()
    assert len(rows) == 1, "повторное подтверждение не создаёт дубликат"
    second.answer.assert_awaited_with(texts.STALE_SCREEN)


@pytest.mark.asyncio
async def test_edit_name_and_confirm_preserves_reinvite_data(db):
    database, service_id = db
    old_id = active_booking(
        database, service_id, slot=database.next_slots(service_id, limit=3)[2],
    )
    database.conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (old_id,))
    state, data = await _prepared(
        database, service_id, source="reinvite", reinvited_from_id=old_id,
    )
    query = callback("edit_name")
    await edit_name(query, state)
    assert await state.get_state() == BookingStates.name.state
    assert (await state.get_data())["editing"] == "name"
    await save_name(message("Ольга"), state, database)
    data = await state.get_data()
    assert data["name"] == "Ольга"
    assert data["service_id"] == service_id
    assert data["source"] == "reinvite"
    assert data["reinvited_from_id"] == old_id
    assert data["client_id"] == 7
    assert data.get("start_at")
    assert data["phone"] == "+79990000000", "второе поле не потеряно"
    assert await state.get_state() == BookingStates.confirm.state
    done = callback("confirm")
    await confirm_booking(done, state, database, FakeBot(), 1)
    new_id = database.conn.execute(
        "SELECT id FROM bookings WHERE status = 'active'"
    ).fetchone()[0]
    booking = database.get_booking(new_id)
    assert booking["client_name"] == "Ольга"
    assert booking["source"] == "reinvite"
    assert booking["reinvited_from_id"] == old_id


@pytest.mark.asyncio
async def test_edit_phone_via_contact(db):
    database, service_id = db
    state, _ = await _prepared(database, service_id)
    query = callback("edit_phone")
    await edit_phone(query, state)
    assert await state.get_state() == BookingStates.phone.state
    contact = SimpleNamespace(phone_number="+7 999 111-22-33")
    await save_phone(message(contact=contact), state, database)
    data = await state.get_data()
    assert data["phone"] == "+7 999 111-22-33"
    assert data["name"] == "Анна"
    assert await state.get_state() == BookingStates.confirm.state


@pytest.mark.asyncio
async def test_edit_invalid_input_and_back_without_changes(db):
    database, service_id = db
    state, _ = await _prepared(database, service_id)
    await edit_name(callback("edit_name"), state)
    msg = message("123 !!!")
    await save_name(msg, state, database)
    assert msg.answer.await_args.args[0] == texts.INVALID_NAME
    assert (await state.get_data())["name"] == "Анна", "некорректный ввод не меняет данные"
    assert await state.get_state() == BookingStates.name.state
    back = callback("confirm_back")
    await confirm_back(back, state, database)
    assert await state.get_state() == BookingStates.confirm.state
    data = await state.get_data()
    assert data["name"] == "Анна" and data.get("editing") is None
    text = last_edit_text(back)
    assert "Анна" in text and "+79990000000" in text


@pytest.mark.asyncio
async def test_edit_phone_invalid_keeps_value(db):
    database, service_id = db
    state, _ = await _prepared(database, service_id)
    await edit_phone(callback("edit_phone"), state)
    msg = message("abc")
    await save_phone(msg, state, database)
    assert msg.answer.await_args.args[0] == texts.INVALID_PHONE
    assert (await state.get_data())["phone"] == "+79990000000"


# ------------------------------------------------------------- экранирование и граничные случаи

def test_confirm_card_escapes_html(db):
    database, _ = db
    service_id = database.add_service('Тэг <b>x</b> & "кавычки"', 1500, 60)
    service = database.get_service(service_id)
    data = {
        "start_at": database.next_slots(service_id, limit=1)[0].isoformat(),
        "name": "Анна <i>&amp;</i>",
        "phone": "+79990000000",
    }
    card = texts.confirm_card(data, service)
    assert "<b>x</b>" not in card
    assert "&lt;b&gt;x&lt;/b&gt;" in card
    assert "&amp;" in card
    assert "Анна &lt;i&gt;&amp;amp;&lt;/i&gt;" in card


def test_client_card_escapes_and_truncates_long_values(db):
    database, _ = db
    service_id = database.add_service("<" + "Д" * 98, 3200, 60)
    booking_id = active_booking(database, service_id)
    card = texts.client_card(database.get_booking(booking_id))
    assert "<" not in card.replace("<b>", "").replace("</b>", "")
    assert "…" in card


@pytest.mark.asyncio
async def test_choose_date_without_free_times_alerts(db):
    database, service_id = db
    day = local_time(database.next_slots(service_id, limit=1)[0].isoformat()).date()
    database.add_block(day, "10:00", "19:00", "Весь день")
    state = fsm()
    await state.set_data({"service_id": service_id})
    from client import choose_date
    query = callback(f"date:{day.isoformat()}")
    await choose_date(query, state, database)
    query.answer.assert_awaited_with(texts.NO_TIMES, show_alert=True)


# ------------------------------------------------------------- UI edit_phone (dispatcher)

async def reach_confirmation(harness, database, service_id, bot, dp, uid=100):
    """Полный fallback: услуга → дата → время → имя → телефон → подтверждение."""
    await dp.feed_update(bot, incoming(texts.CLIENT_BOOK, user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click(f"service:{service_id}", user_id=uid), db=database, master_id=1)
    start = database.next_slots(service_id, limit=1)[0]
    day = local_time(start.isoformat()).date()
    await dp.feed_update(bot, click(f"date:{day.isoformat()}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, click(f"time:{start.isoformat()}", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, incoming("Анна", user_id=uid), db=database, master_id=1)
    await dp.feed_update(bot, incoming("+79990000000", user_id=uid), db=database, master_id=1)
    return start


def contact_update(uid, phone):
    return Update(
        update_id=42,
        message=Message(
            message_id=42, date=datetime.now(),
            chat=Chat(id=uid, type="private"),
            from_user=User(id=uid, is_bot=False, first_name="Анна"),
            contact=Contact(phone_number=phone, first_name="Анна"),
        ),
    )


def new_send_messages(session, marker):
    return [c for c in session.calls[marker:] if isinstance(c, SendMessage)]


def contact_keyboard(call):
    markup = call.reply_markup
    if not isinstance(markup, ReplyKeyboardMarkup):
        return None
    for row in markup.keyboard:
        for button in row:
            if button.request_contact:
                return button
    return None


def is_client_reply_menu(call):
    markup = call.reply_markup
    if not isinstance(markup, ReplyKeyboardMarkup):
        return False
    labels = [b.text for row in markup.keyboard for b in row]
    return labels == [texts.CLIENT_BOOK, texts.CLIENT_BOOKINGS]


@pytest.mark.asyncio
async def test_edit_phone_sends_contact_keyboard_and_restores_menu(harness, monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database, service_id, bot, session, storage, dp = harness
    uid = 100
    await reach_confirmation(harness, database, service_id, bot, dp)
    key = StorageKey(bot_id=1, chat_id=uid, user_id=uid)
    assert await storage.get_state(key) == BookingStates.confirm.state

    marker = len(session.calls)
    await dp.feed_update(bot, click("edit_phone", user_id=uid), db=database, master_id=1)
    sent = new_send_messages(session, marker)
    assert any(contact_keyboard(c) for c in sent), (
        "пользователь реально получает кнопку «Поделиться контактом»"
    )
    assert await storage.get_state(key) == BookingStates.phone.state

    marker = len(session.calls)
    await dp.feed_update(bot, incoming("+7 999 111-22-33", user_id=uid), db=database, master_id=1)
    sent = new_send_messages(session, marker)
    assert any(is_client_reply_menu(c) for c in sent), (
        "после ручного ввода восстанавливается обычное меню клиента"
    )
    assert all(not contact_keyboard(c) for c in sent if is_client_reply_menu(c))
    assert await storage.get_state(key) == BookingStates.confirm.state

    await dp.feed_update(bot, click("confirm", user_id=uid), db=database, master_id=1)
    booking = database.get_booking(1)
    assert booking["phone"] == "+7 999 111-22-33"
    assert booking["client_name"] == "Анна"
    assert database.conn.execute("SELECT COUNT(*) c FROM bookings").fetchone()["c"] == 1


@pytest.mark.asyncio
async def test_edit_phone_via_contact_restores_menu(harness, monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database, service_id, bot, session, storage, dp = harness
    uid = 100
    await reach_confirmation(harness, database, service_id, bot, dp)
    await dp.feed_update(bot, click("edit_phone", user_id=uid), db=database, master_id=1)
    marker = len(session.calls)
    await dp.feed_update(bot, contact_update(uid, "+79991112233"), db=database, master_id=1)
    sent = new_send_messages(session, marker)
    assert any(is_client_reply_menu(c) for c in sent), (
        "после отправки контакта восстанавливается обычное меню клиента"
    )
    key = StorageKey(bot_id=1, chat_id=uid, user_id=uid)
    assert (await storage.get_data(key))["phone"] == "+79991112233"
    await dp.feed_update(bot, click("confirm", user_id=uid), db=database, master_id=1)
    assert database.get_booking(1)["phone"] == "+79991112233"


@pytest.mark.asyncio
async def test_confirm_back_restores_menu_and_preserves_data(harness, monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database, service_id, bot, session, storage, dp = harness
    uid = 100
    start = await reach_confirmation(harness, database, service_id, bot, dp)
    await dp.feed_update(bot, click("edit_phone", user_id=uid), db=database, master_id=1)
    marker = len(session.calls)
    await dp.feed_update(bot, click("confirm_back", user_id=uid), db=database, master_id=1)
    sent = new_send_messages(session, marker)
    assert any(is_client_reply_menu(c) for c in sent), (
        "при возврате «Назад» reply-клавиатура контакта убирается"
    )
    key = StorageKey(bot_id=1, chat_id=uid, user_id=uid)
    data = await storage.get_data(key)
    assert data["name"] == "Анна"
    assert data["phone"] == "+79990000000"
    assert data["service_id"] == service_id
    assert data["start_at"] == start.isoformat()
    assert data.get("editing") is None
    assert await storage.get_state(key) == BookingStates.confirm.state
