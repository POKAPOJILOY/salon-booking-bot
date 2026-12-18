from datetime import date, datetime
from html import escape as esc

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
CHOOSE_SERVICE = "Выберите услугу:"
CHOOSE_DATE = "Выберите дату:"
CHOOSE_TIME = "Выберите свободное время:"
NO_DATES = "В ближайшие 21 день свободного времени нет. Попробуйте выбрать другую услугу."
NO_TIMES = "На этот день свободного времени уже нет. Выберите другую дату."
ASK_NAME = "Как к вам обращаться? Введите имя."
ASK_PHONE = "Введите номер телефона или поделитесь контактом кнопкой ниже."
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
REMINDER_1 = "Напоминаем: ваш маникюр начнётся через час."
DEMO_STARTED = "ДЕМО запущено: через 10 секунд придёт новая запись, через 20 — напоминание, примерно через 60 — приглашение вернуться."


def format_day(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}"


def format_day_short(day: date) -> str:
    """Компактный формат для кнопок дат: «Пт 18.12», без locale-зависимости."""
    return f"{WEEKDAYS[day.weekday()]} {day.day:02d}.{day.month:02d}"


def format_slot(value: str | datetime) -> str:
    local = local_time(value) if isinstance(value, str) else value.astimezone(LOCAL_TZ)
    return f"{format_day(local.date())} в {local:%H:%M}"


def booking_card(booking) -> str:
    return (
        f"Услуга: {booking['service_name']}\n"
        f"Цена: {money(booking['price'])}\n"
        f"Когда: {format_slot(booking['start_at'])}\n"
        f"Имя: {booking['client_name']}\n"
        f"Телефон: {booking['phone']}"
    )


def confirmation(booking) -> str:
    return f"{BOOKED}\n\n{booking_card(booking)}"


def admin_booking_card(booking) -> str:
    """Карточка записи для экрана мастера (HTML, данные клиента экранированы)."""
    start = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    return (
        f"<b>{esc(booking['client_name'])}</b>\n"
        f"{esc(booking['service_name'])}\n\n"
        f"{format_day(start.date())}, {start:%H:%M}–{end:%H:%M}\n"
        f"{money(booking['price'])}\n"
        f"{esc(booking['phone'])}"
    )


def service_card(service) -> str:
    status = "Показывается клиентам" if service["is_active"] else "Отключена"
    return (
        f"<b>{esc(service['name'])}</b>\n"
        f"{money(service['price'])} · {service['duration_min']} минут\n"
        f"{status}"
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
ADMIN_MANUAL_CONFIRM = "Проверьте запись"
ADMIN_MANUAL_CREATED = "Запись создана."
MANUAL_TITLE = "Новая запись"
ADMIN_SERVICE_DONE = "Услуга сохранена."
ADMIN_SCHEDULE_DAY = "Введите часы для {day}, например 10:00-19:00, или «выходной»." + MENU_CANCEL_HINT
ADMIN_SCHEDULE_BREAK = "Введите общий перерыв, например 14:00-14:30, или «нет»." + MENU_CANCEL_HINT
ADMIN_SCHEDULE_DONE = "Расписание сохранено."
SCHEDULE_HOURS_PROMPT = "Выберите готовый вариант или введите интервал вручную, например 10:00-19:00."
SCHEDULE_BREAK_PROMPT = "Выберите готовый вариант, введите интервал вручную, например 14:00-14:30, или «нет»."
SCHEDULE_INVALID_BREAK_PLACE = "Перерыв должен быть внутри рабочего дня {start}–{end}."
SCHEDULE_DAY_OFF = "Выходной"
SCHEDULE_MAKE_OFF = "Сделать выходным"
SCHEDULE_MAKE_WORK = "Сделать рабочим"
SCHEDULE_EDIT_HOURS = "Изменить часы"
SCHEDULE_EDIT_BREAK = "Изменить перерыв"
SCHEDULE_NO_BREAK = "Без перерыва"
SCHEDULE_RETRY = "Сохранить снова"
SCHEDULE_CONFLICTS_RESOLVED = "Конфликты устранены. Теперь можно сохранить расписание."


def schedule_day_title(day_name: str, working: bool, start: str, end: str,
                       break_start: str | None, break_end: str | None) -> str:
    lines = [f"<b>{day_name.capitalize()}</b>"]
    if working:
        lines.append(f"{start}–{end}")
        lines.append(f"Перерыв: {break_start}–{break_end}" if break_start and break_end else "Перерыва нет")
    else:
        lines.append("Выходной день")
    return "\n".join(lines)


def conflict_line(booking) -> str:
    """Одна строка конфликта: динамические значения сокращены и экранированы."""
    local = local_time(booking["start_at"])
    return (
        f"{local:%d.%m · %H:%M} — {esc(short(booking['client_name'], 40))}, "
        f"{esc(short(booking['service_name'], 60))}"
    )


def schedule_conflict_text(conflicts, total: int | None = None,
                           page: int = 0, pages: int = 1) -> str:
    """Экран конфликтов расписания: conflicts — записи ТЕКУЩЕЙ страницы."""
    count = total if total is not None else len(conflicts)
    lines = [
        f"<b>Нельзя сохранить</b>: {count} {plural(count, 'запись попадает', 'записи попадают', 'записей попадают')}"
        " вне нового расписания",
        "",
    ]
    for booking in conflicts:
        lines.append(conflict_line(booking))
    if pages > 1:
        lines += ["", f"Страница {page + 1} из {pages}"]
    lines += [
        "",
        "Выберите запись, чтобы перенести или отменить её, затем нажмите «Сохранить снова».",
    ]
    return "\n".join(lines)
ADMIN_SETTING_VALUE = "Введите новое числовое значение." + MENU_CANCEL_HINT
ADMIN_SETTING_DONE = "Настройка сохранена."
ADMIN_CLIENT_CANCELLED = "Мастер отменил вашу запись. Выберите другое время через /start."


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
    free_word = plural(free_count, "свободное окно", "свободных окна", "свободных окон")
    return f"{booking_count} {booking_word} · {free_count} {free_word}"


STALE_SCREEN = "Экран устарел. Откройте раздел заново."
BACK = "Назад"
BACK_TO_PANEL = "К панели"
BACK_TO_WEEK = "К неделе"
CANCEL_ACTION = "Отмена"
CLIENT_BOOK = "📝 Записаться"
CLIENT_BOOKINGS = "📋 Мои записи"
CLIENT_NO_BOOKINGS = "У вас пока нет активных записей. Выберите удобное время — это займёт меньше минуты."
CLIENT_MENU_HINT = "Выберите действие кнопками под полем ввода."
NEXT_BOOKINGS_TODAY = "Записи на сегодня"
NEXT_ADD_ANOTHER = "Ещё одна запись"
NEXT_BLOCK = "Заблокировать время"
NEXT_ALL_SERVICES = "Все услуги"
NEXT_LINK = "Моя ссылка"
NEXT_SCHEDULE = "Расписание"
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


DAY_NONWORKING = "Выходной. Свободных окон для записи нет."
WEEK_SCHEDULE_TITLE = "Расписание"
WEEK_SCHEDULE_HINT = "Выберите день, чтобы изменить часы или перерыв."
DAY_PICK = "Выбрать дату"
DAY_REVENUE = "Выручка: {amount}"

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


def day_summary(booking_count: int, free_count: int) -> str:
    booking_word = plural(booking_count, "запись", "записи", "записей")
    free_word = plural(free_count, "свободное окно", "свободных окна", "свободных окон")
    return f"{booking_count} {booking_word} · {free_count} {free_word}"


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
