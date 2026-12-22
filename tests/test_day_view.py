from datetime import datetime, time, timedelta

import pytest

from admin import day_card, day_keyboard
from views import week_schedule_text
from database import LOCAL_TZ, SalonDB


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    database.update_master(slot_step_min=60)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(6):
        database.set_schedule(weekday, True, "09:00", "18:00", "15:00", "15:30")
    database.set_schedule(6, False)
    yield database, service_id
    database.close()


def test_day_card_compact_summary_and_buttons(db):
    database, service_id = db
    day = (datetime.now(LOCAL_TZ) + timedelta(days=1)).date()
    while day.weekday() == 6:
        day += timedelta(days=1)
    start = datetime.combine(day, time(12), tzinfo=LOCAL_TZ)
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
    database.add_block(day, "14:00", "15:00", "Обед")
    text = day_card(database, day)
    # Компактная сводка: записи не дублируются в caption.
    assert "1 запись" in text
    assert "окон" in text
    assert "2 000 ₽" in text  # выручка — в строке сводки
    assert "Свободно " in text
    assert "Перерыв 15:00–15:30 · Блокировок 1" in text
    assert "Анна" not in text and "Маникюр" not in text
    # Запись доступна кнопкой.
    buttons = [b.text for row in day_keyboard(database, day).inline_keyboard for b in row]
    assert "12:00 · Анна" in buttons


def test_day_card_paginates_long_days(db):
    from views import DAY_PAGE_SIZE, day_page_count

    database, service_id = db
    day = (datetime.now(LOCAL_TZ) + timedelta(days=1)).date()
    while day.weekday() == 6:
        day += timedelta(days=1)
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    total = DAY_PAGE_SIZE + 2
    hours = (9, 10, 11, 12, 13, 14, 16, 17)
    assert len(hours) == total
    for hour in hours:
        start = datetime.combine(day, time(hour), tzinfo=LOCAL_TZ)
        database.create_booking(client_id, service_id, start, now=start - timedelta(hours=3))
    assert day_page_count(database, day) == 2
    first = day_card(database, day, page=0)
    second = day_card(database, day, page=1)
    assert "Страница 1 из 2" in first and "Страница 2 из 2" in second
    assert len(first) <= 1024 and len(second) <= 1024
    # Все записи доступны кнопками на своих страницах.
    for page, expected in ((0, DAY_PAGE_SIZE), (1, 2)):
        callbacks = [b.callback_data for row in day_keyboard(database, day, page=page, pages=2).inline_keyboard for b in row]
        booking_buttons = [c for c in callbacks if c and c.startswith("admin_booking:")]
        assert len(booking_buttons) == expected
    keyboard = day_keyboard(database, day, page=0, pages=2)
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert f"admin_day:{day.isoformat()}:1" in callbacks


def test_day_navigation_and_week_schedule(db):
    database, service_id = db
    day = datetime.now(LOCAL_TZ).date()
    keyboard = day_keyboard(database, day)
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert f"admin_day:{(day - timedelta(days=1)).isoformat()}" in callbacks
    assert f"admin_day:{(day + timedelta(days=1)).isoformat()}" in callbacks
    assert "admin_day_pick" in callbacks
    text = week_schedule_text(database)
    assert "Рабочая неделя" in text
