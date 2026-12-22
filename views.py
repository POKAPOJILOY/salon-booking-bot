from datetime import date, datetime, time, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

import config
import texts
from database import BOOKING_SERVICE_SELECT, LOCAL_TZ, SalonDB, db_time, local_time, utc_now
from keyboards import inline_keyboard


CLOCK_HOUR = ("🕛", "🕐", "🕑", "🕒", "🕓", "🕔", "🕕", "🕖", "🕗", "🕘", "🕙", "🕚")
CLOCK_HALF = ("🕧", "🕜", "🕝", "🕞", "🕟", "🕠", "🕡", "🕢", "🕣", "🕤", "🕥", "🕦")
SOURCE_ICONS = {"link": "📱", "manual": "✍️", "reinvite": "🔁"}
MAX_CARD_LINES = 25


def clock_emoji(value: datetime) -> str:
    return (CLOCK_HALF if value.minute >= 30 else CLOCK_HOUR)[value.hour % 12]


def compress_free_slots(slots: list[datetime], step: timedelta) -> list[dict]:
    ranges = []
    for slot in sorted(slots):
        if ranges and slot == ranges[-1]["_end"]:
            ranges[-1]["_end"] = slot + step
            ranges[-1]["end"] = f"{slot + step:%H:%M}"
        else:
            ranges.append({"type": "free", "start": f"{slot:%H:%M}", "end": f"{slot + step:%H:%M}", "_end": slot + step})
    for item in ranges:
        del item["_end"]
    return ranges


def bookings_for_day(db: SalonDB, day: date):
    start = datetime.combine(day, time.min, LOCAL_TZ)
    end = start + timedelta(days=1)
    return db.conn.execute(
        f"""
        SELECT b.*, {BOOKING_SERVICE_SELECT},
               c.tg_id, c.name AS client_name, c.phone
        FROM bookings b
        JOIN clients c ON c.id = b.client_id
        WHERE b.master_id = ? AND b.status = 'active'
          AND b.start_at >= ? AND b.start_at < ?
        ORDER BY b.start_at
        """,
        (db.master_id, db_time(start), db_time(end)),
    ).fetchall()


def free_slots_for_day(db: SalonDB, day: date, now: datetime | None = None) -> list[datetime]:
    now = now or utc_now()
    master = db.get_master()
    schedule = db.conn.execute(
        "SELECT * FROM schedules WHERE master_id = ? AND weekday = ?",
        (db.master_id, day.weekday()),
    ).fetchone()
    if not schedule or not schedule["is_working"]:
        return []
    bookings = bookings_for_day(db, day)
    booking_intervals = [(local_time(row["start_at"]), local_time(row["end_at"])) for row in bookings]
    blocks = db.conn.execute(
        "SELECT * FROM blocks WHERE master_id = ? AND date = ?",
        (db.master_id, day.isoformat()),
    ).fetchall()
    block_intervals = [
        (
            datetime.combine(day, time.fromisoformat(row["start_time"]), LOCAL_TZ),
            datetime.combine(day, time.fromisoformat(row["end_time"]), LOCAL_TZ),
        )
        for row in blocks
    ]
    break_interval = None
    if schedule["break_start"] and schedule["break_end"]:
        break_interval = (
            datetime.combine(day, time.fromisoformat(schedule["break_start"]), LOCAL_TZ),
            datetime.combine(day, time.fromisoformat(schedule["break_end"]), LOCAL_TZ),
        )
    candidate = datetime.combine(day, time.fromisoformat(schedule["work_start"]), LOCAL_TZ)
    work_end = datetime.combine(day, time.fromisoformat(schedule["work_end"]), LOCAL_TZ)
    step = timedelta(minutes=master["slot_step_min"])
    result = []
    while candidate < work_end:
        candidate_end = candidate + step
        overlaps_booking = any(candidate < end and start < candidate_end for start, end in booking_intervals)
        overlaps_block = any(candidate < end and start < candidate_end for start, end in block_intervals)
        overlaps_break = break_interval and candidate < break_interval[1] and break_interval[0] < candidate_end
        if (
            candidate_end <= work_end
            and candidate >= now + timedelta(hours=master["min_notice_hours"])
            and not overlaps_booking and not overlaps_block and not overlaps_break
        ):
            result.append(candidate)
        candidate += step
    return result


