from datetime import date, datetime, timedelta
from html import escape as esc

import config
from database import LOCAL_TZ, local_time

WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
WEEKDAY_NAMES = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)

def short(value: str | None, limit: int) -> str:
    """Сокращение динамического значения ДО html.escape — разметка не разрывается."""
    value = value or ""
    return value if len(value) <= limit else value[: limit - 1] + "…"


def esc_short(value: str | None, limit: int) -> str:
    """Экранирование с ограничением длины РЕЗУЛЬТАТА: сокращение по исходной
    строке с учётом того, что «&» → «&amp;» и т.п. Сущности и теги не
    разрываются, готовый HTML не обрезается."""
    out: list[str] = []
    total = 0
    truncated = False
    for ch in value or "":
        piece = esc(ch)
        if total + len(piece) > limit - 1:  # запас под «…»
            truncated = True
            break
        out.append(piece)
        total += len(piece)
    if truncated:
        out.append("…")
    return "".join(out)


WELCOME = "Здравствуйте! Здесь можно выбрать удобное время для маникюра."
CLIENT_PRIVACY_HINT = "Политика конфиденциальности — /privacy. Удалить свои данные — /delete_data."
PRIVACY_TITLE = "Политика конфиденциальности"
DELETE_DATA_QUESTION = (
    "Удалить ваши данные из бота?\n\n"
    "Будут удалены данные и записи вашего Telegram-профиля в рабочей базе. "
    "Ручные записи, резервные копии и сообщения Telegram проверяются мастером отдельно."
)
DELETE_DATA_YES = "Да, удалить мои данные"
DELETE_DATA_NO = "Отмена"
DELETE_DATA_DONE = "Данные Telegram-профиля удалены из рабочей базы. Ручные записи и другие копии можно уточнить у мастера."
DELETE_DATA_CANCELLED = "Удаление отменено — данные на месте."
DELETE_DATA_EMPTY = "Данных вашего Telegram-профиля не найдено. Ручные записи можно уточнить у мастера."
CHOOSE_SERVICE = "Выберите услугу:"
CHOOSE_DATE = "Выберите дату:"
CHOOSE_TIME = "Выберите свободное время:"
NO_DATES = "В ближайшие 21 день свободного времени нет. Попробуйте выбрать другую услугу."
NO_TIMES = "На этот день свободного времени уже нет. Выберите другую дату."
ASK_NAME = "Как к вам обращаться? Введите имя."
ASK_PHONE = "Введите номер телефона или поделитесь контактом кнопкой ниже."
ASK_PHONE_SHARE = "Можно просто поделиться контактом кнопкой ниже."
BACK_NO_CHANGES = "Возврат без изменений."
INVALID_NAME = "Введите имя буквами, без цифр и специальных символов."
INVALID_PHONE = "Проверьте номер телефона: нужно от 10 до 15 цифр."
CONFIRM = "Проверьте детали записи и подтвердите:"
BOOKED = "Вы записаны!"
SLOT_TAKEN = "Это время только что заняли. Выберите другое свободное время."
BOOKING_NOT_FOUND = "Активная запись не найдена."
CANCEL_QUESTION = "Отменить эту запись? Время снова станет доступно другим клиентам."
CANCELLED = "Запись отменена. Время снова свободно."
RESCHEDULED = "Запись перенесена."
OPT_OUT = "Хорошо, больше не буду напоминать о следующем визите."
REMINDER_24 = "Напоминаем: ваш маникюр завтра. Если планы изменились, запись можно перенести или отменить."
REMINDER_24_TODAY = "Напоминаем: ваш маникюр сегодня. Если планы изменились, запись можно перенести или отменить."
REMINDER_24_SOON = "Напоминаем: у вас запись на маникюр. Если планы изменились, запись можно перенести или отменить."
REMINDER_1 = "Напоминаем: ваш маникюр начнётся через час."


def reminder24_text(booking) -> str:
    """Текст напоминания за 24 часа соответствует локальной дате визита:
    слово «завтра» — только для завтрашнего визита."""
    day = local_time(booking["start_at"]).date()
    today = datetime.now(LOCAL_TZ).date()
    if day == today:
        return REMINDER_24_TODAY
    if day == today + timedelta(days=1):
        return REMINDER_24
    return REMINDER_24_SOON
DEMO_STARTED = "ДЕМО запущено: через 10 секунд придёт новая запись, через 20 — напоминание, примерно через 60 — приглашение вернуться."


def format_day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}"


