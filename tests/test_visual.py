"""Stage 4.1: визуальный слой Telegram-интерфейса мастера."""

import re
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText

import admin
import texts
from database import LOCAL_TZ, SalonDB, utc_now
from keyboards import dates_keyboard, services_keyboard
from views import day_card, day_keyboard, day_page_count


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", None, None)
    yield database, service_id
    database.close()


def callback(data, photo=False, edit_error=None):
    message = SimpleNamespace(
        photo=[SimpleNamespace(file_id="f")] if photo else None,
        edit_text=AsyncMock(side_effect=edit_error),
        edit_caption=AsyncMock(side_effect=edit_error),
        delete=AsyncMock(),
        answer=AsyncMock(),
    )
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=1),
        message=message,
        answer=AsyncMock(),
    )


# ------------------------------------------------------- photo vs text

@pytest.mark.asyncio
async def test_edit_helper_uses_caption_for_photo_and_text_otherwise():
    query = callback("panel", photo=True)
    await admin.edit_callback_message(query, "<b>Экран</b>", None)
    query.message.edit_caption.assert_awaited_once()
    assert query.message.edit_caption.await_args.kwargs["parse_mode"] == "HTML"
    query.message.edit_text.assert_not_awaited()

    query = callback("panel", photo=False)
    await admin.edit_callback_message(query, "<b>Экран</b>", None)
    query.message.edit_text.assert_awaited_once()
    query.message.edit_caption.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("photo", [True, False])
async def test_message_not_modified_is_ignored(photo):
    error = TelegramBadRequest(
        EditMessageText(chat_id=1, message_id=1, text="x"),
        "Bad Request: message is not modified",
    )
    query = callback("panel", photo=photo, edit_error=error)
    await admin.edit_callback_message(query, "Экран", None)
    query.message.delete.assert_not_awaited()
    query.message.answer.assert_not_awaited()


# ------------------------------------------------------- лимит caption

def _book_many(database, service_id, count):
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    hour, booked = 9, 0
    while booked < count:
        start = datetime.combine(day, time(hour), tzinfo=LOCAL_TZ)
        database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
        hour += 1
        booked += 1
    return day


def test_day_caption_fits_limit_and_paginates(db):
    database, service_id = db
    for weekday in range(7):
        database.set_schedule(weekday, True, "08:00", "23:00", None, None)
    day = _book_many(database, service_id, 14)
    pages = day_page_count(database, day)
    assert pages == 3
    for page in range(pages):
        caption = day_card(database, day, page=page)
        assert len(caption) <= 1024
        keyboard = day_keyboard(database, day, page=page, pages=pages)
        labels = [b.text for row in keyboard.inline_keyboard for b in row]
        assert f"{page + 1}/{pages}" in labels


def test_panel_caption_fits_limit(db):
    database, service_id = db
    _book_many(database, service_id, 10)
    assert len(admin.panel_caption(database)) <= 1024


# ------------------------------------------------------- экранирование HTML

def test_html_in_client_service_and_block_reason_is_escaped(db):
    database, service_id = db
    evil_service = database.add_service("<b>Стрижка</b>", 1500, 60)
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    start = datetime.combine(day, time(12), tzinfo=LOCAL_TZ)
    client_id = database.upsert_client(100, "<img src=x>", "+79990000000")
    booking_id = database.create_booking(
        client_id, evil_service, start, now=start - timedelta(hours=3)
    )
    database.add_block(day, "15:00", "16:00", "<script>alert(1)</script>")
    text = day_card(database, day)
    _assert_html_valid(text)
    # Компактный caption не дублирует записи: имя/услуга — в кнопках и карточке.
    assert "<img src=x>" not in text and "Стрижка" not in text
    buttons = [b.text for row in day_keyboard(database, day).inline_keyboard for b in row]
    assert any("<img src=x>" in label for label in buttons)

    card = texts.admin_booking_card(database.get_booking(booking_id))
    assert "<img src=x>" not in card and "&lt;img src=x&gt;" in card

    block_card = texts.block_card(database.list_blocks(from_date=day)[0])
    assert "<script>" not in block_card and "&lt;script&gt;" in block_card


