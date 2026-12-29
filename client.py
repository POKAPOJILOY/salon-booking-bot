import logging
import re
from datetime import date, datetime
from functools import wraps

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import config
import texts
from database import BOOKING_SERVICE_SELECT, SalonDB, SlotUnavailable, QuoteChanged, service_quote, client_day_allowed, LOCAL_TZ
from keyboards import (
    back_to_confirm_keyboard,
    booking_actions,
    booking_card_actions,
    client_bookings_keyboard,
    client_reply_menu,
    confirm_keyboard,
    dates_keyboard,
    inline_keyboard,
    next_step_keyboard,
    phone_keyboard,
    reschedule_confirm_keyboard,
    services_keyboard,
    start_webapp_keyboard,
    times_keyboard,
)
from notifications import notify_master
from day_widget import safe_refresh_open_day

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

CLIENT_MENU_LABELS = frozenset({texts.CLIENT_BOOK, texts.CLIENT_BOOKINGS})


# Как и в admin.py: outer-middleware прерывает FSM-диалог кнопкой меню в проде,
# декоратор menu_interruptible ниже — для прямых вызовов в юнит-тестах.
@router.message.outer_middleware()
async def client_menu_interrupt_middleware(handler, event, data):
    text = getattr(event, "text", None)
    if (
        text in CLIENT_MENU_LABELS
        and getattr(getattr(event, "chat", None), "type", None) == "private"
        and getattr(event, "from_user", None)
        and event.from_user.id != data.get("master_id")
    ):
        state = data.get("state")
        if state is not None and await state.get_state() is not None:
            await state.clear()
            data["raw_state"] = None  # фильтры состояний читают этот снапшот
    return await handler(event, data)


async def refresh_master_day(bot, db: SalonDB, master_id: int, booking) -> None:
    # Сбой обновления открытого дня не должен маскировать зафиксированное изменение.
    await safe_refresh_open_day(bot, db, master_id, texts.local_time(booking["start_at"]).date())


def menu_interruptible(handler):
    @wraps(handler)
    async def wrapper(message, state, *args, **kwargs):
        db = kwargs.get("db") or (args[0] if args and isinstance(args[0], SalonDB) else None)
        text = getattr(message, "text", None)
        if text in {texts.CLIENT_BOOK, texts.CLIENT_BOOKINGS} and db is not None and await state.get_state() is not None:
            await state.clear()
            if text == texts.CLIENT_BOOK:
                return await open_booking(message, state, db)
            return await my_bookings(message, db)
        return await handler(message, state, *args, **kwargs)
    return wrapper


class BookingStates(StatesGroup):
    service = State()
    day = State()
    time = State()
    name = State()
    phone = State()
    confirm = State()
    reschedule_confirm = State()


def valid_name(value: str) -> bool:
    value = value.strip()
    return 1 <= len(value) <= 80 and any(char.isalpha() for char in value) and all(
        char.isalpha() or char in " -" for char in value
    )


def valid_phone(value: str) -> bool:
    value = value.strip()
    # Привычные пробелы, скобки и дефисы; «+» только в начале; буквы запрещены.
    if not re.fullmatch(r"\+?[\d\s()\-]+", value):
        return False
    return 10 <= len(re.sub(r"\D", "", value)) <= 15


async def answer_or_edit(message, text: str, reply_markup, new_message: bool = False) -> None:
    if new_message:
        await message.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        return
    try:
        await message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except TelegramBadRequest:
        await message.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def show_services(message, state: FSMContext, db: SalonDB, edit: bool = False) -> None:
    keyboard = services_keyboard(db)
    if not keyboard.inline_keyboard:
        await state.clear()
        if isinstance(message, Message) and not edit:
            await message.answer(texts.NO_SERVICES)
        else:
            await answer_or_edit(message, texts.NO_SERVICES, None)
        return
    await state.set_state(BookingStates.service)
    if edit:
        await answer_or_edit(message, texts.CHOOSE_SERVICE, keyboard)
    else:
        await message.answer(texts.CHOOSE_SERVICE, reply_markup=keyboard)