def format_day_short(day: date) -> str:
    """Компактный формат для кнопок дат: «Пт 18.12», без locale-зависимости."""
    return f"{WEEKDAYS[day.weekday()]} {day.day:02d}.{day.month:02d}"


def format_slot(value: str | datetime) -> str:
    local = local_time(value) if isinstance(value, str) else value.astimezone(LOCAL_TZ)
    return f"{format_day(local.date())} в {local:%H:%M}"


def client_contact_lines_html() -> list[str]:
    """Контакты мастера для HTML-карточек клиента (значения экранируются)."""
    lines = []
    if config.MASTER_ADDRESS:
        lines.append(f"Адрес: {esc(config.MASTER_ADDRESS)}")
    if config.MASTER_CONTACT:
        lines.append(f"Связь: {esc(config.MASTER_CONTACT)}")
    if config.MASTER_MAP_URL:
        lines.append(
            f'<a href="{esc(config.MASTER_MAP_URL, quote=True)}">Открыть карту</a>'
        )
    return lines


def client_card(booking) -> str:
    """Компактная карточка записи для клиента (HTML, динамика экранирована)."""
    start = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    lines = [
        f"<b>{esc_short(booking['service_name'], 60)}</b>",
        f"{format_day_short(start.date())} · {start:%H:%M}–{end:%H:%M}",
        f"Длительность: {booking['duration_min']} мин",
        f"{money(booking['price'])}",
    ]
    lines.extend(client_contact_lines_html())
    return "\n".join(lines)


def confirm_card(data, service) -> str:
    """Экран подтверждения: услуга, слот и контакты перед созданием записи."""
    start = local_time(data["start_at"])
    end = start + timedelta(minutes=service["duration_min"])
    return (
        f"<b>{esc_short(service['name'], 60)}</b>\n"
        f"{format_day_short(start.date())} · {start:%H:%M}–{end:%H:%M}\n"
        f"Длительность: {service['duration_min']} мин\n"
        f"{money(service['price'])}\n"
        f"Имя: {esc_short(data['name'], 60)}\n"
        f"Телефон: {esc_short(data['phone'], 30)}"
    )


RESCHEDULE_CONFIRM = "Подтвердите перенос записи:"
RESCHEDULE_CONFIRM_BUTTON = "Подтвердить перенос"


def reschedule_confirm_card(booking, new_start) -> str:
    """SB-01/SB-11: старый и новый слот; услуга и длительность — снимок записи."""
    old_start = local_time(booking["start_at"])
    old_end = local_time(booking["end_at"])
    new_local = local_time(new_start)
    new_end = new_local + timedelta(minutes=booking["duration_min"])
    return (
        f"<b>{esc_short(booking['service_name'], 60)}</b>\n"
        f"Было: {format_day_short(old_start.date())} · {old_start:%H:%M}–{old_end:%H:%M}\n"
        f"Станет: {format_day_short(new_local.date())} · {new_local:%H:%M}–{new_end:%H:%M}"
    )


def master_contact_lines() -> list[str]:
    """Необязательные контактные строки мастера для клиентских сообщений."""
    lines = []
    if config.MASTER_ADDRESS:
        lines.append(f"Адрес: {config.MASTER_ADDRESS}")
    if config.MASTER_MAP_URL:
        lines.append(f"Карта: {config.MASTER_MAP_URL}")
    if config.MASTER_CONTACT:
        lines.append(f"Связь с мастером: {config.MASTER_CONTACT}")
    return lines


def booking_card(booking) -> str:
    start = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    lines = [
        f"Услуга: {booking['service_name']}",
        f"Цена: {money(booking['price'])}",
        f"Когда: {format_day(start.date())} в {start:%H:%M}–{end:%H:%M}",
        f"Длительность: {booking['duration_min']} мин",
        f"Имя: {booking['client_name']}",
        f"Телефон: {booking['phone']}",
    ]
    lines.extend(master_contact_lines())
    return "\n".join(lines)


def confirmation(booking) -> str:
    return f"{BOOKED}\n\n{booking_card(booking)}"


def admin_booking_card(booking) -> str:
    """Карточка записи для экрана мастера (HTML, данные клиента экранированы)."""
    start = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    return (
        f"<b>{esc(booking['client_name'])}</b>\n"
        f"{format_day_short(start.date())} · {start:%H:%M}–{end:%H:%M}\n"
        f"{esc(booking['service_name'])} · {money(booking['price'])}\n"
        f"{esc(booking['phone'])}"
    )


