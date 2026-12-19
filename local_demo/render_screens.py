"""Локальный визуальный preview Telegram-экранов мастера (Stage 4.1).

Это НЕ скриншоты живого Telegram: рендеры строятся локально из реальных
view/keyboard-функций проекта (texts/views/keyboards/admin) и того же баннера,
что отправляет бот. Production polling не запускается.

Результат: local_demo/preview/*.png и contact_sheet.png.
"""

import html
import re
import sys
from datetime import datetime, time, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import admin
import texts
from database import LOCAL_TZ, SalonDB, utc_now
from keyboards import (
    booking_card_actions,
    client_bookings_keyboard,
    confirm_keyboard,
    inline_keyboard,
    panel_keyboard,
)
from views import day_card, day_keyboard, week_schedule_keyboard, week_schedule_text

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "preview"
BANNER = ROOT / "assets" / "telegram-banner.png"

PHONE_W = 390
BG = (231, 235, 240)
BUBBLE = (255, 255, 255)
BTN = (241, 241, 244)
BTN_TEXT = (36, 36, 36)
INK = (20, 20, 20)

FONT = "C:/Windows/Fonts/arial.ttf"
FONT_BOLD = "C:/Windows/Fonts/arialbd.ttf"


def font(size, bold=False):
    return ImageFont.truetype(FONT_BOLD if bold else FONT, size)


def wrap_line(draw, segments, max_width):
    """segments: list[(text, bold)] → list of lines, each list[(text, bold)]."""
    words = []
    for text, bold in segments:
        for word in text.split(" "):
            words.append((word, bold))
    lines, current, width = [], [], 0
    for word, bold in words:
        piece = (" " if current else "") + word
        w = draw.textlength(piece, font=font(15, bold))
        if current and width + w > max_width:
            lines.append(current)
            current, width = [(word, bold)], draw.textlength(word, font=font(15, bold))
        else:
            current.append((piece, bold))
            width += w
    if current:
        lines.append(current)
    return lines


def parse_html(text):
    """Минимальный разбор <b>…</b> → список строк из сегментов (text, bold)."""
    result = []
    for raw_line in text.split("\n"):
        segments = []
        for chunk in re.split(r"(</?b>)", raw_line):
            pass
        bold = False
        for chunk in re.split(r"(<b>|</b>)", raw_line):
            if chunk == "<b>":
                bold = True
            elif chunk == "</b>":
                bold = False
            elif chunk:
                segments.append((html.unescape(chunk), bold))
        result.append(segments)
    return result


def render_screen(title_text, markup, photo=None, out_path=None, phone_w=PHONE_W,
                  overflow=None):
    """Рендер экрана. overflow: список для сбора обрезанных кнопок
    (label, нужная ширина, доступная) — проверка button overflow."""
    img = Image.new("RGB", (phone_w, 900), BG)
    draw = ImageDraw.Draw(img)
    x, y = 14, 20
    bubble_w = phone_w - 2 * x - 40
    pad = 12
    content_w = bubble_w - 2 * pad

    # Считаем высоту текста
    parsed = parse_html(title_text)
    line_h = 21
    text_lines = 0
    for segments in parsed:
        if not segments:
            text_lines += 1
            continue
        text_lines += len(wrap_line(draw, segments, content_w))
    photo_h = 0
    banner = None
    if photo:
        banner = Image.open(photo).convert("RGB")
        photo_h = int(banner.height * (bubble_w / banner.width))
    text_h = text_lines * line_h + (pad if photo else 0)
    rows = markup.inline_keyboard if markup else []
    btn_h = 38
    buttons_h = len(rows) * (btn_h + 6)
    bubble_h = photo_h + text_h + 2 * pad + (8 if rows else 0) + buttons_h
    img = img.crop((0, 0, phone_w, y + bubble_h + 24))
    draw = ImageDraw.Draw(img)

    # Пузырь
    draw.rounded_rectangle([x, y, x + bubble_w, y + bubble_h], radius=16, fill=BUBBLE)
    cy = y
    if banner is not None:
        banner = banner.resize((bubble_w, photo_h))
        mask = Image.new("L", (bubble_w, photo_h), 0)
        mdraw = ImageDraw.Draw(mask)
        mdraw.rounded_rectangle([0, 0, bubble_w, photo_h + 20], radius=16, fill=255)
        img.paste(banner, (x, cy), mask.crop((0, 0, bubble_w, photo_h)))
        cy += photo_h + pad
    else:
        cy += pad

    for segments in parsed:
        if not segments:
            cy += line_h
            continue
        for line in wrap_line(draw, segments, content_w):
            lx = x + pad
            for piece, bold in line:
                f = font(15, bold)
                draw.text((lx, cy), piece, font=f, fill=INK)
                lx += draw.textlength(piece, font=f)
            cy += line_h

    if rows:
        cy += 8
        for row in rows:
            n = len(row)
            gap = 6
            bw = (bubble_w - 2 * pad - gap * (n - 1)) / n
            bx = x + pad
            for button in row:
                draw.rounded_rectangle([bx, cy, bx + bw, cy + btn_h], radius=10, fill=BTN)
                label = button.text
                f = font(13)
                tw = draw.textlength(label, font=f)
                if tw > bw - 12:
                    if overflow is not None:
                        overflow.append((button.text, int(tw), int(bw - 12)))
                    while label and draw.textlength(label + "…", font=f) > bw - 12:
                        label = label[:-1]
                    label += "…"
                    tw = draw.textlength(label, font=f)
                draw.text((bx + (bw - tw) / 2, cy + (btn_h - 16) / 2), label, font=f, fill=BTN_TEXT)
                bx += bw + gap
            cy += btn_h + 6

    img.save(out_path)
    return img


