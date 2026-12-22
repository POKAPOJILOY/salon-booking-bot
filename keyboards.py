from datetime import date

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, WebAppInfo

import config
import texts
from database import SalonDB, local_time


def inline_keyboard(buttons: list[tuple[str, str]], columns: int = 1) -> InlineKeyboardMarkup:
    rows = [buttons[index:index + columns] for index in range(0, len(buttons), columns)]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=text, callback_data=data) for text, data in row]
            for row in rows
        ]
    )


def master_reply_menu() -> ReplyKeyboardMarkup:
    # Три быстрые кнопки; остальные разделы — внутри панели мастера.
    # Старые подписи из уже отправленных клавиатур обрабатываются как псевдонимы.
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=texts.MASTER_PANEL), KeyboardButton(text=texts.MASTER_TODAY)],
            [KeyboardButton(text=texts.MASTER_ADD)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Меню мастера",
    )


def panel_keyboard() -> InlineKeyboardMarkup:
    if config.WEBAPP_PUBLIC_URL:
        bookings = InlineKeyboardButton(
            text="Записи",
            web_app=WebAppInfo(url=f"{config.WEBAPP_PUBLIC_URL}/app/master"),
        )
    else:
        bookings = InlineKeyboardButton(text="Записи", callback_data="panel:bookings")
    rows = [
        [
            bookings,
            InlineKeyboardButton(text="Рабочая неделя", callback_data="panel:schedule"),
        ],
        [
            InlineKeyboardButton(text="Услуги", callback_data="panel:services"),
            InlineKeyboardButton(text="Блокировки", callback_data="panel:blocks"),
        ],
        [InlineKeyboardButton(text="Новая запись", callback_data="panel:manual")],
        [InlineKeyboardButton(text="Настройки", callback_data="panel:settings")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def client_reply_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[
            KeyboardButton(text=texts.CLIENT_BOOK),
            KeyboardButton(text=texts.CLIENT_BOOKINGS),
        ]],
        resize_keyboard=True,
        input_field_placeholder="Запись и ваши визиты",
    )


def next_step_keyboard(scenario: str) -> InlineKeyboardMarkup:
    actions = {
        "booking": [
            (texts.NEXT_BOOKINGS_TODAY, "admin_bookings"),
            (texts.NEXT_ADD_ANOTHER, "admin_manual"),
            (texts.NEXT_BLOCK, "admin_block"),
        ],
        "cancel": [
            (texts.MASTER_BOOKINGS, "admin_bookings"),
            (texts.MASTER_ADD, "admin_manual"),
        ],
        "block": [
            (texts.BLOCKS_MY, "admin_blocks"),
            (texts.MASTER_BOOKINGS, "admin_bookings"),
            (texts.NEXT_SCHEDULE, "admin_schedule"),
        ],
        "service": [
            (texts.NEXT_ALL_SERVICES, "admin_services"),
            (texts.NEXT_LINK, "admin_link"),
        ],
        "schedule": [
            (texts.NEXT_SCHEDULE, "admin_schedule"),
            (texts.MASTER_BOOKINGS, "admin_bookings"),
        ],
        "settings": [
            (texts.NEXT_SETTINGS, "admin_settings"),
            (texts.NEXT_STATS, "admin_stats"),
        ],
        "client": [
            (texts.CLIENT_BOOKINGS, "client_bookings"),
            (texts.CLIENT_BOOK, "book"),
        ],
    }
    return inline_keyboard(actions[scenario])


def services_keyboard(db: SalonDB) -> InlineKeyboardMarkup:
    return inline_keyboard([
        (f"{texts.short(service['name'], 12)} · {texts.money(service['price'])} · {service['duration_min']} мин", f"service:{service['id']}")
        for service in db.list_services()
    ])


def dates_keyboard(
    db: SalonDB,
    service_id: int,
    duration_min: int | None = None,
    exclude_booking_id: int | None = None,
    allow_inactive_service: bool = False,
) -> InlineKeyboardMarkup:
    return inline_keyboard([
        (texts.format_day_short(day), f"date:{day.isoformat()}")
        for day in db.available_dates(
            service_id, duration_min=duration_min, exclude_booking_id=exclude_booking_id,
            allow_inactive_service=allow_inactive_service,
        )
    ], columns=3)