def service_card(service) -> str:
    status = "Показывается клиентам" if service["is_active"] else "Отключена"
    return (
        f"<b>{esc(service['name'])}</b>\n"
        f"{money(service['price'])} · {service['duration_min']} минут\n"
        f"{status}"
    )


def service_delete_confirm(service) -> str:
    return (
        f"Удалить услугу “{esc(service['name'])}”?\n\n"
        "Она навсегда исчезнет из прайса и станет недоступна для новых записей. "
        "Восстановить её через бота будет нельзя.\n\n"
        "История и уже существующие записи сохранятся."
    )


def block_card(block) -> str:
    day = date.fromisoformat(block["date"])
    reason = block["reason"] or "Без причины"
    return (
        f"<b>{format_day(day)}</b>\n"
        f"{block['start_time']}–{block['end_time']}\n"
        f"{esc_short(reason, 300)}"
    )


def reinvite_text(name: str, days: int) -> str:
    weeks = max(1, round(days / 7))
    return (
        f"Здравствуйте, {name}! Прошло уже {weeks} недель с вашего маникюра. "
        "Подобрать новое удобное время?"
    )


def master_notification(booking, action: str = "Новая запись", demo: bool = False) -> str:
    source = {
        "link": "по ссылке",
        "manual": "добавлена вручную",
        "reinvite": "вернулся по приглашению",
    }[booking["source"]]
    prefix = "ДЕМО · " if demo else ""
    return f"{prefix}{action} ({source})\n\n{booking_card(booking)}"


MENU_CANCEL_HINT = "\n\nИли нажмите любую кнопку меню внизу, чтобы отменить диалог."
ADMIN_MENU = "Меню мастера"
ADMIN_NO_BOOKINGS = "На сегодня и завтра записей нет."
ADMIN_LINK = "Ваша ссылка для клиентов:"
ADMIN_MANUAL_NAME = "Укажите имя клиента." + MENU_CANCEL_HINT
ADMIN_MANUAL_PHONE = "Укажите телефон клиента." + MENU_CANCEL_HINT
ADMIN_MANUAL_DONE = "Запись добавлена вручную."
ADMIN_BLOCK_DATE = "Введите дату блокировки в формате ДД.ММ.ГГГГ." + MENU_CANCEL_HINT
ADMIN_BLOCK_INTERVAL = "Введите интервал, например 12:00-13:00." + MENU_CANCEL_HINT
ADMIN_BLOCK_REASON = "Введите причину или «нет» (до 200 символов)." + MENU_CANCEL_HINT
BLOCK_REASON_MAX = 200
BLOCK_REASON_TOO_LONG = "Причина слишком длинная: сократите до 200 символов."
ADMIN_BLOCK_DONE = "Время заблокировано."
ADMIN_INVALID_DATE = "Не удалось распознать дату. Используйте ДД.ММ.ГГГГ."
ADMIN_INVALID_INTERVAL = "Используйте интервал ЧЧ:ММ-ЧЧ:ММ, конец должен быть позже начала."
ADMIN_SERVICE_NAME = "Введите название услуги (до 100 символов)." + MENU_CANCEL_HINT
ADMIN_SERVICE_PRICE = "Введите цену в рублях, целым числом от 0 до 1 000 000." + MENU_CANCEL_HINT
ADMIN_SERVICE_DURATION = "Введите длительность в минутах, от 5 до 720." + MENU_CANCEL_HINT


def service_edit_name_prompt(service) -> str:
    return f"Текущее название: {esc(service['name'])}\n" + ADMIN_SERVICE_NAME


def service_edit_price_prompt(service) -> str:
    return f"Текущая цена: {money(service['price'])}\n" + ADMIN_SERVICE_PRICE


def service_edit_duration_prompt(service) -> str:
    return f"Текущая длительность: {service['duration_min']} минут\n" + ADMIN_SERVICE_DURATION