def seed() -> tuple[SalonDB, int]:
    db = SalonDB(":memory:", master_id=1)
    service_id = db.add_service("Маникюр", 2000, 60)
    db.add_service("Педикюр", 2500, 90)
    db.add_service("Дизайн ногтей", 800, 30)
    for weekday in range(7):
        if weekday == 6:
            db.set_schedule(weekday, False)
        else:
            db.set_schedule(weekday, True, "10:00", "19:00", "14:00", "14:30")
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    while day.weekday() == 6:
        day += timedelta(days=1)
    start = datetime.combine(day, time(11), tzinfo=LOCAL_TZ)
    db.create_client_with_booking(None, "Алёна", "+79990000001", service_id, start)
    start2 = datetime.combine(day, time(15), tzinfo=LOCAL_TZ)
    db.create_client_with_booking(None, "Мария", "+79990000002", 2, start2)
    db.add_block(day + timedelta(days=1), "16:00", "16:30", "Личное")
    db.add_block(day + timedelta(days=2), "12:00", "13:00", "Обед с подругой")
    return db, service_id


def make_sheet(images, path, cols=4, thumb_w=260):
    gap = 14
    label_h = 22
    rows = -(-len(images) // cols)
    sheet_w = cols * thumb_w + (cols + 1) * gap
    heights = [int(img.height * (thumb_w / img.width)) for _, img in images]
    row_h = [max(heights[r * cols:(r + 1) * cols]) for r in range(rows)]
    sheet_h = sum(row_h) + (rows + 1) * gap + rows * label_h
    sheet = Image.new("RGB", (sheet_w, sheet_h), (245, 243, 240))
    sdraw = ImageDraw.Draw(sheet)
    y = gap
    for r in range(rows):
        x = gap
        for c in range(cols):
            index = r * cols + c
            if index >= len(images):
                break
            name, img = images[index]
            thumb = img.resize((thumb_w, heights[index]))
            sheet.paste(thumb, (x, y))
            sdraw.text((x + 4, y + heights[index] + 3), name, font=font(12, True), fill=(70, 65, 62))
            x += thumb_w + gap
        y += row_h[r] + label_h + gap
    sheet.save(path)
    print(path)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    db, service_id = seed()
    day = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    while day.weekday() == 6:
        day += timedelta(days=1)
    empty_day = day + timedelta(days=3)
    while empty_day.weekday() == 6:
        empty_day += timedelta(days=1)
    booking = db.get_booking(1)
    conflicts = db.schedule_conflicts(day.weekday(), False, "10:00", "19:00", None, None)

    # Много конфликтов для проверки пагинации: реальные свободные слоты
    # на трёх неделях одного и того же weekday.
    made = 0
    for week in range(3):
        slot_day = day + timedelta(weeks=week)
        for slot in db.available_slots(3, slot_day)[:9]:
            made += 1
            db.create_client_with_booking(
                None, f"Клиент {made:02d}", f"+799900001{made:02d}",
                3, slot,
            )
    many_conflicts = db.schedule_conflicts(day.weekday(), False, "10:00", "19:00", None, None)

    # День с длинными данными: имя 80 символов, услуга 100 символов.
    long_service = db.add_service("Д" * 100, 3200, 60)
    # Худший случай ширины: цена 1 000 000 ₽ и длительность 720 мин.
    db.add_service("Ш" * 100, 1000000, 720)
    long_day = day + timedelta(weeks=3)
    for index, hour in enumerate((10, 12, 13, 15, 16, 18)):
        db.create_client_with_booking(
            None, "А" * 80, f"+799900002{index:02d}", long_service,
            datetime.combine(long_day, time(hour), tzinfo=LOCAL_TZ),
        )

    # Старая длинная причина блокировки (1100 символов) — безопасное отображение.
    long_block_id = db.add_block(day + timedelta(days=10), "12:00", "13:00", "Р" * 1100)
    long_block = db.get_block(long_block_id)

    # Клиентские экраны Stage 5: реальные rows как в my_bookings.
    client_id = db.upsert_client(555, "Анна", "+79990000100")
    client_b1 = db.create_booking(client_id, service_id, db.available_slots(service_id, day)[0])
    db.create_booking(client_id, 2, db.available_slots(2, day + timedelta(weeks=1))[0])
    client_rows = db.conn.execute(
        """
        SELECT b.*, b.service_name_snapshot AS service_name,
               b.service_price_snapshot AS price,
               b.service_duration_min_snapshot AS duration_min,
               c.tg_id, c.name AS client_name, c.phone
        FROM bookings b
        JOIN clients c ON c.id = b.client_id
        WHERE b.master_id = ? AND c.tg_id = ? AND b.status = 'active'
        ORDER BY b.start_at
        """,
        (1, 555),
    ).fetchall()
    client_booking = db.get_booking(client_b1)
    confirm_data = {
        "start_at": client_booking["start_at"],
        "name": "Анна",
        "phone": "+7 999 000-01-00",
    }

    # День с несколькими длинными блокировками: раздел сворачивается в сводку.
    blocks_day = day + timedelta(weeks=4)
    db.create_client_with_booking(
        None, "Алёна", "+79990000003", service_id,
        datetime.combine(blocks_day, time(11), tzinfo=LOCAL_TZ),
    )
    for index, hour in enumerate((12, 14, 15, 17)):
        db.add_block(blocks_day, f"{hour:02d}:00", f"{hour:02d}:30", "Р" * 400)

    # Неделя с некруглыми часами (Stage 5.2).
    db_nonround = SalonDB(":memory:", master_id=1)
    for weekday in range(7):
        db_nonround.set_schedule(
            weekday, weekday != 6, "09:30", "18:45", "13:15", "13:45",
        )

    # Демо-экран «рабочий день без перерыва»: weekday=3 — 10:00–19:00 без break.
    db.set_schedule(3, True, "10:00", "19:00", None, None)

    screens = [
        ("01_panel", admin.panel_caption(db), panel_keyboard(), BANNER),
        ("02_day", day_card(db, day), day_keyboard(db, day), None),
        ("03_day_empty", day_card(db, empty_day), day_keyboard(db, empty_day), None),
        ("04_booking_card", *admin.booking_card_screen(booking), None),
        ("05_cancel_confirm", *admin.cancel_confirm_screen(booking), None),
        ("06_week", week_schedule_text(db), week_schedule_keyboard(db), None),
        ("07_schedule_day", *admin.schedule_day_screen(db, 1), None),
        ("08_conflict", *admin.conflict_screen(conflicts), None),
        ("09_conflicts_resolved", *admin.conflicts_resolved_screen(), None),
        ("10_services", *admin.services_screen(db), None),
        ("11_service_card", *admin.service_card_screen(db.get_service(service_id)), None),
        ("12_blocks", *admin.blocks_screen(db), None),
        ("13_manual", *admin.manual_services_screen(db), None),
        ("14_settings", *admin.settings_screen(db), None),
        ("15_stale", texts.STALE_SCREEN, inline_keyboard([(texts.BACK_TO_PANEL, "panel")]), None),
        ("16_conflict_card", *admin.conflict_card_screen(booking, page=0), None),
        ("17_conflicts_page1", *admin.conflict_screen(many_conflicts, page=0), None),
        ("18_conflicts_page2", *admin.conflict_screen(many_conflicts, page=1), None),
        ("19_day_long_data", day_card(db, long_day), day_keyboard(db, long_day), None),
        ("20_block_long_reason", *admin.block_card_screen(long_block), None),
        ("21_day_many_blocks", day_card(db, blocks_day), day_keyboard(db, blocks_day), None),
        # Компактные даты и длинные услуги (проверка ширины 320/390 px).
        ("22_reschedule_dates", texts.CHOOSE_DATE, inline_keyboard([
            (texts.format_day_short(d), f"admin_reschedule_date:{d.isoformat()}")
            for d in db.available_dates(service_id)[:12]
        ], columns=3), None),
        ("23_manual_dates", f"<b>{texts.MANUAL_TITLE}</b>\n{texts.CHOOSE_DATE}",
         inline_keyboard(
             [(texts.format_day_short(d), f"manual_date:{d.isoformat()}")
              for d in db.available_dates(service_id)[:12]]
             + [(texts.BACK, "manual_back:services"), (texts.CANCEL_ACTION, "manual_cancel")],
             columns=3), None),
        ("24_services_long", *admin.services_screen(db), None),
        ("25_service_card_long", *admin.service_card_screen(db.get_service(long_service)), None),
        ("26_manual_long", *admin.manual_services_screen(db), None),
        # Пустые состояния с рабочей навигацией.
        ("27_no_dates", texts.NO_FREE_DATES, inline_keyboard([
            ("К записи", "admin_booking:1"), (texts.BACK_TO_PANEL, "panel"),
        ]), None),
        ("28_no_time", texts.NO_FREE_TIME, inline_keyboard([
            ("Другая дата", "admin_reschedule:1"), ("К записи", "admin_booking:1"),
        ]), None),
        # Клиентские экраны Stage 5: компактный список, карточка, подтверждение.
        ("29_client_bookings", texts.client_bookings_summary(len(client_rows)),
         client_bookings_keyboard(client_rows), None),
        ("30_client_card", texts.client_card(client_booking),
         booking_card_actions(client_b1), None),
        ("31_client_confirm",
         f"{texts.CONFIRM}\n\n{texts.confirm_card(confirm_data, db.get_service(service_id))}",
         confirm_keyboard(), None),
        ("32_client_cancel",
         f"{texts.CANCEL_QUESTION}\n\n{texts.client_card(client_booking)}",
         inline_keyboard([
             ("Да, отменить", f"cancel_yes:{client_b1}"),
             (texts.CANCEL_NO, f"cancel_no:{client_b1}"),
         ]), None),
        ("33_client_empty", texts.CLIENT_NO_BOOKINGS,
         inline_keyboard([(texts.CLIENT_BOOK, "book")]), None),
        # Stage 5.2: расписание — выходной, день без перерыва, некруглые часы.
        ("34_day_off_card", *admin.schedule_day_screen(db, 6), None),
        ("35_day_no_break", *admin.schedule_day_screen(db, 3), None),
        ("36_week_nonround", week_schedule_text(db_nonround),
         week_schedule_keyboard(db_nonround), None),
    ]
    # Защита от неверного демо-данных: 35_day_no_break обязан быть без перерыва.
    no_break_text = next(t for n, t, _, _ in screens if n == "35_day_no_break")
    assert texts.SCHEDULE_NO_BREAK in no_break_text, \
        "35_day_no_break: нет «Без перерыва» — проверь set_schedule"
    assert "Перерыв:" not in no_break_text, \
        "35_day_no_break: день должен быть без перерыва"

    # Компактный UI (Stage 4.2): ориентиры длины caption для demo-сценариев.
    caption_targets = {
        "02_day": 260,
        "17_conflicts_page1": 300,
        "18_conflicts_page2": 300,
        "19_day_long_data": 320,
        "21_day_many_blocks": 220,
    }
    images = []
    overflow: list = []
    for name, text, markup, photo in screens:
        path = OUT / f"{name}.png"
        limit = caption_targets.get(name, 1024)
        assert len(text) <= limit, f"{name}: caption {len(text)} > {limit}"
        images.append((name, render_screen(text, markup, photo=photo, out_path=path,
                                           overflow=overflow)))
        print(f"{path.name} · caption {len(text)} симв.")
    if overflow:
        for label, need, avail in overflow:
            print(f"OVERFLOW 390px: «{label}» — нужно {need}, доступно {avail}")
        raise SystemExit("кнопки обрезаются на 390 px")

    # Мобильный прогон 320 px: ключевые экраны + отдельный contact sheet.
    mobile_dir = OUT / "mobile"
    mobile_dir.mkdir(parents=True, exist_ok=True)
    mobile_names = {
        "01_panel", "02_day", "03_day_empty", "04_booking_card", "14_settings",
        "19_day_long_data", "21_day_many_blocks",
        "22_reschedule_dates", "23_manual_dates", "24_services_long", "26_manual_long",
        "08_conflict", "17_conflicts_page1", "18_conflicts_page2",
        "27_no_dates", "28_no_time",
        "29_client_bookings", "30_client_card", "31_client_confirm",
        "32_client_cancel", "33_client_empty",
        "06_week", "07_schedule_day", "34_day_off_card", "35_day_no_break",
        "36_week_nonround",
    }
    mobile_images = []
    overflow = []
    for name, text, markup, photo in screens:
        if name not in mobile_names:
            continue
        path = mobile_dir / f"{name}.png"
        mobile_images.append((name, render_screen(
            text, markup, photo=photo, out_path=path, phone_w=320, overflow=overflow)))
        print(f"mobile/{path.name} · 320 px")
    if overflow:
        for label, need, avail in overflow:
            print(f"OVERFLOW 320px: «{label}» — нужно {need}, доступно {avail}")
        raise SystemExit("кнопки обрезаются на 320 px")

    make_sheet(images, OUT / "contact_sheet.png")
    make_sheet(mobile_images, OUT / "contact_sheet_mobile.png", cols=3, thumb_w=220)


if __name__ == "__main__":
    main()