def times_keyboard(
    db: SalonDB,
    service_id: int,
    day: date,
    duration_min: int | None = None,
    exclude_booking_id: int | None = None,
    allow_inactive_service: bool = False,
) -> InlineKeyboardMarkup:
    buttons = [
        (f"{local_time(slot.isoformat()):%H:%M}", f"time:{slot.isoformat()}")
        for slot in db.available_slots(
            service_id, day, duration_min=duration_min, exclude_booking_id=exclude_booking_id,
            allow_inactive_service=allow_inactive_service,
        )
    ]
    keyboard = inline_keyboard(buttons, columns=4)
    keyboard.inline_keyboard.append([InlineKeyboardButton(text="← Другая дата", callback_data="dates")])
    return keyboard


def booking_actions(booking_id: int) -> InlineKeyboardMarkup:
    return inline_keyboard([
        ("🔄 Перенести", f"reschedule:{booking_id}"),
        ("❌ Отменить", f"cancel:{booking_id}"),
    ], columns=2)


def booking_card_actions(booking_id: int) -> InlineKeyboardMarkup:
    """Действия карточки записи клиента: перенос/отмена + возврат к списку."""
    return inline_keyboard([
        ("🔄 Перенести", f"reschedule:{booking_id}"),
        ("❌ Отменить", f"cancel:{booking_id}"),
        (texts.CLIENT_BOOKINGS, "client_bookings"),
    ], columns=2)


def client_bookings_keyboard(rows) -> InlineKeyboardMarkup:
    """Список активных записей кнопками (ближайшая сверху) + вход в запись."""
    buttons = [
        (
            f"{texts.format_day_short(local_time(row['start_at']).date())} · "
            f"{local_time(row['start_at']):%H:%M} · {texts.short(row['service_name'], 12)}",
            f"cbooking:{row['id']}",
        )
        for row in rows
    ]
    buttons.append((texts.CLIENT_BOOK, "book"))
    return inline_keyboard(buttons)


def confirm_keyboard() -> InlineKeyboardMarkup:
    return inline_keyboard([
        (texts.CONFIRM_BOOKING, "confirm"),
        (texts.EDIT_NAME, "edit_name"),
        (texts.EDIT_PHONE, "edit_phone"),
    ])


def reschedule_confirm_keyboard() -> InlineKeyboardMarkup:
    """SB-01: подтверждение переноса или возврат к выбору времени."""
    return inline_keyboard([
        (texts.RESCHEDULE_CONFIRM_BUTTON, "reschedule_confirm"),
        (texts.BACK, "reschedule_back"),
    ])


def back_to_confirm_keyboard() -> InlineKeyboardMarkup:
    return inline_keyboard([(texts.BACK, "confirm_back")])


def phone_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="Поделиться контактом", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def reinvite_fallback(booking_id: int) -> InlineKeyboardMarkup:
    return inline_keyboard([
        ("Другая дата", f"reinvite:{booking_id}"),
        ("Больше не напоминать", f"optout:{booking_id}"),
    ])


def reinvite_keyboard(booking_id: int) -> InlineKeyboardMarkup:
    if not config.WEBAPP_PUBLIC_URL:
        return reinvite_fallback(booking_id)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📅 Выбрать время",
            web_app=WebAppInfo(url=f"{config.WEBAPP_PUBLIC_URL}/app?invite={booking_id}"),
        )],
        [InlineKeyboardButton(text="Больше не напоминать", callback_data=f"optout:{booking_id}")],
    ])


def start_webapp_keyboard() -> InlineKeyboardMarkup | None:
    if not config.WEBAPP_PUBLIC_URL:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="📅 Записаться",
            web_app=WebAppInfo(url=f"{config.WEBAPP_PUBLIC_URL}/app"),
        )
    ]])
