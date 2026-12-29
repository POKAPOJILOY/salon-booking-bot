import logging
import re
from datetime import date, datetime, time, timedelta
from functools import wraps
from html import escape as esc
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import BaseFilter, Command, CommandStart
from aiogram.methods import DeleteMessage
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, CopyTextButton, FSInputFile, InlineKeyboardButton,
    InlineKeyboardMarkup, Message, WebAppInfo,
)

import config
import texts
from client import valid_name, valid_phone
from database import (
    DURATION_MAX,
    DURATION_MIN,
    LOCAL_TZ,
    PRICE_MAX,
    PRICE_MIN,
    SERVICE_NAME_MAX,
    SalonDB,
    SlotUnavailable,
    utc_now,
)
from demo import cleanup_demo_data, create_busy_demo_day, ensure_demo_data_safe, run_client_demo, run_demo_scenario
from day_widget import refresh_open_day, safe_refresh_open_day, send_day_widget
from keyboards import inline_keyboard, master_reply_menu, next_step_keyboard, panel_keyboard
from views import (
    bookings_for_day,
    day_card,
    day_keyboard,
    free_slots_for_day,
    week_screen,
)

router = Router()


class MasterOnly(BaseFilter):
    async def __call__(self, event, master_id: int) -> bool:
        return bool(event.from_user and event.from_user.id == master_id)


router.message.filter(F.chat.type == "private", MasterOnly())
router.callback_query.filter(F.message.chat.type == "private", MasterOnly())

MENU_LABELS = frozenset({
    texts.MASTER_PANEL, texts.MASTER_TODAY, texts.MASTER_ADD,
    *texts.MASTER_MENU_ALIASES,
})


# Работает в проде: outer-middleware видит message ДО фильтров роутера, поэтому
# кнопка меню прерывает любой FSM-диалог. Декоратор menu_interruptible ниже
# оставлен для юнит-тестов, которые вызывают обработчики напрямую с db.
@router.message.outer_middleware()
async def menu_interrupt_middleware(handler, event, data):
    text = getattr(event, "text", None)
    if (
        text in MENU_LABELS
        and getattr(getattr(event, "chat", None), "type", None) == "private"
        and getattr(event, "from_user", None)
        and event.from_user.id == data.get("master_id")
    ):
        state = data.get("state")
        if state is not None and await state.get_state() is not None:
            await state.clear()
            # фильтры состояний читают снапшот raw_state — без сброса
            # FSM-обработчик всё равно перехватит кнопку меню
            data["raw_state"] = None
    return await handler(event, data)


# Подписи самых первых клавиатур (Stage 4) → канонические кнопки Stage 4.1.
LEGACY_LABELS = {
    "🎛 Панель мастера": texts.MASTER_PANEL,
    "📅 Сегодня": texts.MASTER_TODAY,
    "➕ Добавить запись": texts.MASTER_ADD,
}


async def dispatch_menu_action(message, state, db, bot=None, master_id=None):
    label = LEGACY_LABELS.get(message.text, message.text)
    actions = {
        texts.MASTER_PANEL: lambda: send_panel(message, db),
        texts.MASTER_TODAY: lambda: bookings(message, db, bot),
        texts.MASTER_BOOKINGS: lambda: bookings(message, db, bot),
        texts.MASTER_ADD: lambda: manual_start(message, db),
        texts.MASTER_BLOCK: lambda: block_start(message, state),
        texts.MASTER_SERVICES: lambda: services(message, db),
        texts.MASTER_SCHEDULE: lambda: schedule(message, db),
        texts.MASTER_SETTINGS: lambda: settings(message, state, db),
        texts.MASTER_LINK: lambda: my_link(message, bot, db),
        texts.MASTER_STATS: lambda: statistics(message, db),
        texts.MASTER_DEMO: lambda: demo(message, db, bot, master_id or db.master_id),
    }
    await actions[label]()


def menu_interruptible(handler):
    @wraps(handler)
    async def wrapper(message, state=None, *args, **kwargs):
        # state необязателен: aiogram передаёт его только сообщениям по сигнатуре,
        # а тот же декоратор стоит и на callback-обработчиках.
        db = kwargs.get("db") or (args[0] if args and isinstance(args[0], SalonDB) else None)
        text = getattr(message, "text", None)
        if (
            text in MENU_LABELS
            and db is not None
            and state is not None
            and await state.get_state() is not None
        ):
            await state.clear()
            return await dispatch_menu_action(
                message, state, db,
                bot=kwargs.get("bot"), master_id=kwargs.get("master_id"),
            )
        if state is None:
            return await handler(message, *args, **kwargs)
        return await handler(message, state, *args, **kwargs)
    return wrapper


class ManualStates(StatesGroup):
    name = State()
    phone = State()


class BlockStates(StatesGroup):
    day = State()
    interval = State()
    reason = State()


class ServiceStates(StatesGroup):
    name = State()
    price = State()
    duration = State()
    edit_name = State()
    edit_price = State()
    edit_duration = State()


class ScheduleStates(StatesGroup):
    hours = State()
    break_time = State()


class SettingStates(StatesGroup):
    value = State()


class DayPickStates(StatesGroup):
    day = State()