async def open_booking(message, state: FSMContext, db: SalonDB, edit: bool = False) -> None:
    # Единый вход: при настроенном Mini App запись идёт только через него,
    # кнопочный диалог остаётся fallback без WEBAPP_PUBLIC_URL.
    webapp_keyboard = start_webapp_keyboard()
    if webapp_keyboard is None:
        await show_services(message, state, db, edit=edit)
        return
    await state.clear()
    if isinstance(message, Message):
        await message.answer(texts.BOOK_VIA_WEBAPP, reply_markup=webapp_keyboard)
    else:
        await answer_or_edit(message, texts.BOOK_VIA_WEBAPP, webapp_keyboard)


async def show_dates(message, state: FSMContext, db: SalonDB, new_message: bool = False) -> None:
    data = await state.get_data()
    duration_min, exclude_id = reschedule_grid(db, data)
    keyboard = dates_keyboard(
        db, data["service_id"], duration_min, exclude_id,
        allow_inactive_service=exclude_id is not None,
    )
    await state.set_state(BookingStates.day)
    if not keyboard.inline_keyboard:
        await answer_or_edit(message, texts.NO_DATES, services_keyboard(db), new_message)
        return
    await answer_or_edit(message, texts.CHOOSE_DATE, keyboard, new_message)


def reschedule_grid(db: SalonDB, data: dict) -> tuple[int | None, int | None]:
    """SB-11: сетка переноса — историческая длительность записи и исключение
    самой переносимой записи. Запись перечитывается из БД: статус и владелец
    не доверяются одной только FSM."""
    booking_id = data.get("reschedule_id")
    if not booking_id:
        return None, None
    booking = db.get_booking(booking_id)
    if (
        not booking
        or booking["status"] != "active"
        or booking["client_id"] != data.get("client_id")
    ):
        return None, None
    return booking["service_duration_min_snapshot"], booking["id"]


