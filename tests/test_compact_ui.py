"""Stage 4.2: компактный визуальный слой — caption без простынь."""

from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageCaption

import admin
import config
import texts
from database import LOCAL_TZ, SalonDB, utc_now
from views import day_card, day_keyboard


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", "14:00", "14:30")
    yield database, service_id
    database.close()


def callback(data):
    message = SimpleNamespace(
        photo=None,
        edit_text=AsyncMock(),
        edit_caption=AsyncMock(),
        delete=AsyncMock(),
        answer=AsyncMock(),
    )
    return SimpleNamespace(
        data=data, from_user=SimpleNamespace(id=1),
        message=message, answer=AsyncMock(),
    )


# ------------------------------------------------------- компактный день

def test_day_caption_compact_and_no_duplication(db):
    """Caption дня — сводка; записи только кнопками, без повторения в тексте."""
    database, service_id = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    for hour in (10, 12, 15):
        start = datetime.combine(day, time(hour), tzinfo=LOCAL_TZ)
        database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
    caption = day_card(database, day)
    assert len(caption) <= 400
    assert "3 записи" in caption and "6 000 ₽" in caption
    assert "Свободно " in caption
    assert "Перерыв 14:00–14:30" in caption
    assert "Анна" not in caption and "Маникюр" not in caption
    labels = [b.text for row in day_keyboard(database, day).inline_keyboard for b in row]
    booking_labels = [l for l in labels if l.startswith(("10:00", "12:00", "15:00"))]
    assert booking_labels == ["10:00 · Анна", "12:00 · Анна", "15:00 · Анна"]


def test_day_empty_is_compact(db):
    database, _ = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    caption = day_card(database, day)
    assert caption.count("\n") <= 3
    assert "0 записей" in caption


def test_day_title_compact(db):
    database, service_id = db
    today = utc_now().astimezone(LOCAL_TZ).date()
    if database.get_schedules()[today.weekday()]["is_working"]:
        caption = day_card(database, today)
        assert caption.startswith("<b>Сегодня · ")
    tomorrow = today + timedelta(days=1)
    caption = day_card(database, tomorrow)
    assert caption.startswith("<b>Завтра · ")


# ------------------------------------------------------- компактные конфликты

def test_conflict_caption_compact_and_retry_only_when_resolved(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    day = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    conflicts_seed = [h for h in range(9, 20) if h != 14]  # мимо перерыва 14:00–14:30
    booked, week = 0, 0
    while booked < 20:
        base = day + timedelta(weeks=week)
        for hour in conflicts_seed:
            if booked >= 20:
                break
            start = datetime.combine(base, time(hour), tzinfo=LOCAL_TZ)
            database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
            booked += 1
        week += 1
    conflicts = database.schedule_conflicts(day.weekday(), False, "09:00", "20:00")
    for page in range(len(admin.conflict_pages(conflicts))):
        text, markup = admin.conflict_screen(conflicts, page=page)
        assert len(text) <= 300, f"страница {page}: caption {len(text)}"
        assert "Анна" not in text, "записи не дублируются в caption"
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert "sched_retry" not in callbacks, (
            "«Сохранить снова» появляется только на экране «конфликты устранены»"
        )
    text, markup = admin.conflicts_resolved_screen()
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "sched_retry" in callbacks


# ------------------------------------------------------- пустые состояния

@pytest.mark.asyncio
async def test_reschedule_without_dates_shows_navigation(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    # Дат больше нет: все дни нерабочие. (Отключённая услуга с Stage 9.2 переносу
    # не мешает — снимки сохранены; сценарий проверен в tests/test_stage9_2.py.)
    for weekday in range(7):
        database.set_schedule(weekday, False, "09:00", "20:00", None, None)
    state = SimpleNamespace(update_data=AsyncMock(), get_data=AsyncMock(return_value={}))
    query = callback(f"admin_reschedule:{booking_id}")
    await admin.admin_reschedule(query, state, database)
    text = query.message.edit_text.await_args.args[0]
    assert text == texts.NO_FREE_DATES
    buttons = [b.text for row in query.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    assert "К записи" in buttons and texts.BACK_TO_PANEL in buttons
    state.update_data.assert_not_awaited(), "нет дат — перенос не начинается"


@pytest.mark.asyncio
async def test_reschedule_date_without_slots_shows_navigation(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    past_day = utc_now().astimezone(LOCAL_TZ).date() - timedelta(days=1)
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"service_id": service_id, "reschedule_id": booking_id}),
    )
    query = callback(f"admin_reschedule_date:{past_day.isoformat()}")
    await admin.admin_reschedule_date(query, state, database)
    text = query.message.edit_text.await_args.args[0]
    assert text == texts.NO_FREE_TIME
    callbacks = [b.callback_data for row in query.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    assert f"admin_reschedule:{booking_id}" in callbacks
    assert f"admin_booking:{booking_id}" in callbacks


@pytest.mark.asyncio
async def test_manual_times_empty_shows_hint_and_navigation(db):
    database, service_id = db
    past_day = utc_now().astimezone(LOCAL_TZ).date() - timedelta(days=1)
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"service_id": service_id, "day": past_day.isoformat()}),
    )
    query = callback("manual_back:times")
    await admin.manual_show_times(query, state, database)
    text = query.message.edit_text.await_args.args[0]
    assert texts.NO_FREE_TIME in text
    buttons = [b.text for row in query.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row]
    assert texts.BACK in buttons and texts.CANCEL_ACTION in buttons