async def edit_callback_message(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    """Редактирует текущий экран: photo-сообщение — через caption, текстовое — через edit_text.

    Все экраны мастера рендерятся в HTML: динамические данные экранируются
    в конструкторах текстов (texts.esc и готовые карточки).
    """
    try:
        if getattr(callback.message, "photo", None):
            await callback.message.edit_caption(caption=text, reply_markup=reply_markup, parse_mode="HTML")
        else:
            await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "not modified" in str(exc).lower():
            return
        try:
            await callback.message.delete()
        except TelegramAPIError:
            pass
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def present(event, text: str, reply_markup=None) -> None:
    if isinstance(event, CallbackQuery) or hasattr(event, "message"):
        await edit_callback_message(event, text, reply_markup)
    else:
        await event.answer(text, reply_markup=reply_markup, parse_mode="HTML")


async def acknowledge(event, text: str | None = None, show_alert: bool = False) -> None:
    if isinstance(event, CallbackQuery):
        await event.answer(text, show_alert=show_alert)


async def stale_screen(event) -> None:
    """Нажата кнопка устаревшего экрана: данных FSM уже нет — ничего не делаем."""
    markup = inline_keyboard([(texts.BACK_TO_PANEL, "panel")])
    await present(event, texts.STALE_SCREEN, markup)
    await acknowledge(event)


def parse_day(value: str) -> date:
    value = value.strip()
    try:
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        return date.fromisoformat(value)


def parse_interval(value: str) -> tuple[str, str]:
    normalized = value.replace(" ", " ")
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*[-–—]\s*(\d{1,2}):(\d{2})\s*", normalized)
    if not match:
        raise ValueError("invalid interval")
    start = time(int(match.group(1)), int(match.group(2)))
    end = time(int(match.group(3)), int(match.group(4)))
    if start >= end:
        raise ValueError("invalid interval")
    return start.strftime("%H:%M"), end.strftime("%H:%M")


# ---------------------------------------------------------------- панель

_panel_messages: dict[int, int] = {}
BANNER_PATH = Path(__file__).resolve().parent / "assets" / "telegram-banner.png"
_banner_file_id: str | None = None


def panel_caption(db: SalonDB) -> str:
    """Подпись главного экрана — укладывается в лимит caption 1024 символа."""
    today = utc_now().astimezone(LOCAL_TZ).date()
    master = db.get_master()
    brand = esc(config.MASTER_DISPLAY_NAME or "Маникюр")
    lines = [f"<b>{brand}</b>"]
    if config.MASTER_TAGLINE:
        lines.append(esc(config.MASTER_TAGLINE))
    if master["demo_mode"]:
        lines.append("ДЕМО-режим")
    bookings = bookings_for_day(db, today)
    now = utc_now()
    lines.append(f"Сегодня · {texts.panel_summary(len(bookings), len(free_slots_for_day(db, today)))}")
    current = next(
        (row for row in bookings
         if texts.local_time(row["start_at"]) <= now < texts.local_time(row["end_at"])),
        None,
    )
    upcoming = next(
        (row for row in bookings if texts.local_time(row["start_at"]) > now),
        None,
    )
    if current:
        start = texts.local_time(current["start_at"])
        lines.append(f"Сейчас {start:%H:%M} · {esc(texts.short(current['client_name'], 20))}")
    if upcoming:
        start = texts.local_time(upcoming["start_at"])
        lines.append(f"Далее {start:%H:%M} · {esc(texts.short(upcoming['client_name'], 20))}")
    return "\n".join(lines)


# Обратная совместимость со старыми вызовами/тестами.
def panel_text(db: SalonDB) -> str:
    return panel_caption(db)


async def send_panel(message, db: SalonDB) -> None:
    """Панель по reply-кнопке: photo-сообщение с баннером; повторное открытие
    редактирует прошлое, старую текстовую панель заменяет один раз."""
    global _banner_file_id
    caption, markup = panel_caption(db), panel_keyboard()
    chat = getattr(message, "chat", None)
    chat_id = chat.id if chat is not None else message.from_user.id
    bot = getattr(message, "bot", None)
    last_id = _panel_messages.get(chat_id)
    if bot is not None and last_id is not None:
        try:
            await bot.edit_message_caption(
                chat_id=chat_id, message_id=last_id,
                caption=caption, reply_markup=markup, parse_mode="HTML",
            )
            return
        except TelegramBadRequest as exc:
            # «message is not modified» — успех: панель уже актуальна.
            if "not modified" in str(exc).lower():
                return
        except TelegramAPIError:
            pass
        # При временной ошибке редактирования старую панель не удаляем.
    source = _banner_file_id or FSInputFile(BANNER_PATH)
    sent = await message.answer_photo(
        photo=source, caption=caption, reply_markup=markup, parse_mode="HTML"
    )
    photos = getattr(sent, "photo", None)
    if photos:
        _banner_file_id = photos[-1].file_id
    new_id = getattr(sent, "message_id", None)
    if isinstance(new_id, int):
        _panel_messages[chat_id] = new_id


@menu_interruptible
@router.message(CommandStart())
@menu_interruptible
@router.message(Command("menu"))
@menu_interruptible
@router.message(F.text == "Меню")
async def admin_start(message: Message, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    db.update_master(username=message.from_user.username)
    # Reply-клавиатуру Telegram обновляет только новое сообщение с ней.
    await message.answer(texts.PANEL_REPLY_HINT, reply_markup=master_reply_menu())
    need_services, need_schedule = onboarding_needs(db)
    if need_services or need_schedule:
        # Мастер ещё не настроен: вместо панели — онбординг «Услуги → Расписание → Готово».
        step = "services" if need_services else "schedule"
        text, markup = onboarding_screen(db, step)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
        return
    await send_panel(message, db)


@menu_interruptible
@router.message(F.text.in_({texts.MASTER_PANEL, "🎛 Панель мастера"}))
async def admin_panel_button(message: Message, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    await send_panel(message, db)


@router.callback_query(F.data.in_({"panel", "admin_menu"}))
async def panel_back(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    await edit_callback_message(callback, panel_caption(db), panel_keyboard())
    await callback.answer()


# ---------------------------------------------------------------- онбординг (Stage 9.3)
# Шаги вычисляются из данных (услуги, расписание) — без флагов в БД: повторный
# /start и возврат из редакторов просто пересчитывают актуальный шаг.

def onboarding_needs(db: SalonDB) -> tuple[bool, bool]:
    """(нет активных услуг, нет рабочего расписания)."""
    has_services = bool(db.list_services())
    has_schedule = any(row["is_working"] for row in db.get_schedules())
    return not has_services, not has_schedule


def onboarding_screen(db: SalonDB, step: str) -> tuple[str, InlineKeyboardMarkup]:
    if step == "services":
        services = db.list_services(include_inactive=True)
        buttons = [(texts.ONBOARDING_ADD_SERVICE, "service_add")]
        if services:
            buttons.append((texts.ONBOARDING_OPEN_SERVICES, "admin_services"))
        buttons.append((texts.ONBOARDING_NEXT_SCHEDULE, "onboarding:schedule"))
        buttons.append((texts.BACK_TO_PANEL, "panel"))
        return texts.onboarding_services(services), inline_keyboard(buttons)
    working = [row["weekday"] for row in db.get_schedules() if row["is_working"]]
    buttons = [
        (texts.ONBOARDING_SETUP_SCHEDULE, "admin_schedule"),
        (texts.ONBOARDING_BACK_SERVICES, "onboarding:services"),
        (texts.ONBOARDING_NEXT, "onboarding"),
        (texts.BACK_TO_PANEL, "panel"),
    ]
    return texts.onboarding_schedule(working), inline_keyboard(buttons)


def onboarding_done_screen(db: SalonDB) -> tuple[str, InlineKeyboardMarkup]:
    services_count = len(db.list_services())
    working = [row["weekday"] for row in db.get_schedules() if row["is_working"]]
    keyboard = InlineKeyboardMarkup(inline_keyboard=[])
    keyboard.inline_keyboard.append([InlineKeyboardButton(
        text=texts.ONBOARDING_COPY_LINK, callback_data="admin_link"
    )])
    if config.WEBAPP_PUBLIC_URL:
        keyboard.inline_keyboard.append([InlineKeyboardButton(
            text=texts.ONBOARDING_OPEN_WEBAPP,
            web_app=WebAppInfo(url=f"{config.WEBAPP_PUBLIC_URL}/app"),
        )])
    keyboard.inline_keyboard.append([
        InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")
    ])
    return texts.onboarding_done(services_count, working), keyboard


@router.callback_query(F.data == "onboarding")
async def onboarding_auto(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    """Автопереход: первый незаполненный шаг, либо «Готово» при полной настройке."""
    await state.clear()
    need_services, need_schedule = onboarding_needs(db)
    if need_services or need_schedule:
        step = "services" if need_services else "schedule"
        text, markup = onboarding_screen(db, step)
    else:
        text, markup = onboarding_done_screen(db)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("onboarding:"))
async def onboarding_step(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    step = callback.data.split(":")[1]
    if step not in {"services", "schedule"}:
        await callback.answer()
        return
    text, markup = onboarding_screen(db, step)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


# ---------------------------------------------------------------- ссылка

@router.callback_query(F.data == "admin_link")
@menu_interruptible
@router.message(F.text == texts.MASTER_LINK)
async def my_link(event, bot, db: SalonDB) -> None:
    me = await bot.get_me()
    link = f"https://t.me/{me.username}"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Скопировать", copy_text=CopyTextButton(text=link))],
        [InlineKeyboardButton(text=texts.BACK, callback_data="admin_settings")],
        [InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")],
    ])
    await present(event, f"{texts.ADMIN_LINK}\n{link}", keyboard)
    await acknowledge(event)


# ---------------------------------------------------------------- записи

@router.callback_query(F.data.in_({"admin_bookings", "panel:bookings"}))
@menu_interruptible
@router.message(F.text.in_({texts.MASTER_BOOKINGS, texts.MASTER_TODAY, "📅 Сегодня"}))
async def bookings(event, db: SalonDB, bot) -> None:
    day = utc_now().astimezone(LOCAL_TZ).date()
    await show_day(event, db, day, bot)
    await acknowledge(event)


async def show_day(event, db: SalonDB, day: date, bot, page: int = 0) -> None:
    if not hasattr(event, "message"):
        await send_day_widget(bot, db, day, event.from_user.id)
        return
    if getattr(event.message, "widget", None):
        try:
            await send_day_widget(bot, db, day, event.from_user.id, fallback=False)
        except Exception:
            logging.exception("Не удалось отправить виджет дня при навигации")
            await present(event, day_card(db, day, page=page), day_keyboard(db, day, page=page))
        else:
            try:
                await bot(DeleteMessage(
                    chat_id=event.message.chat.id, message_id=event.message.message_id
                ))
            except Exception:
                pass
        return
    await present(event, day_card(db, day, page=page), day_keyboard(db, day, page=page))


@router.callback_query(F.data.startswith("admin_day:"))
@router.callback_query(F.data.startswith("admin_pick_day:"))
async def day_navigation(callback: CallbackQuery, db: SalonDB, bot) -> None:
    parts = callback.data.split(":")
    day = date.fromisoformat(parts[1])
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    await show_day(callback, db, day, bot, page=page)
    await callback.answer()


@router.callback_query(F.data == "admin_day_pick")
async def day_pick(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(DayPickStates.day)
    today = utc_now().astimezone(LOCAL_TZ).date()
    buttons = []
    for offset in range(7):
        day = today + timedelta(days=offset)
        buttons.append((texts.format_day(day), f"admin_pick_day:{day.isoformat()}"))
    calendar_kb = inline_keyboard(buttons, columns=3)
    calendar_kb.inline_keyboard.append([
        InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")
    ])
    await edit_callback_message(callback, texts.ADMIN_BLOCK_DATE, calendar_kb)
    await callback.answer()


@menu_interruptible
@router.message(DayPickStates.day)
async def day_picked(message: Message, state: FSMContext, db: SalonDB, bot) -> None:
    try:
        day = parse_day(message.text or "")
    except ValueError:
        await message.answer(texts.ADMIN_INVALID_DATE)
        return
    await state.clear()
    await show_day(message, db, day, bot)


def booking_card_screen(booking) -> tuple[str, InlineKeyboardMarkup]:
    day = texts.local_time(booking["start_at"]).date()
    keyboard = inline_keyboard([
        ("Перенести", f"admin_reschedule:{booking['id']}"),
        ("Отменить", f"admin_cancel:{booking['id']}"),
        (texts.BACK, f"admin_day:{day.isoformat()}"),
        (texts.BACK_TO_PANEL, "panel"),
    ], columns=2)
    return texts.admin_booking_card(booking), keyboard


def cancel_confirm_screen(booking) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = inline_keyboard([
        ("Да, отменить", f"admin_cancel_yes:{booking['id']}"),
        (texts.CANCEL_KEEP, f"admin_cancel_no:{texts.local_time(booking['start_at']).date().isoformat()}"),
    ])
    question = texts.CANCEL_CONFIRM_ADMIN.format(
        client=esc(booking["client_name"]), slot=texts.format_slot(booking["start_at"])
    )
    return question, keyboard


def conflicts_resolved_screen() -> tuple[str, InlineKeyboardMarkup]:
    return texts.SCHEDULE_CONFLICTS_RESOLVED, inline_keyboard([
        (texts.SCHEDULE_RETRY, "sched_retry"),
        (texts.BACK_TO_WEEK, "panel:schedule"),
    ])


@router.callback_query(F.data.startswith("admin_booking:"))
async def admin_booking_card(callback: CallbackQuery, db: SalonDB) -> None:
    booking = db.get_booking(int(callback.data.split(":")[1]))
    if not booking or booking["status"] != "active":
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    text, markup = booking_card_screen(booking)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_cancel:"))
async def admin_cancel(callback: CallbackQuery, db: SalonDB) -> None:
    booking = db.get_booking(int(callback.data.split(":")[1]))
    if not booking or booking["status"] != "active":
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    question, keyboard = cancel_confirm_screen(booking)
    await edit_callback_message(callback, question, keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_cancel_no:"))
async def admin_cancel_no(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot) -> None:
    # В сценарии конфликтов «Оставить запись» возвращает к списку конфликтов.
    if not await show_pending_conflicts(callback, db, state):
        await show_day(callback, db, date.fromisoformat(callback.data.split(":")[1]), bot)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_cancel_yes:"))
async def admin_cancel_yes(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    try:
        booking = db.cancel_booking(int(callback.data.split(":")[1]))
    except ValueError:
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    notify_failed = False
    if booking["tg_id"]:
        try:
            await bot.send_message(booking["tg_id"], texts.ADMIN_CLIENT_CANCELLED)
        except TelegramAPIError:
            notify_failed = True
            logging.exception("Не удалось уведомить клиента об отмене")
    day = texts.local_time(booking["start_at"]).date()
    shown = await show_pending_conflicts(callback, db, state)
    if not shown:
        local = texts.local_time(booking["start_at"])
        slot = f"{texts.format_day_short(local.date())} · {local:%H:%M}"
        action = f"запись отменена: {esc(texts.short(booking['client_name'], 30))}, {slot}"
        text = texts.done_text(action)
        if notify_failed:
            text += f"\n{texts.NOTIFY_FAILED}"
        await edit_callback_message(
            callback,
            text,
            inline_keyboard([
                (texts.BACK, f"admin_day:{day.isoformat()}"),
                (texts.BACK_TO_PANEL, "panel"),
            ]),
        )
    await safe_refresh_open_day(bot, db, master_id, day)
    if shown and notify_failed:
        await callback.answer(texts.NOTIFY_FAILED_ALERT, show_alert=True)
    else:
        await callback.answer("Готово: запись отменена" if shown else None)


@router.callback_query(F.data.startswith("admin_reschedule:"))
async def admin_reschedule(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    booking = db.get_booking(int(callback.data.split(":")[1]))
    if not booking or booking["status"] != "active":
        await callback.answer(texts.BOOKING_NOT_FOUND, show_alert=True)
        return
    buttons = [
        (texts.format_day_short(day), f"admin_reschedule_date:{day.isoformat()}")
        for day in db.available_dates(
            booking["service_id"],
            duration_min=booking["service_duration_min_snapshot"],
            exclude_booking_id=booking["id"],
            allow_inactive_service=True,
        )
    ]
    if not buttons:
        await edit_callback_message(callback, texts.NO_FREE_DATES, inline_keyboard([
            ("К записи", f"admin_booking:{booking['id']}"),
            (texts.BACK_TO_PANEL, "panel"),
        ]))
        await callback.answer()
        return
    await state.update_data(reschedule_id=booking["id"], service_id=booking["service_id"])
    await edit_callback_message(callback, texts.CHOOSE_DATE, inline_keyboard(buttons, columns=3))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_reschedule_date:"))
async def admin_reschedule_date(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id") or not data.get("reschedule_id"):
        await stale_screen(callback)
        return
    # Сетка по исторической длительности записи; запись перечитывается из БД.
    old = db.get_booking(data["reschedule_id"])
    if not old or old["status"] != "active":
        await stale_screen(callback)
        return
    day = date.fromisoformat(callback.data.split(":")[1])
    buttons = [
        (f"{texts.local_time(slot.isoformat()):%H:%M}", f"admin_reschedule_time:{slot.isoformat()}")
        for slot in db.available_slots(
            data["service_id"], day,
            duration_min=old["service_duration_min_snapshot"],
            exclude_booking_id=old["id"],
            allow_inactive_service=True,
        )
    ]
    if not buttons:
        await edit_callback_message(callback, texts.NO_FREE_TIME, inline_keyboard([
            ("Другая дата", f"admin_reschedule:{data['reschedule_id']}"),
            ("К записи", f"admin_booking:{data['reschedule_id']}"),
        ]))
        await callback.answer()
        return
    await edit_callback_message(callback, texts.CHOOSE_TIME, inline_keyboard(buttons, columns=4))
    await callback.answer()


@router.callback_query(F.data.startswith("admin_reschedule_time:"))
async def admin_reschedule_time(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    data = await state.get_data()
    if not data.get("reschedule_id"):
        await stale_screen(callback)
        return
    old = db.get_booking(data["reschedule_id"])
    if not old or old["status"] != "active":
        await stale_screen(callback)
        return
    try:
        new_id = db.reschedule_booking(old["id"], datetime.fromisoformat(callback.data.split(":", 1)[1]))
    except (ValueError, SlotUnavailable):
        await callback.answer(texts.SLOT_TAKEN, show_alert=True)
        return
    booking = db.get_booking(new_id)
    await state.update_data(reschedule_id=None, service_id=None)
    notify_failed = False
    if booking["tg_id"]:
        try:
            await bot.send_message(booking["tg_id"], texts.confirmation(booking))
        except TelegramAPIError:
            notify_failed = True
            logging.exception("Не удалось уведомить клиента о переносе")
    shown = await show_pending_conflicts(callback, db, state)
    if not shown:
        local = texts.local_time(booking["start_at"])
        slot = f"{texts.format_day_short(local.date())}, {local:%H:%M}"
        text = texts.done_text(f"запись перенесена на {slot}")
        if notify_failed:
            text += f"\n{texts.NOTIFY_FAILED}"
        await edit_callback_message(callback, text, next_step_keyboard("schedule"))
    await safe_refresh_open_day(bot, db, master_id, texts.local_time(old["start_at"]).date())
    await safe_refresh_open_day(bot, db, master_id, texts.local_time(booking["start_at"]).date())
    if shown and notify_failed:
        await callback.answer(texts.NOTIFY_FAILED_ALERT, show_alert=True)
    else:
        await callback.answer("Готово: запись перенесена" if shown else None)


# -------------------------------------------------------- ручная запись

def manual_services_screen(db: SalonDB) -> tuple[str, InlineKeyboardMarkup]:
    buttons = [
        (f"{texts.short(row['name'], 11)} · {row['duration_min']} мин", f"manual_service:{row['id']}")
        for row in db.list_services()
    ]
    buttons.append((texts.BACK_TO_PANEL, "panel"))
    return f"<b>{texts.MANUAL_TITLE}</b>\n{texts.CHOOSE_SERVICE}", inline_keyboard(buttons)


async def manual_show_services(event, db: SalonDB) -> None:
    text, markup = manual_services_screen(db)
    await present(event, text, markup)


async def manual_show_dates(event, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id"):
        await stale_screen(event)
        return
    buttons = [
        (texts.format_day_short(day), f"manual_date:{day.isoformat()}")
        for day in db.available_dates(data["service_id"])
    ]
    buttons.append((texts.BACK, "manual_back:services"))
    buttons.append((texts.CANCEL_ACTION, "manual_cancel"))
    hint = texts.CHOOSE_DATE if len(buttons) > 2 else texts.MANUAL_NO_DATES
    await present(
        event,
        f"<b>{texts.MANUAL_TITLE}</b>\n{hint}",
        inline_keyboard(buttons, columns=3),
    )


async def manual_show_times(event, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id") or not data.get("day"):
        await stale_screen(event)
        return
    day = date.fromisoformat(data["day"])
    buttons = [
        (f"{texts.local_time(slot.isoformat()):%H:%M}", f"manual_time:{slot.isoformat()}")
        for slot in db.available_slots(data["service_id"], day)
    ]
    buttons.append((texts.BACK, "manual_back:dates"))
    buttons.append((texts.CANCEL_ACTION, "manual_cancel"))
    hint = texts.CHOOSE_TIME if len(buttons) > 2 else texts.NO_FREE_TIME
    await present(
        event,
        f"<b>{texts.MANUAL_TITLE}</b>\n{texts.format_day(day)}\n{hint}",
        inline_keyboard(buttons, columns=4),
    )


@router.callback_query(F.data.in_({"admin_manual", "panel:manual"}))
@menu_interruptible
@router.message(F.text.in_({texts.MASTER_ADD, "➕ Добавить запись"}))
async def manual_start(event, db: SalonDB) -> None:
    await manual_show_services(event, db)
    await acknowledge(event)


@router.callback_query(F.data.startswith("manual_back:"))
async def manual_back(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    target = callback.data.split(":")[1]
    if target == "services":
        await manual_show_services(callback, db)
    elif target == "dates":
        await manual_show_dates(callback, state, db)
    elif target == "times":
        await manual_show_times(callback, state, db)
    elif target == "phone":
        data = await state.get_data()
        if not data.get("service_id"):
            await stale_screen(callback)
            return
        await state.set_state(ManualStates.phone)
        await edit_callback_message(
            callback,
            f"<b>{texts.MANUAL_TITLE}</b>\n{texts.ADMIN_MANUAL_PHONE}",
            inline_keyboard([(texts.BACK, "manual_back:times"), (texts.CANCEL_ACTION, "manual_cancel")]),
        )
    await callback.answer()


@router.callback_query(F.data == "manual_cancel")
async def manual_cancel(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    await edit_callback_message(callback, panel_caption(db), panel_keyboard())
    await callback.answer()


@router.callback_query(F.data.startswith("manual_service:"))
async def manual_service(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    service_id = int(callback.data.split(":")[1])
    await state.update_data(service_id=service_id)
    await manual_show_dates(callback, state, db)
    await callback.answer()


@router.callback_query(F.data.startswith("manual_date:"))
async def manual_date(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    if not data.get("service_id"):
        await stale_screen(callback)
        return
    day = date.fromisoformat(callback.data.split(":")[1])
    await state.update_data(day=day.isoformat())
    await manual_show_times(callback, state, db)
    await callback.answer()


@router.callback_query(F.data.startswith("manual_time:"))
async def manual_time(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if not data.get("service_id"):
        await stale_screen(callback)
        return
    await state.update_data(start_at=callback.data.split(":", 1)[1])
    await state.set_state(ManualStates.name)
    await edit_callback_message(
        callback,
        f"<b>{texts.MANUAL_TITLE}</b>\n{texts.ADMIN_MANUAL_NAME}",
        inline_keyboard([(texts.BACK, "manual_back:times"), (texts.CANCEL_ACTION, "manual_cancel")]),
    )
    await callback.answer()


@menu_interruptible
@router.message(ManualStates.name)
async def manual_name(message: Message, state: FSMContext) -> None:
    if not valid_name(message.text or ""):
        await message.answer(texts.INVALID_NAME)
        return
    await state.update_data(name=message.text.strip())
    await state.set_state(ManualStates.phone)
    await message.answer(
        f"{texts.MANUAL_TITLE}\n{texts.ADMIN_MANUAL_PHONE}",
        reply_markup=inline_keyboard([(texts.BACK, "manual_back:times"), (texts.CANCEL_ACTION, "manual_cancel")]),
    )


@menu_interruptible
@router.message(ManualStates.phone)
async def manual_phone(message: Message, state: FSMContext, db: SalonDB) -> None:
    if not valid_phone(message.text or ""):
        await message.answer(texts.INVALID_PHONE)
        return
    data = await state.get_data()
    if not data.get("service_id") or not data.get("start_at"):
        await stale_screen(message)
        await state.clear()
        return
    await state.update_data(phone=message.text.strip())
    service = db.get_service(data["service_id"])
    local = datetime.fromisoformat(data["start_at"]).astimezone(LOCAL_TZ)
    card = (
        f"{data['name'].strip()} · {message.text.strip()}\n"
        f"{service['name']} · {texts.money(service['price'])}\n"
        f"{texts.format_day(local.date())} в {local:%H:%M}"
    )
    await message.answer(
        f"{texts.MANUAL_TITLE}\n{texts.ADMIN_MANUAL_CONFIRM}:\n\n{card}",
        reply_markup=inline_keyboard([
            ("Подтвердить", "manual_confirm"),
            (texts.BACK, "manual_back:phone"),
            (texts.CANCEL_ACTION, "manual_cancel"),
        ]),
    )


@router.callback_query(F.data == "manual_confirm")
async def manual_confirm(callback: CallbackQuery, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    data = await state.get_data()
    if not all(data.get(key) for key in ("service_id", "start_at", "name", "phone")):
        await stale_screen(callback)
        return
    try:
        booking_id = db.create_client_with_booking(
            None, data["name"], data["phone"],
            data["service_id"], datetime.fromisoformat(data["start_at"]),
            source="manual",
        )
    except SlotUnavailable:
        await callback.answer(texts.SLOT_TAKEN, show_alert=True)
        await manual_show_times(callback, state, db)
        return
    except ValueError:
        await callback.answer(texts.SLOT_TAKEN, show_alert=True)
        return
    await state.clear()
    booking = db.get_booking(booking_id)
    day = texts.local_time(booking["start_at"]).date()
    await edit_callback_message(
        callback,
        f"<b>{texts.ADMIN_MANUAL_CREATED}</b>\n\n{texts.admin_booking_card(booking)}",
        inline_keyboard([
            (texts.BACK, f"admin_day:{day.isoformat()}"),
            (texts.BACK_TO_PANEL, "panel"),
        ]),
    )
    await safe_refresh_open_day(bot, db, master_id, day)
    await callback.answer()


# ---------------------------------------------------------------- блоки

def block_menu_keyboard() -> InlineKeyboardMarkup:
    return inline_keyboard([
        (texts.BLOCK_NEW, "admin_block"),
        (texts.BACK_TO_PANEL, "panel"),
    ])


def block_cancel_keyboard(with_list: bool = False) -> InlineKeyboardMarkup:
    buttons = []
    if with_list:
        buttons.append((texts.BLOCKS_MY, "panel:blocks"))
    buttons.append((texts.BLOCK_CANCEL, "block_cancel"))
    return inline_keyboard(buttons)


LIST_PAGE_SIZE = 8


def blocks_screen(db: SalonDB, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    today = utc_now().astimezone(LOCAL_TZ).date()
    rows = db.list_blocks(from_date=today)
    pages = max(1, -(-len(rows) // LIST_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    chunk = rows[page * LIST_PAGE_SIZE:(page + 1) * LIST_PAGE_SIZE]
    text = f"<b>{texts.BLOCK_MENU_TITLE}</b>"
    if not rows:
        text += f"\n{texts.BLOCKS_EMPTY}"
    elif pages > 1:
        text += f"\nСтраница {page + 1} из {pages}"
    buttons = []
    for row in chunk:
        day = date.fromisoformat(row["date"])
        buttons.append([InlineKeyboardButton(
            text=f"{day.day} {texts.MONTHS[day.month - 1]} · {row['start_time']}–{row['end_time']}",
            callback_data=f"block_card:{row['id']}",
        )])
    if pages > 1:
        buttons.append([
            InlineKeyboardButton(text="‹", callback_data=f"blk_page:{max(0, page - 1)}"),
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data=f"blk_page:{page}"),
            InlineKeyboardButton(text="›", callback_data=f"blk_page:{min(pages - 1, page + 1)}"),
        ])
    buttons.append([InlineKeyboardButton(text=texts.BLOCK_NEW, callback_data="admin_block")])
    buttons.append([InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")])
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


def block_card_screen(block) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = inline_keyboard([
        ("Удалить", f"block_delete:{block['id']}"),
        (texts.BACK, "panel:blocks"),
    ])
    return texts.block_card(block), keyboard


@router.callback_query(F.data == "block_menu")
async def block_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit_callback_message(callback, texts.BLOCK_MENU_TITLE, block_menu_keyboard())
    await callback.answer()


@router.callback_query(F.data == "block_cancel")
async def block_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await edit_callback_message(callback, texts.BLOCK_MENU_TITLE, block_menu_keyboard())
    await callback.answer()


@router.callback_query(F.data.in_({"admin_blocks", "panel:blocks"}))
async def blocks_list(callback: CallbackQuery, db: SalonDB) -> None:
    text, markup = blocks_screen(db)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("blk_page:"))
async def blocks_page(callback: CallbackQuery, db: SalonDB) -> None:
    text, markup = blocks_screen(db, page=int(callback.data.split(":")[1]))
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("block_card:"))
async def block_card_open(callback: CallbackQuery, db: SalonDB) -> None:
    block = db.get_block(int(callback.data.split(":")[1]))
    if not block:
        await callback.answer(texts.BLOCK_NOT_FOUND, show_alert=True)
        return
    text, markup = block_card_screen(block)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("block_delete_yes:"))
async def block_delete_yes(callback: CallbackQuery, db: SalonDB, bot, master_id: int) -> None:
    try:
        block = db.delete_block(int(callback.data.split(":")[1]))
    except ValueError:
        await callback.answer(texts.BLOCK_NOT_FOUND, show_alert=True)
        return
    day = date.fromisoformat(block["date"])
    try:
        await refresh_open_day(bot, db, master_id, day)
    except Exception:
        logging.exception("Не удалось обновить открытый день после удаления блока")
    text, markup = blocks_screen(db)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("block_delete:"))
async def block_delete_confirm(callback: CallbackQuery, db: SalonDB) -> None:
    block = db.get_block(int(callback.data.split(":")[1]))
    if not block:
        await callback.answer(texts.BLOCK_NOT_FOUND, show_alert=True)
        return
    day = date.fromisoformat(block["date"])
    question = texts.BLOCK_DELETE_CONFIRM.format(
        interval=f"{block['start_time']}–{block['end_time']}",
        reason=texts.esc_short(block["reason"] or "Блок", 200),
        day=texts.format_day(day),
    )
    keyboard = inline_keyboard([
        ("Да, удалить", f"block_delete_yes:{block['id']}"),
        (texts.BACK, "panel:blocks"),
    ])
    await edit_callback_message(callback, question, keyboard)
    await callback.answer()


@router.callback_query(F.data == "admin_block")
@menu_interruptible
@router.message(F.text == texts.MASTER_BLOCK)
async def block_start(event, state: FSMContext) -> None:
    await state.set_state(BlockStates.day)
    await present(event, texts.ADMIN_BLOCK_DATE, block_cancel_keyboard(with_list=True))
    await acknowledge(event)


@menu_interruptible
@router.message(BlockStates.day)
async def block_day(message: Message, state: FSMContext) -> None:
    try:
        day = parse_day(message.text or "")
    except ValueError:
        await message.answer(texts.ADMIN_INVALID_DATE, reply_markup=block_cancel_keyboard())
        return
    await state.update_data(day=day.isoformat())
    await state.set_state(BlockStates.interval)
    await message.answer(texts.ADMIN_BLOCK_INTERVAL, reply_markup=block_cancel_keyboard())


@menu_interruptible
@router.message(BlockStates.interval)
async def block_interval(message: Message, state: FSMContext) -> None:
    try:
        start, end = parse_interval(message.text or "")
    except ValueError:
        await message.answer(texts.ADMIN_INVALID_INTERVAL, reply_markup=block_cancel_keyboard())
        return
    await state.update_data(start_time=start, end_time=end)
    await state.set_state(BlockStates.reason)
    await message.answer(texts.ADMIN_BLOCK_REASON, reply_markup=block_cancel_keyboard())


@menu_interruptible
@router.message(BlockStates.reason)
async def block_reason(message: Message, state: FSMContext, db: SalonDB, bot, master_id: int) -> None:
    data = await state.get_data()
    reason = (message.text or "").strip()
    if len(reason) > texts.BLOCK_REASON_MAX:
        await message.answer(texts.BLOCK_REASON_TOO_LONG, reply_markup=block_cancel_keyboard())
        return
    try:
        db.add_block(
            date.fromisoformat(data["day"]), data["start_time"], data["end_time"],
            None if reason.lower() in {"", "-", "нет"} else reason,
        )
    except ValueError as exc:
        # Конфликт с активной записью: интервал нужно выбрать заново.
        await state.set_state(BlockStates.interval)
        await message.answer(
            f"{exc}\n\n{texts.ADMIN_BLOCK_INTERVAL}", reply_markup=block_cancel_keyboard()
        )
        return
    await state.clear()
    text, markup = blocks_screen(db)
    await message.answer(text, reply_markup=markup)
    await safe_refresh_open_day(bot, db, master_id, date.fromisoformat(data["day"]))


# ---------------------------------------------------------------- услуги

# Предел подписи кнопки в Telegram; полное название всегда видно в карточке
# и на экране подтверждения удаления.
SERVICE_BUTTON_NAME_MAX = 60


def _service_id_from_callback(data: str) -> int | None:
    parts = (data or "").split(":")
    if len(parts) < 2:
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def services_screen(db: SalonDB, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    rows = db.list_services()  # только активные: отключённые и удалённые скрыты
    pages = max(1, -(-len(rows) // LIST_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    chunk = rows[page * LIST_PAGE_SIZE:(page + 1) * LIST_PAGE_SIZE]
    text = f"<b>Услуги</b>\nВыберите услугу, чтобы изменить."
    if db.get_master()["demo_mode"]:
        text = f"<b>Услуги</b> · ДЕМО\nВыберите услугу, чтобы изменить."
    if pages > 1:
        text += f"\nСтраница {page + 1} из {pages}"
    buttons = []
    for service in chunk:
        label = texts.short(service["name"], SERVICE_BUTTON_NAME_MAX)
        buttons.append((label, f"service_card:{service['id']}"))
    keyboard_rows: list[tuple[str, str]] = buttons
    keyboard = inline_keyboard(keyboard_rows)
    if pages > 1:
        keyboard.inline_keyboard.append([
            InlineKeyboardButton(text="‹", callback_data=f"svc_page:{max(0, page - 1)}"),
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data=f"svc_page:{page}"),
            InlineKeyboardButton(text="›", callback_data=f"svc_page:{min(pages - 1, page + 1)}"),
        ])
    keyboard.inline_keyboard.append([InlineKeyboardButton(text="Добавить услугу", callback_data="service_add")])
    keyboard.inline_keyboard.append([InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")])
    return text, keyboard


def service_card_screen(service) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = inline_keyboard([
        ("✏️ Название", f"service_edit:name:{service['id']}"),
        ("✏️ Цена", f"service_edit:price:{service['id']}"),
        ("✏️ Длительность", f"service_edit:duration_min:{service['id']}"),
        ("Удалить", f"service_delete:{service['id']}"),
        (texts.BACK, "panel:services"),
    ])
    return texts.service_card(service), keyboard


def service_delete_confirm_screen(service) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = inline_keyboard([
        (texts.SERVICE_DELETE_CONFIRM_YES, f"service_delete_confirm:{service['id']}"),
        (texts.SERVICE_DELETE_CANCEL, f"service_delete_cancel:{service['id']}"),
    ])
    return texts.service_delete_confirm(service), keyboard


@router.callback_query(F.data.in_({"admin_services", "panel:services"}))
@menu_interruptible
@router.message(F.text == texts.MASTER_SERVICES)
async def services(event, db: SalonDB) -> None:
    text, markup = services_screen(db)
    await present(event, text, markup)
    await acknowledge(event)


@router.callback_query(F.data.startswith("svc_page:"))
async def services_page(callback: CallbackQuery, db: SalonDB) -> None:
    try:
        page = int(callback.data.split(":")[1])
    except (ValueError, IndexError):
        page = 0
    text, markup = services_screen(db, page=page)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("service_card:"))
async def service_card_open(callback: CallbackQuery, db: SalonDB) -> None:
    service_id = _service_id_from_callback(callback.data)
    service = db.get_service(service_id) if service_id is not None else None
    if not service or not service["is_active"]:
        await stale_screen(callback)
        return
    text, markup = service_card_screen(service)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("service_toggle:"))
async def service_toggle(callback: CallbackQuery, db: SalonDB) -> None:
    """Совместимость со старыми callback: в новом интерфейсе кнопки нет.

    Прямого изменения активности здесь нет: False для активной услуги лишь
    открывает подтверждение удаления, True для удалённой ничего не восстанавливает.
    Фактически удаляет только service_delete_confirm.
    """
    try:
        _, service_id, active = callback.data.split(":")
        service_id_int = int(service_id)
    except (ValueError, AttributeError):
        await stale_screen(callback)
        return
    service = db.get_service(service_id_int)
    if not service:
        await stale_screen(callback)
        return
    if not service["is_active"]:
        text, markup = services_screen(db)
        await edit_callback_message(callback, text, markup)
        await callback.answer(texts.SERVICE_ALREADY_DELETED)
        return
    if active == "False":
        text, markup = service_delete_confirm_screen(service)
        await edit_callback_message(callback, text, markup)
        await callback.answer()
        return
    if active == "True":
        # Услуга уже активна: старое «Включить» ничего не меняет.
        text, markup = service_card_screen(service)
        await edit_callback_message(callback, text, markup)
        await callback.answer()
        return
    await stale_screen(callback)


@router.callback_query(F.data.startswith("service_delete:"))
async def service_delete(callback: CallbackQuery, db: SalonDB) -> None:
    """Старый callback удаления: только показывает подтверждение, ничего не меняет."""
    service_id = _service_id_from_callback(callback.data)
    service = db.get_service(service_id) if service_id is not None else None
    if not service or not service["is_active"]:
        text, markup = services_screen(db)
        await edit_callback_message(callback, text, markup)
        await callback.answer(texts.SERVICE_ALREADY_DELETED)
        return
    text, markup = service_delete_confirm_screen(service)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("service_delete_confirm:"))
async def service_delete_confirm(callback: CallbackQuery, db: SalonDB) -> None:
    """Подтверждение: мягкое удаление (is_active=False), строка и снимки сохраняются."""
    service_id = _service_id_from_callback(callback.data)
    service = db.get_service(service_id) if service_id is not None else None
    if not service or not service["is_active"]:
        text, markup = services_screen(db)
        await edit_callback_message(callback, text, markup)
        await callback.answer(texts.SERVICE_ALREADY_DELETED)
        return
    db.delete_service(service_id)
    text, markup = services_screen(db)
    await edit_callback_message(callback, text, markup)
    await callback.answer(texts.SERVICE_DELETED_TOAST)


@router.callback_query(F.data.startswith("service_delete_cancel:"))
async def service_delete_cancel(callback: CallbackQuery, db: SalonDB) -> None:
    service_id = _service_id_from_callback(callback.data)
    service = db.get_service(service_id) if service_id is not None else None
    if not service or not service["is_active"]:
        text, markup = services_screen(db)
        await edit_callback_message(callback, text, markup)
        await callback.answer()
        return
    text, markup = service_card_screen(service)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


# Редактирование услуги: отдельный короткий FSM для каждого поля.
SERVICE_EDIT_FIELDS = {"name", "price", "duration_min"}
SERVICE_EDIT_STATES = {
    "name": ServiceStates.edit_name,
    "price": ServiceStates.edit_price,
    "duration_min": ServiceStates.edit_duration,
}
SERVICE_EDIT_PROMPTS = {
    "name": texts.service_edit_name_prompt,
    "price": texts.service_edit_price_prompt,
    "duration_min": texts.service_edit_duration_prompt,
}


def _service_edit_cancel_keyboard(service_id: int) -> InlineKeyboardMarkup:
    return inline_keyboard([(texts.CANCEL_ACTION, f"service_edit_cancel:{service_id}")])


@router.callback_query(F.data.startswith("service_edit:"))
async def service_edit_start(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    _, field, service_id = callback.data.split(":")
    if field not in SERVICE_EDIT_FIELDS:
        await callback.answer()
        return
    try:
        service = db.get_service(int(service_id))
    except ValueError:
        service = None
    if not service or not service["is_active"]:
        await stale_screen(callback)
        return
    await state.set_data({"service_id": service["id"], "service_edit_field": field})
    await state.set_state(SERVICE_EDIT_STATES[field])
    await edit_callback_message(
        callback,
        SERVICE_EDIT_PROMPTS[field](service),
        _service_edit_cancel_keyboard(service["id"]),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("service_edit_cancel:"))
async def service_edit_cancel(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    """Отмена редактирования: чистый FSM и возврат в карточку той же услуги."""
    await state.clear()
    service_id = _service_id_from_callback(callback.data)
    service = db.get_service(service_id) if service_id is not None else None
    if not service or not service["is_active"]:
        text, markup = services_screen(db)
        await edit_callback_message(callback, text, markup)
        await callback.answer()
        return
    text, markup = service_card_screen(service)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


def _parse_service_name(raw: str) -> str:
    if not raw or len(raw) > SERVICE_NAME_MAX:
        raise ValueError("недопустимое название")
    return raw


def _parse_service_price(raw: str) -> int:
    price = int(raw)
    if not PRICE_MIN <= price <= PRICE_MAX:
        raise ValueError("недопустимая цена")
    return price


def _parse_service_duration(raw: str) -> int:
    duration = int(raw)
    if not DURATION_MIN <= duration <= DURATION_MAX:
        raise ValueError("недопустимая длительность")
    return duration


async def _service_edit_save(
    message: Message, state: FSMContext, db: SalonDB, field: str, parse
) -> None:
    """Общий шаг редактирования: валидация, сохранение одного поля,
    возврат в обновлённую карточку. При ошибке состояние не очищается."""
    data = await state.get_data()
    if data.get("service_edit_field") != field or not data.get("service_id"):
        # Неполное или чужое состояние: ничего не меняем.
        await state.clear()
        text, markup = services_screen(db)
        await message.answer(text, reply_markup=markup)
        return
    service = db.get_service(data["service_id"])
    if not service or not service["is_active"]:
        await state.clear()
        text, markup = services_screen(db)
        await message.answer(text, reply_markup=markup)
        return
    try:
        value = parse((message.text or "").strip())
    except ValueError:
        await message.answer(
            SERVICE_EDIT_PROMPTS[field](service),
            reply_markup=_service_edit_cancel_keyboard(service["id"]),
        )
        return
    db.update_service(service["id"], **{field: value})
    await state.clear()
    text, markup = service_card_screen(db.get_service(service["id"]))
    await message.answer(text, reply_markup=markup)


@menu_interruptible
@router.message(ServiceStates.edit_name)
async def service_edit_name(message: Message, state: FSMContext, db: SalonDB) -> None:
    await _service_edit_save(message, state, db, "name", _parse_service_name)


@menu_interruptible
@router.message(ServiceStates.edit_price)
async def service_edit_price(message: Message, state: FSMContext, db: SalonDB) -> None:
    await _service_edit_save(message, state, db, "price", _parse_service_price)


@menu_interruptible
@router.message(ServiceStates.edit_duration)
async def service_edit_duration(message: Message, state: FSMContext, db: SalonDB) -> None:
    await _service_edit_save(message, state, db, "duration_min", _parse_service_duration)


@router.callback_query(F.data == "service_add")
async def service_add(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(ServiceStates.name)
    await edit_callback_message(
        callback, texts.ADMIN_SERVICE_NAME,
        inline_keyboard([(texts.CANCEL_ACTION, "service_cancel")]),
    )
    await callback.answer()


@router.callback_query(F.data == "service_cancel")
async def service_cancel(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    await state.clear()
    text, markup = services_screen(db)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@menu_interruptible
@router.message(ServiceStates.name)
async def service_name(message: Message, state: FSMContext) -> None:
    name = (message.text or "").strip()
    if not name or len(name) > SERVICE_NAME_MAX:
        await message.answer(texts.ADMIN_SERVICE_NAME)
        return
    await state.update_data(name=name)
    await state.set_state(ServiceStates.price)
    await message.answer(texts.ADMIN_SERVICE_PRICE)


@menu_interruptible
@router.message(ServiceStates.price)
async def service_price(message: Message, state: FSMContext) -> None:
    try:
        price = int(message.text or "")
        if not PRICE_MIN <= price <= PRICE_MAX:
            raise ValueError
    except ValueError:
        await message.answer(texts.ADMIN_SERVICE_PRICE)
        return
    await state.update_data(price=price)
    await state.set_state(ServiceStates.duration)
    await message.answer(texts.ADMIN_SERVICE_DURATION)


@menu_interruptible
@router.message(ServiceStates.duration)
async def service_duration(message: Message, state: FSMContext, db: SalonDB) -> None:
    try:
        duration = int(message.text or "")
        if not DURATION_MIN <= duration <= DURATION_MAX:
            raise ValueError
    except ValueError:
        await message.answer(texts.ADMIN_SERVICE_DURATION)
        return
    data = await state.get_data()
    db.add_service(data["name"], data["price"], duration)
    await state.clear()
    text, markup = services_screen(db)
    await message.answer(text, reply_markup=markup)


# ---------------------------------------------------------------- расписание

HOUR_PRESETS = (("10:00–19:00", "10:00-19:00"), ("09:00–18:00", "09:00-18:00"), ("11:00–20:00", "11:00-20:00"))
BREAK_PRESETS = (("13:00–13:30", "13:00-13:30"), ("14:00–14:30", "14:00-14:30"))


def _schedule_row(db: SalonDB, weekday: int) -> dict:
    row = next((r for r in db.get_schedules() if r["weekday"] == weekday), None)
    if row is None:
        return {"working": False, "start": "10:00", "end": "19:00", "break_start": None, "break_end": None}
    return {
        "working": bool(row["is_working"]),
        "start": row["work_start"],
        "end": row["work_end"],
        "break_start": row["break_start"],
        "break_end": row["break_end"],
    }


def schedule_day_screen(db: SalonDB, weekday: int) -> tuple[str, InlineKeyboardMarkup]:
    row = _schedule_row(db, weekday)
    today = datetime.now(LOCAL_TZ).date()
    day = today - timedelta(days=today.weekday()) + timedelta(days=weekday)
    text = texts.schedule_day_title(
        texts.WEEKDAY_NAMES[weekday], day, row["working"], row["start"], row["end"],
        row["break_start"], row["break_end"],
    )
    buttons = []
    if row["working"]:
        buttons.append((texts.SCHEDULE_EDIT_HOURS, f"sched_hours:{weekday}"))
        buttons.append((texts.SCHEDULE_EDIT_BREAK, f"sched_break:{weekday}"))
        keyboard = inline_keyboard(buttons, columns=2)
        keyboard.inline_keyboard.append([InlineKeyboardButton(
            text=texts.SCHEDULE_MAKE_OFF, callback_data=f"sched_off:{weekday}"
        )])
    else:
        keyboard = inline_keyboard([(texts.SCHEDULE_MAKE_WORK, f"sched_work:{weekday}")])
    keyboard.inline_keyboard.append([InlineKeyboardButton(
        text=texts.BACK_TO_WEEK, callback_data="panel:schedule"
    )])
    return text, keyboard


async def save_schedule_or_conflicts(
    event, db: SalonDB, state: FSMContext,
    weekday: int, working: bool, start: str, end: str,
    break_start: str | None, break_end: str | None,
) -> bool:
    """Единая точка сохранения расписания: сначала конфликты с будущими записями."""
    try:
        conflicts = db.schedule_conflicts(weekday, working, start, end, break_start, break_end)
    except ValueError as exc:
        await present(event, str(exc), inline_keyboard([
            (texts.BACK, f"sched_day:{weekday}"),
            (texts.BACK_TO_WEEK, "panel:schedule"),
        ]))
        return False
    if conflicts:
        await state.update_data(pending_schedule={
            "weekday": weekday, "working": working, "start": start, "end": end,
            "break_start": break_start, "break_end": break_end,
        })
        text, markup = conflict_screen(conflicts)
        await present(event, text, markup)
        return False
    try:
        db.set_schedule(weekday, working, start, end, break_start, break_end)
    except ValueError as exc:
        await present(event, str(exc), inline_keyboard([
            (texts.BACK, f"sched_day:{weekday}"),
            (texts.BACK_TO_WEEK, "panel:schedule"),
        ]))
        return False
    await state.update_data(pending_schedule=None)
    return True


CONFLICT_PAGE_SIZE = 8  # записей на странице: caption фиксированной длины, список — кнопки


def conflict_pages(conflicts) -> list[list]:
    """Разбивка конфликтов на страницы по количеству (текст страницы компактный)."""
    chunks = [conflicts[i:i + CONFLICT_PAGE_SIZE]
              for i in range(0, len(conflicts), CONFLICT_PAGE_SIZE)]
    return chunks or [[]]


def conflict_screen(conflicts, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    """Экран конфликтов: одна запись — одна кнопка во всю ширину, пагинация."""
    chunks = conflict_pages(conflicts)
    pages = len(chunks)
    page = max(0, min(page, pages - 1))
    chunk = chunks[page]
    text = texts.schedule_conflict_text(chunk, total=len(conflicts), page=page, pages=pages)
    rows = []
    for booking in chunk:
        local = texts.local_time(booking["start_at"])
        label = f"{local:%d.%m · %H:%M} · {texts.short(booking['client_name'], 14)}"
        rows.append([InlineKeyboardButton(
            text=label, callback_data=f"conflict_card:{booking['id']}:{page}",
        )])
    if pages > 1:
        rows.append([
            InlineKeyboardButton(text="‹", callback_data=f"sched_conflicts:{max(0, page - 1)}"),
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data=f"sched_conflicts:{page}"),
            InlineKeyboardButton(text="›", callback_data=f"sched_conflicts:{min(pages - 1, page + 1)}"),
        ])
    # «Сохранить снова» появляется на экране «конфликты устранены».
    rows.append([InlineKeyboardButton(text=texts.BACK_TO_WEEK, callback_data="panel:schedule")])
    rows.append([InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def conflict_card_screen(booking, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    keyboard = inline_keyboard([
        ("Перенести", f"admin_reschedule:{booking['id']}"),
        ("Отменить запись", f"admin_cancel:{booking['id']}"),
        ("К конфликтам", f"sched_conflicts:{page}"),
    ])
    return texts.admin_booking_card(booking), keyboard


async def _pending_conflicts(db: SalonDB, state: FSMContext):
    """Актуальные конфликты из pending_schedule; None, если сценария нет."""
    data = await state.get_data()
    pending = data.get("pending_schedule")
    if not pending:
        return None
    return db.schedule_conflicts(
        pending["weekday"], pending["working"], pending["start"], pending["end"],
        pending["break_start"], pending["break_end"],
    )


@router.callback_query(F.data.startswith("sched_conflicts:"))
async def conflicts_page_open(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    page = int(callback.data.split(":")[1])
    conflicts = await _pending_conflicts(db, state)
    if conflicts is None:
        await stale_screen(callback)
        return
    if not conflicts:
        text, markup = conflicts_resolved_screen()
    else:
        text, markup = conflict_screen(conflicts, page)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("conflict_card:"))
async def conflict_card_open(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    _, booking_id, page = callback.data.split(":")
    booking = db.get_booking(int(booking_id))
    if not booking or booking["status"] != "active":
        # Запись уже устранена — вернуться к актуальному списку конфликтов.
        if not await show_pending_conflicts(callback, db, state):
            await stale_screen(callback)
        return
    text, markup = conflict_card_screen(booking, page=int(page))
    await edit_callback_message(callback, text, markup)
    await callback.answer()


async def show_pending_conflicts(event, db: SalonDB, state: FSMContext) -> bool:
    """После переноса/отмены записи показать актуальный экран конфликтов,
    если мастер был в сценарии сохранения расписания. True, если экран показан."""
    conflicts = await _pending_conflicts(db, state)
    if conflicts is None:
        return False
    if conflicts:
        text, markup = conflict_screen(conflicts)
    else:
        text, markup = conflicts_resolved_screen()
    await present(event, text, markup)
    return True


@router.callback_query(F.data.in_({"admin_schedule", "panel:schedule"}))
@menu_interruptible
@router.message(F.text == texts.MASTER_SCHEDULE)
async def schedule(event, db: SalonDB) -> None:
    await present(event, *week_screen(db))
    await acknowledge(event)


@router.callback_query(F.data.startswith("sched_day:"))
@router.callback_query(F.data.startswith("admin_edit_day:"))
async def schedule_day_open(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    weekday = int(callback.data.split(":")[1])
    await state.update_data(weekday=weekday)
    text, markup = schedule_day_screen(db, weekday)
    await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("sched_off:"))
async def schedule_make_off(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    weekday = int(callback.data.split(":")[1])
    row = _schedule_row(db, weekday)
    if await save_schedule_or_conflicts(
        callback, db, state, weekday, False, row["start"], row["end"], None, None
    ):
        text, markup = schedule_day_screen(db, weekday)
        await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("sched_work:"))
async def schedule_make_work(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    weekday = int(callback.data.split(":")[1])
    row = _schedule_row(db, weekday)
    if await save_schedule_or_conflicts(
        callback, db, state, weekday, True, row["start"], row["end"],
        row["break_start"], row["break_end"],
    ):
        text, markup = schedule_day_screen(db, weekday)
        await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("sched_hours:"))
async def schedule_hours_start(callback: CallbackQuery, state: FSMContext) -> None:
    weekday = int(callback.data.split(":")[1])
    await state.update_data(weekday=weekday)
    await state.set_state(ScheduleStates.hours)
    buttons = [(label, f"sched_set:{weekday}:{value}") for label, value in HOUR_PRESETS]
    buttons.append((texts.BACK, f"sched_day:{weekday}"))
    await edit_callback_message(callback, texts.SCHEDULE_HOURS_PROMPT, inline_keyboard(buttons))
    await callback.answer()


@router.callback_query(F.data.startswith("sched_set:"))
async def schedule_hours_preset(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    _, weekday, interval = callback.data.split(":", 2)
    start, end = interval.split("-")
    row = _schedule_row(db, int(weekday))
    if await save_schedule_or_conflicts(
        callback, db, state, int(weekday), True, start, end,
        row["break_start"], row["break_end"],
    ):
        await state.set_state(None)
        text, markup = schedule_day_screen(db, int(weekday))
        await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("sched_break:"))
async def schedule_break_start(callback: CallbackQuery, state: FSMContext) -> None:
    weekday = int(callback.data.split(":")[1])
    await state.update_data(weekday=weekday)
    await state.set_state(ScheduleStates.break_time)
    buttons = [(texts.SCHEDULE_NO_BREAK, f"sched_setbreak:{weekday}:none")]
    buttons += [(label, f"sched_setbreak:{weekday}:{value}") for label, value in BREAK_PRESETS]
    buttons.append((texts.BACK, f"sched_day:{weekday}"))
    await edit_callback_message(callback, texts.SCHEDULE_BREAK_PROMPT, inline_keyboard(buttons))
    await callback.answer()


@router.callback_query(F.data.startswith("sched_setbreak:"))
async def schedule_break_preset(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    _, weekday, value = callback.data.split(":", 2)
    row = _schedule_row(db, int(weekday))
    if value == "none":
        break_start, break_end = None, None
    else:
        break_start, break_end = value.split("-")
    if await save_schedule_or_conflicts(
        callback, db, state, int(weekday), True, row["start"], row["end"], break_start, break_end
    ):
        await state.set_state(None)
        text, markup = schedule_day_screen(db, int(weekday))
        await edit_callback_message(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data == "sched_retry")
async def schedule_retry(callback: CallbackQuery, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    pending = data.get("pending_schedule")
    if not pending:
        await stale_screen(callback)
        return
    saved = await save_schedule_or_conflicts(
        callback, db, state,
        pending["weekday"], pending["working"], pending["start"], pending["end"],
        pending["break_start"], pending["break_end"],
    )
    if saved:
        await state.update_data(pending_schedule=None)
        await state.set_state(None)
        await edit_callback_message(callback, *week_screen(db))
    await callback.answer()


@menu_interruptible
@router.message(ScheduleStates.hours)
async def schedule_hours(message: Message, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    weekday = data.get("weekday")
    if weekday is None:
        await stale_screen(message)
        await state.clear()
        return
    try:
        work_start, work_end = parse_interval(message.text or "")
    except ValueError:
        await message.answer(texts.ADMIN_INVALID_INTERVAL)
        return
    row = _schedule_row(db, weekday)
    saved = await save_schedule_or_conflicts(
        message, db, state, weekday, True, work_start, work_end,
        row["break_start"], row["break_end"],
    )
    if saved:
        await state.clear()
        text, markup = week_screen(db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")


@menu_interruptible
@router.message(ScheduleStates.break_time)
async def schedule_break(message: Message, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    weekday = data.get("weekday")
    if weekday is None:
        await stale_screen(message)
        await state.clear()
        return
    value = (message.text or "").strip()
    if value.lower() in {"нет", "-", ""}:
        break_start = break_end = None
    else:
        try:
            break_start, break_end = parse_interval(value)
        except ValueError:
            await message.answer(texts.ADMIN_INVALID_INTERVAL)
            return
    row = _schedule_row(db, weekday)
    if break_start and break_end:
        if break_start < row["start"] or break_end > row["end"]:
            await message.answer(
                texts.SCHEDULE_INVALID_BREAK_PLACE.format(start=row["start"], end=row["end"])
            )
            return
    saved = await save_schedule_or_conflicts(
        message, db, state, weekday, True, row["start"], row["end"], break_start, break_end
    )
    if saved:
        await state.clear()
        text, markup = week_screen(db)
        await message.answer(text, reply_markup=markup, parse_mode="HTML")


# ---------------------------------------------------------------- настройки

def settings_screen(db: SalonDB) -> tuple[str, InlineKeyboardMarkup]:
    master = db.get_master()
    days_word = texts.plural(master["reinvite_days"], "день", "дня", "дней")
    lines = [
        "<b>Настройки</b>",
        f"Повтор через {master['reinvite_days']} {days_word} · "
        f"Запись от {master['min_notice_hours']} ч · "
        f"Слот {master['slot_step_min']} мин",
    ]
    if master["demo_mode"]:
        lines.append("ДЕМО-режим включён")
    buttons = [
        ("Приглашение", "setting:reinvite_days"),
        ("Срок записи", "setting:min_notice_hours"),
        ("Шаг слотов", "setting:slot_step_min"),
        (texts.NEXT_STATS, "admin_stats"),
        (texts.NEXT_LINK, "admin_link"),
        ("Демо", "admin_demo"),
        (texts.BACK_TO_PANEL, "panel"),
    ]
    return "\n".join(lines), inline_keyboard(buttons, columns=2)


@router.callback_query(F.data.in_({"admin_settings", "panel:settings"}))
@menu_interruptible
@router.message(F.text == texts.MASTER_SETTINGS)
async def settings(event, state: FSMContext, db: SalonDB) -> None:
    # Возврат на экран настроек снимает режим ввода значения; данные других
    # сценариев (pending_schedule и т.п.) не трогаем — state.clear() нельзя.
    await state.set_state(None)
    await state.update_data(setting=None)
    text, markup = settings_screen(db)
    await present(event, text, markup)
    await acknowledge(event)


@router.callback_query(F.data == "demo_toggle")
async def demo_toggle(callback: CallbackQuery, db: SalonDB) -> None:
    enabled = not db.get_master()["demo_mode"]
    if enabled:
        try:
            require_demo_enabled(db)
        except SlotUnavailable as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        db.update_master(demo_mode=1)
    else:
        cleanup_demo_data(db)
    action = "демо-режим включён" if enabled else "демо-режим выключен, демо-данные удалены"
    await edit_callback_message(callback, texts.done_text(action), reply_markup=next_step_keyboard("settings"))
    await callback.answer()


@router.callback_query(F.data.startswith("setting:"))
async def setting_start(callback: CallbackQuery, state: FSMContext) -> None:
    key = callback.data.split(":")[1]
    if key not in {"reinvite_days", "min_notice_hours", "slot_step_min"}:
        await callback.answer()
        return
    await state.update_data(setting=key)
    await state.set_state(SettingStates.value)
    await edit_callback_message(
        callback, texts.ADMIN_SETTING_VALUE,
        inline_keyboard([(texts.BACK, "admin_settings")]),
    )
    await callback.answer()


@menu_interruptible
@router.message(SettingStates.value)
async def setting_value(message: Message, state: FSMContext, db: SalonDB) -> None:
    data = await state.get_data()
    limits = {"reinvite_days": (1, 365), "min_notice_hours": (0, 72), "slot_step_min": (5, 180)}
    try:
        value = int(message.text or "")
        low, high = limits[data["setting"]]
        if not low <= value <= high:
            raise ValueError
    except (ValueError, KeyError):
        await state.clear()
        await stale_screen(message)
        return
    db.update_master(**{data["setting"]: value})
    await state.clear()
    await message.answer(texts.done_text("настройка сохранена"), reply_markup=next_step_keyboard("settings"))


@router.callback_query(F.data == "admin_stats")
@menu_interruptible
@router.message(F.text == texts.MASTER_STATS)
async def statistics(event, db: SalonDB) -> None:
    await present(event, stats_text(db), inline_keyboard([
        (texts.BACK, "admin_settings"),
        (texts.BACK_TO_PANEL, "panel"),
    ]))
    await acknowledge(event)


def stats_text(db: SalonDB) -> str:
    stats = db.statistics()
    lines = ["<b>Статистика</b>"]
    sections = [("all", "За всё время")]
    if stats["all"] != stats["last30"]:
        sections.append(("last30", "За 30 дней"))
    for key, title in sections:
        row = stats[key]
        lines.extend([
            "",
            f"<b>{title}</b>",
            f"Через ссылку: {row['link']}",
            f"Вручную: {row['manual']}",
            f"Вернулись по приглашению: {row['reinvite']}",
            f"Отменено: {row['cancelled']}",
            f"Напоминаний отправлено: {row['reminders']}",
            f"Стоимость прошедших записей (оплата не подтверждена): {texts.money(row['revenue'])}",
        ])
    return "\n".join(lines)


# ---------------------------------------------------------------- демо

def require_demo_enabled(db: SalonDB) -> None:
    if not config.DEMO_ENABLED:
        raise SlotUnavailable("Демо доступно только на отдельном тестовом боте.")
    ensure_demo_data_safe(db)


@router.callback_query(F.data == "admin_demo")
@menu_interruptible
@router.message(F.text == texts.MASTER_DEMO)
async def demo(event, db: SalonDB, bot, master_id: int) -> None:
    keyboard = inline_keyboard([
        (texts.DEMO_FULL, "demo_full"),
        (texts.DEMO_BUSY, "demo_busy"),
        (texts.DEMO_CLIENT, "demo_client"),
        (texts.DEMO_DISABLE, "demo_disable"),
        (texts.BACK, "admin_settings"),
    ])
    await present(event, texts.DEMO_MENU, keyboard)
    await acknowledge(event)


@router.callback_query(F.data == "demo_full")
async def demo_full(callback: CallbackQuery, db: SalonDB, bot, master_id: int) -> None:
    try:
        require_demo_enabled(db)
        run_demo_scenario(bot, db, master_id)
    except SlotUnavailable as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    action = "полный прогон запущен: запись — 10 секунд, напоминание — 20, возврат — примерно 60"
    await edit_callback_message(callback, texts.done_text(action), next_step_keyboard("settings"))
    await callback.answer()


@router.callback_query(F.data == "demo_busy")
async def demo_busy(callback: CallbackQuery, db: SalonDB, bot, master_id: int) -> None:
    try:
        require_demo_enabled(db)
        day = create_busy_demo_day(db, master_id)
    except SlotUnavailable as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await send_day_widget(bot, db, day, master_id)
    await callback.message.answer(texts.done_text("перегруженный день показан"), reply_markup=next_step_keyboard("schedule"))
    await callback.answer()


@router.callback_query(F.data == "demo_client")
async def demo_client(callback: CallbackQuery, db: SalonDB, bot, master_id: int) -> None:
    try:
        require_demo_enabled(db)
        run_client_demo(bot, db, master_id)
    except SlotUnavailable as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await edit_callback_message(callback, texts.done_text("клиентский сценарий запущен"), next_step_keyboard("settings"))
    await callback.answer()


@router.callback_query(F.data == "demo_disable")
async def demo_disable(callback: CallbackQuery, db: SalonDB) -> None:
    cleanup_demo_data(db)
    await edit_callback_message(
        callback, texts.done_text("демо-режим выключен, демо-данные удалены"),
        next_step_keyboard("settings"),
    )
    await callback.answer()
