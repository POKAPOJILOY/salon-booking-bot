"""Stage 5.2: экран недели и карточка дня мастера — даты, сегодня, повтор."""

from datetime import date, datetime

import texts
from admin import schedule_day_screen
from database import LOCAL_TZ, SalonDB
from views import week_schedule_keyboard, week_schedule_text, week_screen


def make_db():
    database = SalonDB(":memory:", master_id=1)
    for weekday in range(6):
        database.set_schedule(weekday, True, "09:00", "18:00", "15:00", "15:30")
    database.set_schedule(6, False)
    return database


def day_labels(keyboard):
    return [
        button.text
        for row in keyboard.inline_keyboard[:7]
        for button in row
    ]


def test_week_starts_on_monday_with_all_dates():
    database = make_db()
    today = date(2026, 12, 24)  # четверг
    keyboard = week_schedule_keyboard(database, today=today)
    labels = day_labels(keyboard)
    assert labels[0].startswith("Пн 21.12")
    assert labels[6].startswith("Вс 27.12")
    expected = ["21.12", "22.12", "23.12", "24.12", "25.12", "26.12", "27.12"]
    for label, expected_date in zip(labels, expected):
        assert expected_date in label
    database.close()


def test_week_range_in_caption():
    database = make_db()
    text = week_schedule_text(database, today=date(2026, 12, 24))
    assert "Рабочая неделя" in text
    assert "21–27 декабря" in text
    database.close()


def test_week_range_crosses_month():
    database = make_db()
    text = week_schedule_text(database, today=date(2026, 11, 30))  # понедельник
    assert "30 ноября – 6 декабря" in text
    keyboard = week_schedule_keyboard(database, today=date(2026, 11, 30))
    labels = day_labels(keyboard)
    assert labels[0].startswith("Пн 30.11")
    assert labels[6].startswith("Вс 06.12")
    database.close()


def test_week_range_crosses_year():
    database = make_db()
    text = week_schedule_text(database, today=date(2026, 12, 31))  # четверг
    assert "28 декабря – 3 января" in text
    keyboard = week_schedule_keyboard(database, today=date(2026, 12, 31))
    labels = day_labels(keyboard)
    assert labels[0].startswith("Пн 28.12")
    assert labels[3].startswith("Чт 31.12")
    assert labels[6].startswith("Вс 03.01")
    database.close()


def test_today_marked_exactly_once():
    database = make_db()
    keyboard = week_schedule_keyboard(database, today=date(2026, 12, 24))
    labels = day_labels(keyboard)
    assert sum("сегодня" in label for label in labels) == 1
    assert "сегодня" in labels[3], "четверг 24.12 — сегодня"
    database.close()


def test_working_days_show_hours_off_day_without():
    database = make_db()
    keyboard = week_schedule_keyboard(database, today=date(2026, 12, 24))
    labels = day_labels(keyboard)
    for label in labels[:6]:
        assert "09–18" in label
    assert "Выходной" in labels[6]
    assert "09–18" not in labels[6]
    database.close()


def test_non_round_hours_keep_minutes():
    database = SalonDB(":memory:", master_id=1)
    database.set_schedule(0, True, "09:30", "18:45", None, None)
    keyboard = week_schedule_keyboard(database, today=date(2026, 12, 21))
    labels = day_labels(keyboard)
    assert "09:30–18:45" in labels[0]
    database.close()


def test_repeat_note_present_in_week_and_day_card():
    database = make_db()
    assert "повторяются каждую неделю" in week_schedule_text(database, today=date(2026, 12, 24))
    text, _ = schedule_day_screen(database, 1)
    assert "повторяется каждую неделю" in text or "повторяются каждую неделю" in text
    database.close()


def test_week_keyboard_callbacks_and_panel_button():
    database = make_db()
    keyboard = week_schedule_keyboard(database, today=date(2026, 12, 24))
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert callbacks[:7] == [f"sched_day:{weekday}" for weekday in range(7)]
    assert callbacks[-1] == "panel"
    assert all(len(row) == 1 for row in keyboard.inline_keyboard), "по одному дню в ряд"
    database.close()


def test_day_card_working_day_contents():
    database = make_db()
    text, keyboard = schedule_day_screen(database, 1)  # вторник
    assert "Вторник" in text
    assert "Рабочий день · 09:00–18:00" in text
    assert "Перерыв: 15:00–15:30" in text
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert callbacks == ["sched_hours:1", "sched_break:1", "sched_off:1", "panel:schedule"]
    database.close()


def test_day_card_without_break_shows_no_break():
    database = SalonDB(":memory:", master_id=1)
    database.set_schedule(2, True, "10:00", "19:00", None, None)
    text, _ = schedule_day_screen(database, 2)
    assert "Без перерыва" in text
    assert "Рабочий день · 10:00–19:00" in text
    database.close()


def test_day_card_day_off_has_no_empty_intervals():
    database = make_db()
    text, keyboard = schedule_day_screen(database, 6)  # воскресенье
    assert "Воскресенье" in text
    assert "Выходной" in text
    assert "Рабочий день" not in text
    assert "Перерыв" not in text
    assert "–" not in text.split("\n")[1], "у выходного нет строки с часами"
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert callbacks == ["sched_work:6", "panel:schedule"]
    database.close()


def test_day_card_shows_date_of_current_week():
    database = make_db()
    text, _ = schedule_day_screen(database, 1)
    today = datetime.now(LOCAL_TZ).date()
    monday = today.fromordinal(today.toordinal() - today.weekday())
    tuesday = monday.fromordinal(monday.toordinal() + 1)
    assert f"{tuesday.day} {texts.MONTHS[tuesday.month - 1]}" in text
    database.close()


def test_week_screen_uses_single_date():
    database = make_db()
    text, keyboard = week_screen(database)
    labels = day_labels(keyboard)
    today = datetime.now(LOCAL_TZ).date()
    assert sum("сегодня" in label for label in labels) == 1
    monday = today.fromordinal(today.toordinal() - today.weekday())
    sunday = monday.fromordinal(monday.toordinal() + 6)
    assert texts.week_range(monday, sunday) in text
    database.close()
