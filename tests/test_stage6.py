"""Stage 6 (SB-01): перенос записи клиентом только после подтверждения."""

from datetime import timedelta

import pytest

import texts
from client import (
    BookingStates,
    choose_date,
    choose_time,
    confirm_reschedule,
    reschedule,
    reschedule_back,
    reschedule_confirm_stale,
)
from database import local_time
from test_stage4 import FakeBot
from test_stage5 import active_booking, callback, db, fsm, last_edit_text, last_markup


async def goto_confirm(database, service_id, booking_id, slot):
    """Перенос → дата → время: доезжаем до экрана подтверждения."""
    state = fsm()
    await reschedule(callback(f"reschedule:{booking_id}"), state, database)
    day = local_time(slot.isoformat()).date()
    await choose_date(callback(f"date:{day.isoformat()}"), state, database)
    query = callback(f"time:{slot.isoformat()}")
    await choose_time(query, state, database, FakeBot(), 1)
    return state, query


@pytest.mark.asyncio
async def test_choose_time_does_not_reschedule_immediately(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, query = await goto_confirm(database, service_id, booking_id, slots[3])
    # Запись не изменилась до подтверждения.
    booking = database.get_booking(booking_id)
    assert booking["status"] == "active"
    assert booking["start_at"] == slots[0].isoformat()
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1
    # Экран содержит услугу, старое и новое время.
    text = last_edit_text(query)
    assert texts.RESCHEDULE_CONFIRM in text
    assert "Маникюр" in text
    assert local_time(slots[0].isoformat()).strftime("%H:%M") in text
    assert local_time(slots[3].isoformat()).strftime("%H:%M") in text
    callbacks = [b.callback_data for row in last_markup(query).inline_keyboard for b in row]
    assert callbacks == ["reschedule_confirm", "reschedule_back"]
    labels = [b.text for row in last_markup(query).inline_keyboard for b in row]
    assert labels == [texts.RESCHEDULE_CONFIRM_BUTTON, texts.BACK]


@pytest.mark.asyncio
async def test_reschedule_preserves_fsm_data(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    data = await state.get_data()
    assert data["reschedule_id"] == booking_id
    assert data["service_id"] == service_id
    assert data["client_id"] is not None
    assert data["name"] == "Анна" and data["phone"] == "+79990000000"
    assert data["source"] == "link"
    assert data["start_at"] == slots[3].isoformat()
    assert data["day"], "выбранная дата сохранена для возврата"
    assert await state.get_state() == BookingStates.reschedule_confirm.state


@pytest.mark.asyncio
async def test_reschedule_back_returns_to_time_selection(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    back = callback("reschedule_back")
    await reschedule_back(back, state, database)
    assert database.get_booking(booking_id)["start_at"] == slots[0].isoformat()
    assert await state.get_state() == BookingStates.time.state
    assert texts.CHOOSE_TIME in last_edit_text(back)
    labels = [b.text for row in last_markup(back).inline_keyboard for b in row]
    assert any(":" in label for label in labels), "есть кнопки времени"
    # Данные сценария не потеряны: можно снова выбрать время.
    data = await state.get_data()
    assert data["reschedule_id"] == booking_id


@pytest.mark.asyncio
async def test_confirm_reschedule_success(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    bot = FakeBot()
    confirm = callback("reschedule_confirm")
    await confirm_reschedule(confirm, state, database, bot, 1)
    old = database.get_booking(booking_id)
    assert old["status"] == "cancelled", "старая запись закрыта атомарной операцией"
    rows = database.conn.execute(
        "SELECT * FROM bookings WHERE status = 'active'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["start_at"] == slots[3].isoformat()
    text = last_edit_text(confirm)
    assert "перенесена" in text
    callbacks = [b.callback_data for row in last_markup(confirm).inline_keyboard for b in row]
    assert f"reschedule:{rows[0]['id']}" in callbacks
    assert (await state.get_data()) == {}
    assert bot.send_message.await_count >= 1, "мастер уведомлён"


@pytest.mark.asyncio
async def test_double_confirm_no_duplicate(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    bot = FakeBot()
    await confirm_reschedule(callback("reschedule_confirm"), state, database, bot, 1)
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2
    notifications = bot.send_message.await_count
    # Повторное нажатие: состояние очищено — устаревший экран без дубликата.
    again = callback("reschedule_confirm")
    await confirm_reschedule(again, state, database, bot, 1)
    again.answer.assert_awaited_with(texts.STALE_SCREEN, show_alert=True)
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 2
    assert bot.send_message.await_count == notifications, "повторного уведомления нет"


@pytest.mark.asyncio
async def test_stale_fallback_handler_rejects(db):
    database, service_id = db
    booking_id = active_booking(database, service_id)
    for action in ("reschedule_confirm", "reschedule_back"):
        query = callback(action)
        state = fsm()  # пустое состояние — диалог завершён
        await reschedule_confirm_stale(query, state)
        query.answer.assert_awaited_with(texts.STALE_SCREEN, show_alert=True)
    assert database.get_booking(booking_id)["status"] == "active"


@pytest.mark.asyncio
async def test_confirm_reschedule_foreign_booking_rejected(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, tg_id=100, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    confirm = callback("reschedule_confirm", user_id=999)
    await confirm_reschedule(confirm, state, database, FakeBot(), 1)
    confirm.answer.assert_awaited_with(texts.BOOKING_NOT_FOUND, show_alert=True)
    assert database.get_booking(booking_id)["start_at"] == slots[0].isoformat()
    assert database.conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_confirm_reschedule_cancelled_booking_rejected(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=6)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[3])
    database.cancel_booking(booking_id)
    confirm = callback("reschedule_confirm")
    await confirm_reschedule(confirm, state, database, FakeBot(), 1)
    confirm.answer.assert_awaited_with(texts.BOOKING_NOT_FOUND, show_alert=True)
    assert database.conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE status = 'active'"
    ).fetchone()[0] == 0, "отменённая запись не воскресла"


@pytest.mark.asyncio
async def test_slot_taken_offers_fresh_dates(db):
    database, service_id = db
    slots = database.next_slots(service_id, limit=3)
    booking_id = active_booking(database, service_id, slot=slots[0])
    state, _ = await goto_confirm(database, service_id, booking_id, slots[2])
    # Слот заняли после показа подтверждения.
    active_booking(database, service_id, tg_id=200, slot=slots[2])
    confirm = callback("reschedule_confirm")
    await confirm_reschedule(confirm, state, database, FakeBot(), 1)
    confirm.answer.assert_awaited_with(texts.SLOT_TAKEN, show_alert=True)
    assert texts.CHOOSE_DATE in last_edit_text(confirm), "предложены актуальные даты"
    booking = database.get_booking(booking_id)
    assert booking["status"] == "active"
    assert booking["start_at"] == slots[0].isoformat()
    # Сценарий продолжается: даты можно выбрать заново.
    data = await state.get_data()
    assert data["reschedule_id"] == booking_id
    assert data["start_at"] is None