def test_html_in_conflict_text_is_escaped(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    database.create_client_with_booking(None, "<b>Анна</b>", "+79990000000", service_id, start)
    weekday = texts.local_time(start.isoformat()).weekday()
    conflicts = database.schedule_conflicts(weekday, False, "09:00", "20:00")
    text = texts.schedule_conflict_text(conflicts)
    # Caption — только сводка; имя — сырым текстом в кнопке (не HTML).
    assert text.startswith("<b>Нужно решить")
    assert "Анна" not in text
    _, markup = admin.conflict_screen(conflicts)
    labels = [b.text for row in markup.inline_keyboard for b in row
              if b.callback_data.startswith("conflict_card:")]
    assert any("<b>Анна</b>" in label for label in labels)


# ------------------------------------------------------- старые callback_data

@pytest.mark.asyncio
async def test_legacy_callbacks_still_work(db):
    database, service_id = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    block_id = database.add_block(day, "12:00", "13:00", "Обед")

    query = callback(f"block_delete:{block_id}")
    await admin.block_delete_confirm(query, database)
    assert "Удалить блок" in query.message.edit_text.await_args.args[0]

    query = callback(f"service_toggle:{service_id}:False")
    await admin.service_toggle(query, database)
    assert database.get_service(service_id)["is_active"] == 1
    assert "Удалить услугу" in query.message.edit_text.await_args.args[0]
    await admin.service_delete_confirm(callback(f"service_delete_confirm:{service_id}"), database)
    assert database.get_service(service_id)["is_active"] == 0
    query = callback(f"service_toggle:{service_id}:True")
    await admin.service_toggle(query, database)
    assert database.get_service(service_id)["is_active"] == 0


# ------------------------------------------------------- карточки и пагинация

@pytest.mark.asyncio
async def test_service_list_and_card(db):
    database, service_id = db
    for index in range(9):
        database.add_service(f"Услуга {index}", 1000 + index, 30)
    text, markup = admin.services_screen(database, page=0)
    assert len(text) <= 1024
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "svc_page:1" in callbacks
    text, markup = admin.services_screen(database, page=1)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "2/2" in labels
    assert f"service_card:{service_id}" in callbacks or any(
        c.startswith("service_card:") for c in callbacks
    )

    query = callback(f"service_card:{service_id}")
    await admin.service_card_open(query, database)
    card_text = query.message.edit_text.await_args.args[0]
    assert "Маникюр" in card_text and "2 000 ₽" in card_text
    card_callbacks = [
        b.callback_data
        for row in query.message.edit_text.await_args.kwargs["reply_markup"].inline_keyboard
        for b in row
    ]
    assert f"service_toggle:{service_id}:False" not in card_callbacks
    assert f"service_delete:{service_id}" in card_callbacks


@pytest.mark.asyncio
async def test_blocks_pagination(db):
    database, _ = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    for index in range(10):
        database.add_block(day + timedelta(days=index), "12:00", "13:00", f"Блок {index}")
    text, markup = admin.blocks_screen(database, page=0)
    assert len(text) <= 1024
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "blk_page:1" in callbacks
    text, markup = admin.blocks_screen(database, page=1)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "2/2" in labels


# ------------------------------------------------------- пагинация конфликтов

def _many_conflicts(database, service_id, count):
    """count активных записей на одном weekday → конфликты при выходном дне."""
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    booked, week = 0, 0
    while booked < count:
        base = day + timedelta(weeks=week)
        for hour in range(9, 20):
            if booked >= count:
                break
            start = datetime.combine(base, time(hour), tzinfo=LOCAL_TZ)
            database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
            booked += 1
        week += 1
    return database.schedule_conflicts(day.weekday(), False, "09:00", "20:00")


def _conflict_ids(markup):
    return [
        int(button.callback_data.split(":")[1])
        for row in markup.inline_keyboard
        for button in row
        if button.callback_data.startswith("conflict_card:")
    ]


@pytest.mark.parametrize("count", [1, 8, 20, 60])
def test_conflict_pagination_covers_all_and_fits_limit(db, count):
    database, service_id = db
    conflicts = _many_conflicts(database, service_id, count)
    assert len(conflicts) == count
    chunks = admin.conflict_pages(conflicts)
    seen = []
    for page in range(len(chunks)):
        text, markup = admin.conflict_screen(conflicts, page=page)
        assert len(text) <= 1024, f"страница {page}: caption {len(text)} > 1024"
        # кнопки страницы соответствуют записям её текста
        assert _conflict_ids(markup) == [b["id"] for b in chunks[page]]
        if len(chunks) > 1:
            assert f"Страница {page + 1} из {len(chunks)}" in text
        seen.extend(_conflict_ids(markup))
    assert sorted(seen) == sorted(b["id"] for b in conflicts), (
        "все конфликты доступны через пагинацию"
    )
    if len(chunks) > 1:
        _, markup = admin.conflict_screen(conflicts, page=0)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert "sched_conflicts:1" in callbacks


def test_conflict_screen_buttons_full_width_and_short(db):
    database, service_id = db
    conflicts = _many_conflicts(database, service_id, 2)
    _, markup = admin.conflict_screen(conflicts)
    rows = [row for row in markup.inline_keyboard
            if row[0].callback_data.startswith("conflict_card:")]
    assert all(len(row) == 1 for row in rows), "одна запись — одна кнопка во всю ширину"
    labels = [row[0].text for row in rows]
    assert all("·" in label and not label.startswith(("Перенести", "Отменить"))
               for label in labels)


# ------------------------------------------------------- длинные данные дня

def test_day_card_long_names_fit_limit(db):
    database, _ = db
    long_service = database.add_service("Д" * 100, 3200, 60)
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "А" * 80, "+79990000000")
    for hour in range(9, 15):
        start = datetime.combine(day, time(hour), tzinfo=LOCAL_TZ)
        database.create_booking(client_id, long_service, start, now=start - timedelta(hours=3))
    pages = day_page_count(database, day)
    total_buttons = 0
    for page in range(pages):
        caption = day_card(database, day, page=page)
        assert len(caption) <= 1024, f"страница {page}: caption {len(caption)} > 1024"
        keyboard = day_keyboard(database, day, page=page, pages=pages)
        total_buttons += sum(
            1 for row in keyboard.inline_keyboard for b in row
            if b.callback_data.startswith("admin_booking:")
        )
    assert total_buttons == 6, "все записи доступны через страницы дня"