ADMIN_MANUAL_CONFIRM = "Проверьте запись"
ADMIN_MANUAL_CREATED = "Запись создана."
MANUAL_TITLE = "Новая запись"
ADMIN_SERVICE_DONE = "Услуга сохранена."
SERVICE_DELETE_CONFIRM_YES = "Да, удалить навсегда"
SERVICE_DELETE_CANCEL = "Отмена"
SERVICE_DELETED_TOAST = "Услуга удалена из прайса"
SERVICE_ALREADY_DELETED = "Услуга уже удалена из прайса"
ADMIN_SCHEDULE_DAY = "Введите часы для {day}, например 10:00-19:00, или «выходной»." + MENU_CANCEL_HINT
ADMIN_SCHEDULE_BREAK = "Введите общий перерыв, например 14:00-14:30, или «нет»." + MENU_CANCEL_HINT
ADMIN_SCHEDULE_DONE = "Расписание сохранено."
SCHEDULE_HOURS_PROMPT = "Выберите готовый вариант или введите интервал вручную, например 10:00-19:00."
SCHEDULE_BREAK_PROMPT = "Выберите готовый вариант, введите интервал вручную, например 14:00-14:30, или «нет»."
SCHEDULE_INVALID_BREAK_PLACE = "Перерыв должен быть внутри рабочего дня {start}–{end}."
SCHEDULE_DAY_OFF = "Выходной"
SCHEDULE_MAKE_OFF = "Сделать выходным"
SCHEDULE_MAKE_WORK = "Сделать рабочим"
SCHEDULE_EDIT_HOURS = "Часы"
SCHEDULE_EDIT_BREAK = "Перерыв"
SCHEDULE_NO_BREAK = "Без перерыва"
SCHEDULE_RETRY = "Сохранить снова"
SCHEDULE_CONFLICTS_RESOLVED = "Конфликты устранены. Теперь можно сохранить расписание."


def week_range(start: date, end: date) -> str:
    """Диапазон недели: «22–28 декабря», «28 декабря – 3 января»."""
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day}–{end.day} {MONTHS[start.month - 1]}"
    return f"{start.day} {MONTHS[start.month - 1]} – {end.day} {MONTHS[end.month - 1]}"


def schedule_day_title(day_name: str, day: date, working: bool, start: str, end: str,
                       break_start: str | None, break_end: str | None) -> str:
    lines = [f"<b>{day_name}, {day.day} {MONTHS[day.month - 1]}</b>"]
    if working:
        lines.append(f"Рабочий день · {start}–{end}")
        if break_start and break_end:
            lines.append(f"Перерыв: {break_start}–{break_end}")
        else:
            lines.append("Без перерыва")
    else:
        lines.append("Выходной")
    lines.append(WEEK_SCHEDULE_REPEAT)
    return "\n".join(lines)


def schedule_conflict_text(conflicts, total: int | None = None,
                           page: int = 0, pages: int = 1) -> str:
    """Экран конфликтов: записи показываются кнопками, в тексте — только сводка."""
    count = total if total is not None else len(conflicts)
    lines = [
        f"<b>Нужно решить: {count} {plural(count, 'запись', 'записи', 'записей')}</b>",
        "Выберите запись для переноса или отмены.",
    ]
    if pages > 1:
        lines.append(f"Страница {page + 1} из {pages}")
    return "\n".join(lines)
ADMIN_SETTING_VALUE = "Введите новое числовое значение." + MENU_CANCEL_HINT
ADMIN_SETTING_DONE = "Настройка сохранена."
ADMIN_CLIENT_CANCELLED = "Мастер отменил вашу запись. Выберите другое время через /start."
NOTIFY_FAILED = "Клиент не уведомлён — свяжитесь с ним вручную."
NOTIFY_FAILED_ALERT = "Действие выполнено, но клиент не уведомлён — свяжитесь с ним вручную."


MASTER_PANEL = "Панель"
MASTER_TODAY = "Сегодня"
MASTER_ADD = "Новая запись"
# Подписи старых клавиатур остаются рабочими псевдонимами разделов панели.
MASTER_BOOKINGS = "📋 Записи"
MASTER_BLOCK = "🔒 Блок время"
MASTER_SERVICES = "💅 Услуги"
MASTER_SCHEDULE = "🕐 Расписание"
MASTER_SETTINGS = "⚙️ Настройки"
MASTER_LINK = "🔗 Моя ссылка"
MASTER_STATS = "📊 Статистика"
MASTER_DEMO = "🎬 Демо"
MASTER_MENU_ALIASES = (
    "🎛 Панель мастера", "📅 Сегодня", "➕ Добавить запись",
    MASTER_BOOKINGS, MASTER_BLOCK, MASTER_SERVICES, MASTER_SCHEDULE,
    MASTER_SETTINGS, MASTER_LINK, MASTER_STATS, MASTER_DEMO,
)
PANEL_REPLY_HINT = "Быстрые кнопки — под полем ввода. Все разделы собраны в панели."


