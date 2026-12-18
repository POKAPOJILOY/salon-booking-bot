from keyboards import client_reply_menu, master_reply_menu, next_step_keyboard
from texts import done_text


def test_master_reply_menu_has_panel_today_and_manual_booking():
    menu = master_reply_menu()
    assert menu.resize_keyboard
    assert [len(row) for row in menu.keyboard] == [2, 1]
    assert [button.text for row in menu.keyboard for button in row] == [
        "Панель", "Сегодня",
        "Новая запись",
    ]
    # Кнопка «Записи» больше не открывает Mini App принудительно.
    assert all(not getattr(button, "web_app", None) for row in menu.keyboard for button in row)


def test_client_reply_menu_has_booking_and_active_bookings():
    menu = client_reply_menu()
    assert [[button.text for button in row] for row in menu.keyboard] == [["📝 Записаться", "📋 Мои записи"]]


def test_every_completed_action_has_contextual_next_steps():
    for scenario in ("booking", "cancel", "block", "service", "schedule", "settings"):
        keyboard = next_step_keyboard(scenario)
        assert 2 <= sum(len(row) for row in keyboard.inline_keyboard) <= 3
    text = done_text("услуга сохранена")
    assert text == "Услуга сохранена."