# ------------------------------------------------------- длинные причины блокировок

@pytest.mark.asyncio
@pytest.mark.parametrize("length", [1000, 5000])
async def test_legacy_long_block_reason_fits_limits(db, length):
    database, _ = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    block_id = database.add_block(day, "12:00", "13:00", "Р" * length)
    card = texts.block_card(database.get_block(block_id))
    assert len(card) <= 1024
    assert len(day_card(database, day)) <= 1024
    query = callback(f"block_delete:{block_id}")
    await admin.block_delete_confirm(query, database)
    question = query.message.edit_text.await_args.args[0]
    assert len(question) <= 1024


@pytest.mark.asyncio
async def test_block_reason_longer_than_200_rejected(db):
    database, _ = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={
            "day": day.isoformat(), "start_time": "12:00", "end_time": "13:00",
        }),
        set_state=AsyncMock(),
        clear=AsyncMock(),
    )
    msg = SimpleNamespace(text="Р" * 201, answer=AsyncMock())
    await admin.block_reason(msg, state, database, AsyncMock(), 1)
    assert texts.BLOCK_REASON_TOO_LONG in msg.answer.await_args.args[0]
    assert database.list_blocks(from_date=day) == [], "слишком длинная причина не сохраняется"


# ------------------------------------------------------- спецсимволы в длинных значениях

def _assert_html_valid(text):
    assert text.count("<b>") == text.count("</b>"), "разорван тег <b>"
    assert not re.search(r"&(?!lt;|gt;|amp;|quot;|#)", text), "разорвана HTML-сущность"


def test_special_chars_in_long_values_keep_html_valid(db):
    database, _ = db
    evil_service = database.add_service("<b>&amp;" * 12, 1500, 60)
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "<img>&<b>" * 10, "+79990000000")
    start = datetime.combine(day, time(12), tzinfo=LOCAL_TZ)
    booking_id = database.create_booking(
        client_id, evil_service, start, now=start - timedelta(hours=3)
    )
    block_id = database.add_block(day, "15:00", "16:00", "<script>&" * 200)
    _assert_html_valid(day_card(database, day))
    _assert_html_valid(texts.block_card(database.get_block(block_id)))
    _assert_html_valid(texts.admin_booking_card(database.get_booking(booking_id)))
    conflicts = database.schedule_conflicts(day.weekday(), False, "09:00", "20:00")
    for page in range(len(admin.conflict_pages(conflicts))):
        text, _ = admin.conflict_screen(conflicts, page=page)
        _assert_html_valid(text)


# ------------------------------------------------------- экранированные длины блокировок

@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["&" * 200, "&" * 300, "<" * 300, ">" * 300, "&" * 5000])
async def test_block_card_and_delete_confirm_fit_limit_after_escape(db, reason):
    """Лимит проверяется ПОСЛЕ html.escape: «&» → «&amp;» не разрывается."""
    database, _ = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    block_id = database.add_block(day, "12:00", "13:00", reason)
    card = texts.block_card(database.get_block(block_id))
    assert len(card) <= 1024
    _assert_html_valid(card)
    query = callback(f"block_delete:{block_id}")
    await admin.block_delete_confirm(query, database)
    question = query.message.edit_text.await_args.args[0]
    assert len(question) <= 1024
    _assert_html_valid(question)