DAY_PAGE_SIZE = 6


def _day_parts(db: SalonDB, day: date, now: datetime | None = None) -> tuple[list, list, list, object]:
    now = now or utc_now()
    master = db.get_master()
    schedule = db.conn.execute(
        "SELECT * FROM schedules WHERE master_id = ? AND weekday = ?",
        (db.master_id, day.weekday()),
    ).fetchone()
    bookings = bookings_for_day(db, day)
    free_slots = free_slots_for_day(db, day, now)
    blocks = db.conn.execute(
        "SELECT * FROM blocks WHERE master_id = ? AND date = ? ORDER BY start_time",
        (db.master_id, day.isoformat()),
    ).fetchall()
    return bookings, free_slots, blocks, schedule


# Запас под лимит caption 1024: строка «Страница X из Y» и служебные переводы строк.
DAY_TEXT_LIMIT = 980
# Лимит строки свободных интервалов: дальше — компактная сводка по числу окон.
DAY_FREE_LINE_LIMIT = 120


def _render_day(day: date, now: datetime, chunk: list, bookings_count: int,
                free_slots: list, blocks: list, schedule, master,
                page: int, pages: int, total_revenue: int = 0) -> str:
    """Компактный caption дня: записи доступны кнопками, в тексте — сводка."""
    lines = [
        f"<b>{texts.day_title_short(day, now.astimezone(LOCAL_TZ).date())}</b>",
        texts.day_summary(bookings_count, len(free_slots), total_revenue),
    ]
    if pages > 1:
        lines.append(f"Страница {page + 1} из {pages}")
    if not schedule or not schedule["is_working"]:
        lines.append(texts.DAY_NONWORKING)
    else:
        if free_slots:
            free_ranges = compress_free_slots(free_slots, timedelta(minutes=master["slot_step_min"]))
            full = "Свободно " + ", ".join(
                f"{item['start']}–{item['end']}" for item in free_ranges
            )
            collapsed = (
                f"Свободно {len(free_slots)} "
                f"{texts.plural(len(free_slots), 'окно', 'окна', 'окон')} "
                f"по {master['slot_step_min']} мин"
            )
            lines.append(full if len(full) <= DAY_FREE_LINE_LIMIT else collapsed)
        extra = []
        if schedule["break_start"] and schedule["break_end"]:
            extra.append(f"Перерыв {schedule['break_start']}–{schedule['break_end']}")
        if blocks:
            extra.append(f"Блокировок {len(blocks)}")
        if extra:
            lines.append(" · ".join(extra))
    return "\n".join(lines)


def _day_chunks(db: SalonDB, day: date, now: datetime | None = None) -> list[list]:
    """Разбивка записей дня на страницы по фактической длине caption."""
    now = now or utc_now()
    master = db.get_master()
    bookings, free_slots, blocks, schedule = _day_parts(db, day, now)
    if not bookings:
        return [[]]
    revenue = sum(row["price"] for row in bookings)

    def fits(chunk: list) -> bool:
        text = _render_day(day, now, chunk, len(bookings), free_slots, blocks,
                           schedule, master, 0, 2, revenue)
        return len(text) <= DAY_TEXT_LIMIT

    chunks: list[list] = []
    current: list = []
    for booking in bookings:
        trial = current + [booking]
        if current and (len(trial) > DAY_PAGE_SIZE or not fits(trial)):
            chunks.append(current)
            current = [booking]
        else:
            current = trial
    chunks.append(current)
    return chunks


def day_page_count(db: SalonDB, day: date) -> int:
    return len(_day_chunks(db, day))


def day_card(db: SalonDB, day: date, now: datetime | None = None, page: int = 0) -> str:
    now = now or utc_now()
    master = db.get_master()
    bookings, free_slots, blocks, schedule = _day_parts(db, day, now)
    chunks = _day_chunks(db, day, now)
    pages = len(chunks)
    page = max(0, min(page, pages - 1))
    revenue = sum(row["price"] for row in bookings)
    return _render_day(day, now, chunks[page], len(bookings), free_slots, blocks,
                       schedule, master, page, pages, revenue)