def panel_summary(booking_count: int, free_count: int) -> str:
    booking_word = plural(booking_count, "запись", "записи", "записей")
    free_word = plural(free_count, "окно", "окна", "окон")
    return f"{booking_count} {booking_word} · {free_count} {free_word}"


STALE_SCREEN = "Экран устарел. Откройте раздел заново."
BACK = "Назад"
BACK_TO_PANEL = "К панели"
BACK_TO_WEEK = "К неделе"
CANCEL_ACTION = "Отмена"
CLIENT_BOOK = "📝 Записаться"
CLIENT_BOOKINGS = "📋 Мои записи"
CLIENT_NO_BOOKINGS = "У вас пока нет активных записей. Выберите удобное время — это займёт меньше минуты."
CLIENT_BOOKINGS_TITLE = "Мои записи"
CONFIRM_BOOKING = "Подтвердить запись"
EDIT_NAME = "Изменить имя"
EDIT_PHONE = "Изменить телефон"
CANCEL_NO = "Нет, назад"


def client_bookings_summary(count: int) -> str:
    return f"<b>{CLIENT_BOOKINGS_TITLE}</b>\n{count} {plural(count, 'запись', 'записи', 'записей')}"
CLIENT_MENU_HINT = "Выберите действие кнопками под полем ввода."
NEXT_BOOKINGS_TODAY = "Записи на сегодня"
NEXT_ADD_ANOTHER = "Ещё одна запись"
NEXT_BLOCK = "Заблокировать время"
NEXT_ALL_SERVICES = "Все услуги"
NEXT_LINK = "Моя ссылка"
NEXT_SCHEDULE = "Рабочая неделя"
NEXT_SETTINGS = "Настройки"
NEXT_STATS = "Статистика"
CANCEL_KEEP = "Оставить запись"
CANCEL_CONFIRM_ADMIN = "Отменить запись {client} на {slot}? Клиент получит уведомление."
WIDGET_SUBTITLE = "Выберите удобное время"
WIDGET_NO_SLOTS = "Ближайшие две недели заняты — выберите «Другая дата» под сообщением."


def money(value: int) -> str:
    return f"{value:,} ₽".replace(",", " ")


def done_text(action: str) -> str:
    return f"{action[:1].upper()}{action[1:]}."


DAY_NONWORKING = "Выходной, свободных окон нет"
WEEK_SCHEDULE_TITLE = "Рабочая неделя"
WEEK_SCHEDULE_HINT = "Выберите день, чтобы изменить часы или перерыв."
WEEK_SCHEDULE_REPEAT = "Настройки повторяются каждую неделю"
TODAY_MARK = "сегодня"
DAY_PICK = "Выбрать дату"
NO_FREE_DATES = "Свободных дат нет. Запись не изменена."
NO_FREE_TIME = "Свободного времени нет. Выберите другую дату."
MANUAL_NO_DATES = "Свободных дат нет."

BLOCK_MENU_TITLE = "Блокировки"
BLOCK_NEW = "Новая блокировка"
BLOCKS_MY = "Мои блоки"
BLOCKS_EMPTY = "Запланированных блокировок нет."
BLOCK_CANCEL = "Отмена"
BLOCK_DELETE_CONFIRM = "Удалить блок {interval} ({reason}) {day}?"
BLOCK_NOT_FOUND = "Блок не найден."


def plural(value: int, one: str, few: str, many: str) -> str:
    if 11 <= value % 100 <= 14:
        return many
    if value % 10 == 1:
        return one
    if 2 <= value % 10 <= 4:
        return few
    return many


def day_title(day: date, today: date) -> str:
    weekday = WEEKDAYS[day.weekday()].lower()
    date_text = f"{weekday} {day.day} {MONTHS[day.month - 1]}"
    if day == today:
        return f"Сегодня, {date_text}"
    if day == today.fromordinal(today.toordinal() + 1):
        return f"Завтра, {date_text}"
    return f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}"


def day_title_short(day: date, today: date) -> str:
    """Компактный заголовок дня: «Пт 19.12», «Сегодня · Пт 19.12»."""
    short = format_day_short(day)
    if day == today:
        return f"Сегодня · {short}"
    if day == today.fromordinal(today.toordinal() + 1):
        return f"Завтра · {short}"
    return short


def day_summary(booking_count: int, free_count: int, revenue: int = 0) -> str:
    booking_word = plural(booking_count, "запись", "записи", "записей")
    free_word = plural(free_count, "окно", "окна", "окон")
    line = f"{booking_count} {booking_word} · {free_count} {free_word}"
    if revenue:
        line += f" · стоимость записей {money(revenue)}"
    return line