def _book_hours(database, service_id, day, hours):
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    for hour in hours:
        start = datetime.combine(day, time(hour), tzinfo=LOCAL_TZ)
        database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))


@pytest.mark.parametrize("blocks_count", [3, 12])
@pytest.mark.parametrize("with_bookings", [True, False])
def test_day_with_many_long_block_reasons_fits_limit(db, blocks_count, with_bookings):
    database, service_id = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    for index in range(blocks_count):
        hour = 6 + index // 2
        minute = 30 * (index % 2)
        database.add_block(
            day, f"{hour:02d}:{minute:02d}", f"{hour:02d}:{minute + 15:02d}", "&" * 5000
        )
    if with_bookings:
        _book_hours(database, service_id, day, range(18, 20))
    pages = day_page_count(database, day)
    total_buttons = 0
    for page in range(pages):
        caption = day_card(database, day, page=page)
        assert len(caption) <= 1024, f"страница {page}: caption {len(caption)} > 1024"
        _assert_html_valid(caption)
        keyboard = day_keyboard(database, day, page=page, pages=pages)
        total_buttons += sum(
            1 for row in keyboard.inline_keyboard for b in row
            if b.callback_data.startswith("admin_booking:")
        )
    if with_bookings:
        assert total_buttons == 2, "записи дня доступны через пагинацию"
    assert f"Блокировок {blocks_count}" in day_card(database, day), (
        "блокировки — одной компактной строкой"
    )


# ------------------------------------------------------- финальная полировка подписей

def test_settings_button_renamed():
    database = SalonDB(":memory:", master_id=1)
    _, markup = admin.settings_screen(database)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "Срок записи" in labels
    assert "Минимум до записи" not in labels
    database.close()


def test_booking_card_compact_cancel(db):
    database, service_id = db
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_client_with_booking(None, "Анна", "+79990000000", service_id, start)
    _, markup = admin.booking_card_screen(database.get_booking(booking_id))
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert "Перенести" in labels and "Отменить" in labels
    assert "Отменить запись" not in labels


def test_format_day_short():
    assert texts.format_day_short(date(2026, 12, 18)) == "Пт 18.12"
    assert texts.format_day_short(date(2026, 1, 5)) == "Пн 05.01"


def test_fallback_dates_keyboard_uses_short_format(db):
    database, service_id = db
    keyboard = dates_keyboard(database, service_id)
    label = keyboard.inline_keyboard[0][0].text
    day = database.available_dates(service_id)[0]
    assert label == texts.format_day_short(day)


def test_long_service_buttons_keep_price_and_duration(db):
    database, _ = db
    database.add_service("Д" * 100, 1000000, 720)
    _, markup = admin.services_screen(database)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    extreme = next(label for label in labels if label.startswith("Д"))
    assert "…" in extreme, "длинное название сокращается разумно"
    assert "Д" * 100 not in extreme
    assert len(extreme) > 20, "название читаемое, а не 9 символов"
    assert all("1 000 000 ₽" not in label for label in labels), "цена — в карточке"

    _, markup = admin.manual_services_screen(database)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    extreme = next(label for label in labels if "720 мин" in label)
    assert "…" in extreme and "Д" * 100 not in extreme

    keyboard = services_keyboard(database)
    labels = [b.text for row in keyboard.inline_keyboard for b in row]
    extreme = next(label for label in labels if "1 000 000 ₽" in label)
    assert "720 мин" in extreme and "…" in extreme

    # Полное название, цена и длительность остаются в карточке услуги.
    service = next(s for s in database.list_services() if s["price"] == 1000000)
    card = texts.service_card(service)
    assert "Д" * 100 in card and "1 000 000 ₽" in card and "720 минут" in card


def test_day_booking_buttons_use_short_name(db):
    database, service_id = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "А" * 80, "+79990000000")
    start = datetime.combine(day, time(10), tzinfo=LOCAL_TZ)
    database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
    keyboard = day_keyboard(database, day)
    labels = [b.text for row in keyboard.inline_keyboard for b in row]
    booking_label = next(label for label in labels if label.startswith("10:00 ·"))
    assert "…" in booking_label and "А" * 80 not in booking_label
    assert len(booking_label) <= len("10:00 · ") + 17