def day_keyboard(db: SalonDB, day: date, page: int = 0, pages: int | None = None):
    today = utc_now().astimezone(LOCAL_TZ).date()
    if pages is None:
        pages = day_page_count(db, day)
    buttons = [
        ("←", f"admin_day:{(day - timedelta(days=1)).isoformat()}"),
        ("Сегодня", f"admin_day:{today.isoformat()}"),
        ("→", f"admin_day:{(day + timedelta(days=1)).isoformat()}"),
    ]
    keyboard = inline_keyboard(buttons, columns=3)
    if pages > 1:
        keyboard.inline_keyboard.append([
            InlineKeyboardButton(text="‹", callback_data=f"admin_day:{day.isoformat()}:{max(0, page - 1)}"),
            InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data=f"admin_day:{day.isoformat()}:{page}"),
            InlineKeyboardButton(text="›", callback_data=f"admin_day:{day.isoformat()}:{min(pages - 1, page + 1)}"),
        ])
    keyboard.inline_keyboard.append([
        InlineKeyboardButton(text=texts.DAY_PICK, callback_data="admin_day_pick")
    ])
    if config.WEBAPP_PUBLIC_URL:
        keyboard.inline_keyboard.append([
            InlineKeyboardButton(
                text="Открыть день в приложении",
                web_app=WebAppInfo(url=f"{config.WEBAPP_PUBLIC_URL}/app/master?date={day.isoformat()}"),
            )
        ])
    keyboard.inline_keyboard.append([
        InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")
    ])
    chunks = _day_chunks(db, day)
    page = max(0, min(page, len(chunks) - 1))
    for booking in chunks[page]:
        local = local_time(booking["start_at"])
        keyboard.inline_keyboard.append([
            InlineKeyboardButton(
                text=f"{local:%H:%M} · {texts.short(booking['client_name'], 16)}",
                callback_data=f"admin_booking:{booking['id']}",
            )
        ])
    return keyboard


def _week_monday(today: date | None = None) -> date:
    """Понедельник текущей недели: одна дата для текста и клавиатуры."""
    today = today or datetime.now(LOCAL_TZ).date()
    return today - timedelta(days=today.weekday())


def week_schedule_text(db: SalonDB, today: date | None = None) -> str:
    monday = _week_monday(today)
    sunday = monday + timedelta(days=6)
    return (
        f"<b>{texts.WEEK_SCHEDULE_TITLE} · {texts.week_range(monday, sunday)}</b>\n"
        f"{texts.WEEK_SCHEDULE_REPEAT}"
    )


def _short_hours(value: str) -> str:
    return value[:-3] if value.endswith(":00") else value


def week_schedule_keyboard(db: SalonDB | None = None, today: date | None = None):
    today = today or datetime.now(LOCAL_TZ).date()
    monday = _week_monday(today)
    schedules = (
        {row["weekday"]: row for row in db.get_schedules()}
        if db is not None else {}
    )
    buttons = []
    for weekday, name in enumerate(texts.WEEKDAYS):
        day = monday + timedelta(days=weekday)
        row = schedules.get(weekday)
        if not row or not row["is_working"]:
            hours = texts.SCHEDULE_DAY_OFF
        else:
            hours = f"{_short_hours(row['work_start'])}–{_short_hours(row['work_end'])}"
        label = f"{name} {day.day:02d}.{day.month:02d} · {hours}"
        if day == today:
            label += f" · {texts.TODAY_MARK}"
        buttons.append((label, f"sched_day:{weekday}"))
    keyboard = inline_keyboard(buttons)  # по одному дню в ряд
    keyboard.inline_keyboard.append([
        InlineKeyboardButton(text=texts.BACK_TO_PANEL, callback_data="panel")
    ])
    return keyboard


def week_screen(db: SalonDB) -> tuple[str, InlineKeyboardMarkup]:
    """Текст и клавиатура недели от одной даты — без рассинхрона возле полуночи."""
    today = datetime.now(LOCAL_TZ).date()
    return week_schedule_text(db, today), week_schedule_keyboard(db, today)
