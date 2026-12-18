from datetime import date

from database import SalonDB
from views import week_schedule_keyboard, week_schedule_text


def test_week_schedule_caption_and_compact_day_buttons():
    database = SalonDB(":memory:", master_id=1)
    for weekday in range(6):
        database.set_schedule(weekday, True, "09:00", "18:00", "15:00", "15:30")
    database.set_schedule(6, False)
    text = week_schedule_text(database, today=date(2026, 11, 13))
    assert "Расписание" in text
    assert "Выберите день" in text
    keyboard = week_schedule_keyboard(database)
    labels = [button.text for row in keyboard.inline_keyboard for button in row][:7]
    assert labels == [
        "Пн · 09–18", "Вт · 09–18", "Ср · 09–18", "Чт · 09–18",
        "Пт · 09–18", "Сб · 09–18", "Вс · Выходной",
    ]
    database.close()


def test_week_keyboard_has_seven_day_shortcuts():
    database = SalonDB(":memory:", master_id=1)
    keyboard = week_schedule_keyboard(database)
    callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row][:7]
    assert callbacks == [f"sched_day:{weekday}" for weekday in range(7)]
    database.close()