# ------------------------------------------------------- send_panel: not modified

def _panel_message(bot, chat_id):
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=1),
        bot=bot,
        answer_photo=AsyncMock(return_value=SimpleNamespace(
            photo=[SimpleNamespace(file_id="new_file_id")], message_id=99,
        )),
    )


@pytest.mark.asyncio
async def test_send_panel_not_modified_keeps_message(db):
    database, _ = db
    error = TelegramBadRequest(
        EditMessageCaption(chat_id=4242, message_id=50, caption="x"),
        "Bad Request: message is not modified",
    )
    bot = SimpleNamespace(
        edit_message_caption=AsyncMock(side_effect=error),
        delete_message=AsyncMock(),
    )
    admin._panel_messages[4242] = 50
    message = _panel_message(bot, 4242)
    await admin.send_panel(message, database)
    bot.edit_message_caption.assert_awaited_once()
    bot.delete_message.assert_not_called(), "not modified — старое сообщение не удаляется"
    message.answer_photo.assert_not_called(), "not modified — новое фото не отправляется"
    assert admin._panel_messages[4242] == 50


@pytest.mark.asyncio
async def test_send_panel_edit_error_keeps_old_panel(db):
    database, _ = db
    error = TelegramBadRequest(
        EditMessageCaption(chat_id=4243, message_id=50, caption="x"),
        "Bad Request: message to edit not found",
    )
    bot = SimpleNamespace(
        edit_message_caption=AsyncMock(side_effect=error),
        delete_message=AsyncMock(),
    )
    admin._panel_messages[4243] = 50
    message = _panel_message(bot, 4243)
    await admin.send_panel(message, database)
    bot.delete_message.assert_not_called(), "временная ошибка — панель не удаляется"
    message.answer_photo.assert_awaited_once()
    assert admin._panel_messages[4243] == 99


# ------------------------------------------------------- панель и настройки

def test_panel_caption_compact_no_default_tagline(db, monkeypatch):
    database, service_id = db
    monkeypatch.setattr(config, "MASTER_DISPLAY_NAME", "")
    monkeypatch.setattr(config, "MASTER_TAGLINE", "")
    caption = admin.panel_caption(database)
    assert "Частный мастер" not in caption
    assert caption.count("\n") <= 2
    assert caption.startswith("<b>Маникюр</b>\nСегодня · ")
    monkeypatch.setattr(config, "MASTER_TAGLINE", "Студия у парка")
    caption = admin.panel_caption(database)
    assert "Студия у парка" in caption


def test_panel_shows_current_and_next(db, monkeypatch):
    database, service_id = db
    # Фиксированная дата и время: тест не зависит от часового пояса и времени суток.
    day = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    current_start = datetime.combine(day, time(10), tzinfo=LOCAL_TZ)
    next_start = datetime.combine(day, time(12), tzinfo=LOCAL_TZ)
    database.create_client_with_booking(None, "Анна", "+79990000001", service_id, current_start)
    database.create_client_with_booking(None, "Борис", "+79990000002", service_id, next_start)
    fake_now = datetime.combine(day, time(10, 30), tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    monkeypatch.setattr(admin, "utc_now", lambda: fake_now)
    caption = admin.panel_caption(database)
    assert "Сейчас 10:00 · Анна" in caption
    assert "Далее 12:00 · Борис" in caption
    assert "Ближайшая" not in caption


def test_settings_caption_one_line(db):
    database, _ = db
    text, _ = admin.settings_screen(database)
    assert text.count("\n") <= 1
    assert "Повтор через 21 день" in text
    assert "Запись от 2 ч" in text
    assert "Слот 30 мин" in text