async def show_confirmation(message, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    service = db.get_service(data["service_id"])
    if not service or not service["is_active"]:
        await show_services(message, state, db)
        return
    await state.update_data(quote=service_quote(service))
    await state.set_state(BookingStates.confirm)
    text = f"{texts.CONFIRM}\n\n{texts.confirm_card(data, service)}"
    if isinstance(message, Message):
        await message.answer(text, reply_markup=confirm_keyboard(), parse_mode="HTML")
    else:
        await answer_or_edit(message, text, confirm_keyboard())


async def show_reschedule_confirmation(message, state: FSMContext, db: SalonDB, booking) -> None:
    """SB-01: экран «было/станет» перед окончательным переносом записи."""
    data = await state.get_data()
    await state.set_state(BookingStates.reschedule_confirm)
    text = (
        f"{texts.RESCHEDULE_CONFIRM}\n\n"
        f"{texts.reschedule_confirm_card(booking, data['start_at'])}"
    )
    await answer_or_edit(message, text, reschedule_confirm_keyboard())


async def show_booking_card(event, booking) -> None:
    """Отдельная карточка записи: компактный текст + действия."""
    text = texts.client_card(booking)
    markup = booking_card_actions(booking["id"])
    if isinstance(event, CallbackQuery) or hasattr(event, "message"):
        await answer_or_edit(event.message, text, markup)
        await event.answer()
    else:
        await event.answer(text, reply_markup=markup, parse_mode="HTML")


def owned_booking(db: SalonDB, booking_id: int, tg_id: int):
    """Запись только её владельца: чужие и устаревшие callback отклоняются."""
    booking = db.get_booking(booking_id)
    if not booking or booking["status"] != "active" or booking["tg_id"] != tg_id:
        return None
    return booking


@menu_interruptible
@router.message(CommandStart())
async def client_start(message: Message, state: FSMContext, db: SalonDB, master_id: int) -> None:
    if message.from_user.id == master_id:
        return
    await state.clear()
    await message.answer(
        f"{texts.WELCOME}\n\n{texts.CLIENT_MENU_HINT}\n{texts.CLIENT_PRIVACY_HINT}",
        reply_markup=client_reply_menu(),
    )
    webapp_keyboard = start_webapp_keyboard()
    if webapp_keyboard:
        await message.answer(texts.BOOK_VIA_WEBAPP, reply_markup=webapp_keyboard)


@router.message(Command("privacy"))
async def client_privacy(message: Message, state: FSMContext, master_id: int) -> None:
    if message.from_user.id == master_id:
        return
    if config.WEBAPP_PUBLIC_URL:
        url = f"{config.WEBAPP_PUBLIC_URL}/privacy"
        text = f"{texts.PRIVACY_TITLE}: {url}\n\n{texts.CLIENT_PRIVACY_HINT}"
    else:
        text = (
            f"{texts.PRIVACY_TITLE}.\n"
            "Бот хранит имя, телефон и историю записей только для записи и напоминаний; "
            "данные доступны мастеру, Telegram и его хостингу. Команда /delete_data удаляет "
            "связанные с вашим Telegram ID записи из рабочей базы. Ручные записи проверяет мастер отдельно; "
            "копии в бэкапах и Telegram могут сохраняться после удаления.\n"
            f"{texts.CLIENT_PRIVACY_HINT}"
        )
    await message.answer(text)


@router.message(Command("delete_data"))
async def client_delete_data_request(message: Message, state: FSMContext, master_id: int) -> None:
    if message.from_user.id == master_id:
        return
    keyboard = inline_keyboard([
        (texts.DELETE_DATA_YES, "client_delete_yes"),
        (texts.DELETE_DATA_NO, "client_delete_no"),
    ])
    await message.answer(texts.DELETE_DATA_QUESTION, reply_markup=keyboard)


@router.callback_query(F.data == "client_delete_yes")
async def client_delete_data_confirm(
    callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int
) -> None:
    # Активные записи только подтверждённого Telegram-профиля
    # исчезнут вместе с данными — мастер должен узнать об освободившихся слотах.
    active_bookings = db.active_bookings_for_deletion(callback.from_user.id)
    deleted = db.delete_client_data(callback.from_user.id)
    await state.clear()
    for booking in active_bookings:
        try:
            await notify_master(bot, master_id, booking, "Запись отменена (клиент удалил данные)")
        except Exception:
            logging.exception("Не удалось уведомить мастера об удалении данных клиента")
        await safe_refresh_open_day(
            bot, db, master_id, texts.local_time(booking["start_at"]).date()
        )
    try:
        await callback.message.edit_text(
            texts.DELETE_DATA_DONE if deleted else texts.DELETE_DATA_EMPTY
        )
    except TelegramBadRequest:
        await callback.message.answer(
            texts.DELETE_DATA_DONE if deleted else texts.DELETE_DATA_EMPTY
        )
    await callback.answer()


@router.callback_query(F.data == "client_delete_no")
async def client_delete_data_cancel(callback: CallbackQuery) -> None:
    try:
        await callback.message.edit_text(texts.DELETE_DATA_CANCELLED)
    except TelegramBadRequest:
        await callback.message.answer(texts.DELETE_DATA_CANCELLED)
    await callback.answer()


@menu_interruptible
@router.message(F.text == texts.CLIENT_BOOK)
async def start_booking_message(message: Message, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    await open_booking(message, state, db)


@router.callback_query(F.data == "book")
async def start_booking(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    await open_booking(callback.message, state, db, edit=True)
    await callback.answer()


@menu_interruptible
@router.message(F.text == texts.CLIENT_BOOKINGS)
@router.callback_query(F.data == "client_bookings")
async def my_bookings(event, db: SalonDB) -> None:
    message = event.message if isinstance(event, CallbackQuery) else event
    rows = db.conn.execute(
        f"""
        SELECT b.*, {BOOKING_SERVICE_SELECT},
               c.tg_id, c.name AS client_name, c.phone
        FROM bookings b
        JOIN clients c ON c.id = b.client_id
        WHERE b.master_id = ? AND c.tg_id = ? AND b.status = 'active'
        ORDER BY b.start_at
        """,
        (db.master_id, event.from_user.id),
    ).fetchall()
    if not rows:
        keyboard = inline_keyboard([(texts.CLIENT_BOOK, "book")])
        if isinstance(event, CallbackQuery):
            await message.edit_text(texts.CLIENT_NO_BOOKINGS, reply_markup=keyboard)
            await event.answer()
        else:
            await message.answer(texts.CLIENT_NO_BOOKINGS, reply_markup=keyboard)
        return
    text = texts.client_bookings_summary(len(rows))
    keyboard = client_bookings_keyboard(rows)
    if isinstance(event, CallbackQuery):
        await answer_or_edit(message, text, keyboard)
        await event.answer()
    else:
        await message.answer(text, reply_markup=keyboard, parse_mode="HTML")


@router.callback_query(F.data.startswith("cbooking:"))
async def open_client_booking(callback: CallbackQuery, db: SalonDB) -> None:
    booking = owned_booking(db, int(callback.data.split(":")[1]), callback.from_user.id)
    if not booking:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    await show_booking_card(callback, booking)


@router.callback_query(F.data.startswith("service:"))
async def choose_service(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    service_id = int(callback.data.split(":")[1])
    service = db.get_service(service_id)
    if not service or not service["is_active"]:
        await callback.answer("Услуга больше недоступна.", show_alert=True)
        return
    await state.update_data(service_id=service_id)
    await show_dates(callback.message, state, db)
    await callback.answer()


@router.callback_query(F.data == "dates")
async def back_to_dates(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id"):
        await state.clear()
        await show_services(callback.message, state, db)
        await callback.answer(texts.STALE_SCREEN)
        return
    await show_dates(callback.message, state, db)
    await callback.answer()


@router.callback_query(F.data.startswith("date:"))
async def choose_date(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id"):
        await state.clear()
        await show_services(callback.message, state, db)
        await callback.answer(texts.STALE_SCREEN)
        return
    day = date.fromisoformat(callback.data.split(":")[1])
    if not client_day_allowed(day):
        await callback.answer("Запись доступна только на ближайшие 21 день", show_alert=True)
        await show_dates(callback.message, state, db)
        return
    await state.update_data(day=day.isoformat())
    duration_min, exclude_id = reschedule_grid(db, data)
    keyboard = times_keyboard(
        db, data["service_id"], day, duration_min, exclude_id,
        allow_inactive_service=exclude_id is not None,
    )
    await state.set_state(BookingStates.time)
    if len(keyboard.inline_keyboard) == 1:
        await show_dates(callback.message, state, db)
        await callback.answer(texts.NO_TIMES, show_alert=True)
        return
    await callback.message.edit_text(
        f"{texts.format_day(day)}\n{texts.CHOOSE_TIME}", reply_markup=keyboard
    )
    await callback.answer()


@router.callback_query(F.data.startswith("time:"))
async def choose_time(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    start_at = datetime.fromisoformat(callback.data.split(":", 1)[1])
    data = await state.get_data()
    if not data.get("service_id"):
        await state.clear()
        await show_services(callback.message, state, db)
        await callback.answer(texts.STALE_SCREEN)
        return
    if start_at.tzinfo is None or not client_day_allowed(start_at.astimezone(LOCAL_TZ).date()):
        await callback.answer("Запись доступна только на ближайшие 21 день", show_alert=True)
        await show_dates(callback.message, state, db)
        return
    await state.update_data(start_at=start_at.isoformat())
    if data.get("reschedule_id"):
        # SB-01: перенос не выполняется сразу — сначала экран подтверждения.
        booking = owned_booking(db, data["reschedule_id"], callback.from_user.id)
        if not booking:
            await state.clear()
            await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
            return
        await show_reschedule_confirmation(callback.message, state, db, booking)
        await callback.answer()
        return
    if data.get("name") and data.get("phone"):
        await show_confirmation(callback.message, state, db)
    else:
        await state.set_state(BookingStates.name)
        await callback.message.edit_text(texts.ASK_NAME)
    await callback.answer()


@menu_interruptible
@router.message(BookingStates.name)
async def save_name(message: Message, state: FSMContext, db: SalonDB) -> None:
    name = (message.text or "").strip()
    if not valid_name(name):
        await message.answer(texts.INVALID_NAME)
        return
    data = await state.get_data()
    editing = bool(data.get("editing"))
    await state.update_data(name=name, editing=None)
    if editing:
        await show_confirmation(message, state, db)
        return
    await state.set_state(BookingStates.phone)
    await message.answer(texts.ASK_PHONE, reply_markup=phone_keyboard())


@menu_interruptible
@router.message(BookingStates.phone)
async def save_phone(message: Message, state: FSMContext, db: SalonDB) -> None:
    phone = message.contact.phone_number if message.contact else (message.text or "").strip()
    if not valid_phone(phone):
        await message.answer(texts.INVALID_PHONE, reply_markup=phone_keyboard())
        return
    await state.update_data(phone=phone, editing=None)
    # Reply-клавиатуру контакта всегда заменяем обычным меню клиента.
    await message.answer("Контакт сохранён.", reply_markup=client_reply_menu())
    await show_confirmation(message, state, db)


def confirmation_ready(data) -> bool:
    return all(data.get(key) for key in ("service_id", "start_at", "name", "phone"))


@router.callback_query(F.data == "edit_name", BookingStates.confirm)
async def edit_name(callback: CallbackQuery, state: FSMContext) -> None:
    if not confirmation_ready(await state.get_data()):
        await callback.answer(texts.STALE_SCREEN, show_alert=True)
        return
    await state.update_data(editing="name")
    await state.set_state(BookingStates.name)
    await callback.message.edit_text(texts.ASK_NAME, reply_markup=back_to_confirm_keyboard())
    await callback.answer()


@router.callback_query(F.data == "edit_phone", BookingStates.confirm)
async def edit_phone(callback: CallbackQuery, state: FSMContext) -> None:
    if not confirmation_ready(await state.get_data()):
        await callback.answer(texts.STALE_SCREEN, show_alert=True)
        return
    await state.update_data(editing="phone")
    await state.set_state(BookingStates.phone)
    await callback.message.edit_text(
        texts.ASK_PHONE, reply_markup=back_to_confirm_keyboard()
    )
    # Inline «Назад» и reply-кнопка контакта не умещаются в одно сообщение:
    # отдельное короткое сообщение несёт phone_keyboard (request_contact).
    await callback.message.answer(texts.ASK_PHONE_SHARE, reply_markup=phone_keyboard())
    await callback.answer()


@router.callback_query(F.data == "confirm_back")
async def confirm_back(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    """Возврат из редактирования без изменений: служебные данные FSM не трогаем."""
    if not confirmation_ready(await state.get_data()):
        await callback.answer(texts.STALE_SCREEN, show_alert=True)
        return
    was_phone = (await state.get_data()).get("editing") == "phone"
    await state.update_data(editing=None)
    if was_phone:
        # Убираем reply-клавиатуру отправки контакта с экрана.
        await callback.message.answer(texts.BACK_NO_CHANGES, reply_markup=client_reply_menu())
    await show_confirmation(callback.message, state, db)
    await callback.answer()


@router.callback_query(F.data == "confirm", BookingStates.confirm)
async def confirm_booking(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    data = await state.get_data()
    if not confirmation_ready(data):
        await state.clear()
        await show_services(callback.message, state, db)
        await callback.answer(texts.STALE_SCREEN)
        return
    if not isinstance(data.get("quote"), list):
        await callback.answer("Подтвердите актуальные условия записи ещё раз.", show_alert=True)
        await show_confirmation(callback.message, state, db)
        return
    start = datetime.fromisoformat(data["start_at"])
    if start.tzinfo is None or not client_day_allowed(start.astimezone(LOCAL_TZ).date()):
        await callback.answer("Запись доступна только на ближайшие 21 день", show_alert=True)
        await show_dates(callback.message, state, db)
        return
    # Клиент и бронь создаются одной транзакцией: при занятом слоте профиль не меняется.
    try:
        booking_id = db.create_client_with_booking(
            callback.from_user.id,
            data["name"],
            data["phone"],
            data["service_id"],
            start,
            source=data.get("source", "link"),
            reinvited_from_id=data.get("reinvited_from_id"), expected_quote=data["quote"],
        )
    except QuoteChanged as exc:
        await callback.answer(str(exc), show_alert=True)
        await show_confirmation(callback.message, state, db)
        return
    except (ValueError, SlotUnavailable):
        await callback.answer(texts.SLOT_TAKEN, show_alert=True)
        await show_dates(callback.message, state, db)
        return
    booking = db.get_booking(booking_id)
    await state.clear()
    text = f"{texts.done_text('запись создана')}\n\n{texts.client_card(booking)}"
    await callback.message.edit_text(
        text, reply_markup=booking_card_actions(booking_id), parse_mode="HTML"
    )
    await notify_master(bot, master_id, booking)
    await refresh_master_day(bot, db, master_id, booking)
    await callback.answer()


@router.callback_query(F.data.startswith("reschedule:"))
async def reschedule(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    booking_id = int(callback.data.split(":")[1])
    booking = owned_booking(db, booking_id, callback.from_user.id)
    if not booking:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    await state.set_data({
        "service_id": booking["service_id"],
        "reschedule_id": booking_id,
        "client_id": booking["client_id"],
        "name": booking["client_name"],
        "phone": booking["phone"],
        "source": booking["source"],
    })
    await show_dates(callback.message, state, db)
    await callback.answer()


@router.callback_query(F.data == "reschedule_confirm", BookingStates.reschedule_confirm)
async def confirm_reschedule(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    """SB-01: окончательный перенос — только после явного подтверждения."""
    data = await state.get_data()
    booking_id = data.get("reschedule_id")
    start_raw = data.get("start_at")
    if not booking_id or not start_raw:
        await state.clear()
        await callback.answer(texts.STALE_SCREEN, show_alert=True)
        return
    # Повторная проверка перед изменением: запись активна и принадлежит клиенту.
    booking = db.get_booking(booking_id)
    if not booking or booking["status"] != "active" or booking["tg_id"] != callback.from_user.id:
        await state.clear()
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    try:
        # Атомарная операция со встроенной проверкой доступности слота.
        start = datetime.fromisoformat(start_raw)
        if start.tzinfo is None or not client_day_allowed(start.astimezone(LOCAL_TZ).date()):
            raise SlotUnavailable("Перенос доступен только на ближайшие 21 день")
        new_id = db.reschedule_booking(booking_id, start)
    except SlotUnavailable:
        # Старая запись не изменилась: предлагаем актуальные даты заново.
        await state.update_data(start_at=None)
        await callback.answer(texts.SLOT_TAKEN, show_alert=True)
        await show_dates(callback.message, state, db)
        return
    except ValueError:
        await state.clear()
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    booking = db.get_booking(new_id)
    await state.clear()
    text = f"{texts.done_text('запись перенесена')}\n\n{texts.client_card(booking)}"
    await callback.message.edit_text(
        text, reply_markup=booking_card_actions(new_id), parse_mode="HTML"
    )
    await notify_master(bot, master_id, booking, "Запись перенесена")
    await refresh_master_day(bot, db, master_id, booking)
    await callback.answer()


@router.callback_query(F.data == "reschedule_back", BookingStates.reschedule_confirm)
async def reschedule_back(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    """SB-01: возврат к выбору времени без изменения записи и данных сценария."""
    data = await state.get_data()
    day = None
    if data.get("day"):
        try:
            day = date.fromisoformat(data["day"])
        except ValueError:
            day = None
    if not data.get("reschedule_id") or not data.get("service_id") or day is None:
        await show_dates(callback.message, state, db)
        await callback.answer()
        return
    duration_min, exclude_id = reschedule_grid(db, data)
    keyboard = times_keyboard(
        db, data["service_id"], day, duration_min, exclude_id,
        allow_inactive_service=exclude_id is not None,
    )
    if len(keyboard.inline_keyboard) == 1:  # только «← Другая дата»
        await show_dates(callback.message, state, db)
        await callback.answer(texts.NO_TIMES, show_alert=True)
        return
    await state.set_state(BookingStates.time)
    await callback.message.edit_text(
        f"{texts.format_day(day)}\n{texts.CHOOSE_TIME}", reply_markup=keyboard
    )
    await callback.answer()


@router.callback_query(F.data.in_({"reschedule_confirm", "reschedule_back"}))
async def reschedule_confirm_stale(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопки устаревшего экрана (диалог завершён или сброшен)."""
    await state.clear()
    await callback.answer(texts.STALE_SCREEN, show_alert=True)


@router.callback_query(F.data.startswith("cancel:"))
async def cancel_request(callback: CallbackQuery, db: SalonDB) -> None:
    booking_id = int(callback.data.split(":")[1])
    booking = owned_booking(db, booking_id, callback.from_user.id)
    if not booking:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    keyboard = inline_keyboard([
        ("Да, отменить", f"cancel_yes:{booking_id}"),
        (texts.CANCEL_NO, f"cancel_no:{booking_id}"),
    ])
    await callback.message.edit_text(
        f"{texts.CANCEL_QUESTION}\n\n{texts.client_card(booking)}",
        reply_markup=keyboard, parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cancel_no:"))
async def cancel_no(callback: CallbackQuery, db: SalonDB) -> None:
    booking = owned_booking(db, int(callback.data.split(":")[1]), callback.from_user.id)
    if not booking:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    await show_booking_card(callback, booking)


@router.callback_query(F.data.startswith("cancel_yes:"))
async def cancel_yes(callback: CallbackQuery, db: SalonDB, bot, master_id: int) -> None:
    booking_id = int(callback.data.split(":")[1])
    booking = db.get_booking(booking_id)
    if not booking or booking["tg_id"] != callback.from_user.id:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    try:
        booking = db.cancel_booking(booking_id)
    except ValueError:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    await callback.message.edit_text(
        texts.done_text("запись отменена"), reply_markup=next_step_keyboard("client")
    )
    await notify_master(bot, master_id, booking, "Запись отменена")
    await refresh_master_day(bot, db, master_id, booking)
    await callback.answer()


@router.callback_query(F.data.startswith("reinvite:"))
async def start_reinvite(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    old_id = int(callback.data.split(":")[1])
    old = db.get_booking(old_id)
    if not old or old["status"] != "done" or old["tg_id"] != callback.from_user.id:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    active = db.active_booking_for_client(old["client_id"])
    if active:
        booking = db.get_booking(active["id"])
        await callback.message.answer(
            texts.confirmation(booking), reply_markup=booking_actions(booking["id"])
        )
        await callback.answer()
        return
    await state.set_data({
        "service_id": old["service_id"],
        "client_id": old["client_id"],
        "name": old["client_name"],
        "phone": old["phone"],
        "source": "reinvite",
        "reinvited_from_id": old_id,
    })
    if not old["is_active"]:
        await show_services(callback.message, state, db)
    else:
        await show_dates(callback.message, state, db, new_message=True)
    await callback.answer()


@router.callback_query(F.data.startswith("optout:"))
async def opt_out(callback: CallbackQuery, db: SalonDB) -> None:
    booking = db.get_booking(int(callback.data.split(":")[1]))
    if not booking or booking["tg_id"] != callback.from_user.id:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    db.set_reinvite_opt_out(booking["client_id"])
    await callback.message.answer(
        texts.done_text("повторные приглашения отключены"),
        reply_markup=next_step_keyboard("client"),
    )
    await callback.answer()