WIDGET_HEADLINE = "💅 Пора обновить маникюр! ✨"
BOOK_VIA_WEBAPP = "Запись ведётся в приложении: нажмите кнопку ниже, выберите услугу и удобное время."
NO_SERVICES = "Сейчас нет доступных услуг для записи. Загляните позже — мастер обновит прайс."


def reinvite_service_offline(service_name: str) -> str:
    return (
        f"{WIDGET_HEADLINE}\nУслуги «{service_name}» больше нет в прайсе, "
        "но есть актуальные услуги — выберите удобное время."
    )


ASK_NAME += MENU_CANCEL_HINT
ASK_PHONE += MENU_CANCEL_HINT


# ------------------------------------------------- онбординг мастера (Stage 9.3)
# Шаги вычисляются из текущих данных (услуги, расписание) — без флагов в БД.

ONBOARDING_ADD_SERVICE = "➕ Добавить услугу"
ONBOARDING_OPEN_SERVICES = "Мои услуги"
ONBOARDING_SETUP_SCHEDULE = "🗓 Настроить расписание"
ONBOARDING_NEXT_SCHEDULE = "Далее: расписание →"
ONBOARDING_NEXT = "Далее →"
ONBOARDING_BACK_SERVICES = "← Услуги"
ONBOARDING_OPEN_WEBAPP = "📱 Открыть Mini App"
ONBOARDING_COPY_LINK = "🔗 Скопировать мою ссылку"


def onboarding_services(services) -> str:
    lines = [
        "<b>Настройка · шаг 1 из 3 — услуги</b>",
        "Клиенты записываются на услуги: у каждой есть название, цена и длительность.",
        "",
    ]
    if services:
        lines.append("Ваши услуги:")
        for service in services:
            mark = "" if service["is_active"] else " (отключена)"
            lines.append(
                f"• {esc(service['name'])} — {money(service['price'])}, "
                f"{service['duration_min']} мин{mark}"
            )
        lines += ["", "Добавьте нужные услуги — и переходите дальше."]
    else:
        lines.append("Услуг пока нет — добавьте первую.")
    return "\n".join(lines)


def onboarding_schedule(working_weekdays) -> str:
    lines = [
        "<b>Настройка · шаг 2 из 3 — расписание</b>",
        "Укажите рабочие дни и часы: клиенты увидят только свободное время.",
        "",
    ]
    if working_weekdays:
        days = ", ".join(WEEKDAYS[day] for day in working_weekdays)
        lines.append(f"Сейчас рабочие дни: {days}. Можно изменить или перейти дальше.")
    else:
        lines.append("Рабочее время пока не задано — настройте хотя бы один день.")
    return "\n".join(lines)


def onboarding_done(services_count: int, working_weekdays) -> str:
    days = ", ".join(WEEKDAYS[day] for day in working_weekdays)
    return "\n".join([
        "<b>Настройка завершена ✓</b>",
        f"Услуги: {services_count} · рабочие дни: {days}",
        "",
        "Скопируйте свою ссылку кнопкой ниже и отправьте клиентам — запись откроется в Mini App.",
        "Проверить путь можно тестовой записью: создайте её и отмените в панели (Записи → запись → Отменить).",
    ])


DEMO_MENU = "<b>Демо</b>\nКаждый сценарий показывает конкретную выгоду для мастера."
DEMO_FULL = "Полный прогон"
DEMO_BUSY = "Перегруженный день"
DEMO_CLIENT = "Сыграть клиента"
DEMO_DISABLE = "Выключить демо и очистить данные"
DEMO_BOOKING_NOTE = "Новая запись: мастер сразу видит клиента и время, без переписки."
DEMO_REMINDER_NOTE = "Автоматическое напоминание снижает риск забытых визитов."
DEMO_CLIENT_LINK = "Клиентка открыла ссылку: ей не нужно ждать ответа мастера."
DEMO_CLIENT_SERVICE = "Она выбрала услугу: цена и длительность понятны сразу."
DEMO_CLIENT_TIME = "Она выбрала свободное время: занятые окна не предлагаются."
DEMO_CLIENT_CONFIRM = "Запись подтверждена: у мастера появилась готовая карточка."
DEMO_CLIENT_REMINDER = "Перед визитом клиентка получает напоминание автоматически."
DEMO_CLIENT_RETURN = "Через 3 недели бот предлагает вернуться с прежней услугой — без нового ввода данных."
