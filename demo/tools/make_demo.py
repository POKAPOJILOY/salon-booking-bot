"""Генерация демо-материалов Stage 11 на вымышленных данных.

Запуск из корня проекта:
    .venv/Scripts/python.exe demo/tools/make_demo.py

Используются только временная SQLite, StubBot, локальный aiohttp-сервер,
тестовая подпись initData и вымышленные имена/телефоны. Production-код,
production-база и реальные токены не затрагиваются.

Результат:
    demo/screenshots/01_client_booking_confirm.png
    demo/screenshots/02_client_booking_success.png
    demo/screenshots/03_client_active_list.png
    demo/screenshots/04_master_day.png
    demo/screenshots/05_master_calendar.png
    demo/screenshots/06_reschedule_confirm.png
    demo/screenshots/07_service_delete_confirm.png
    demo/demo.mp4
    demo/demo.gif
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, time as time_type, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from aiohttp import web
from playwright.sync_api import sync_playwright

import admin
import config
from database import LOCAL_TZ, SalonDB, utc_now
from local_demo.render_screens import render_screen
from webapp import create_app

TOKEN = "demo-bot-token-fictional"
MASTER = 100001
CLIENT_FLOW = 100002
CLIENT_VIDEO = 100003
OUT = ROOT / "demo"
SHOTS = OUT / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)


class StubBot:
    async def send_message(self, *args, **kwargs):
        return None

    async def __call__(self, method):
        return None


def make_init_data(user_id: int) -> str:
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAdemo",
        "user": json.dumps({"id": user_id, "first_name": "Демо"}, ensure_ascii=False),
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def build_database(path: Path):
    """Вымышленные услуги, расписание, записи и блокировки."""
    db = SalonDB(path, master_id=MASTER)
    s_manicure = db.add_service("Маникюр с покрытием", 2500, 90)
    s_pedicure = db.add_service("Педикюр", 3200, 90)
    s_strength = db.add_service("Укрепление и дизайн", 1800, 60)
    for weekday in range(7):
        db.set_schedule(weekday, True, "09:00", "20:00", "13:00", "13:30")

    now = utc_now()
    today = now.astimezone(LOCAL_TZ).date()
    demo_day = today + timedelta(days=1)

    def add(name: str, phone: str, service_id: int, day, hour: int, minute: int = 0,
            tg_id: int | None = None, source: str = "link"):
        start = datetime.combine(day, time_type(hour, minute), tzinfo=LOCAL_TZ)
        return db.create_client_with_booking(
            tg_id, name, phone, service_id, start, source=source, now=now - timedelta(hours=2)
        )

    # День мастера: две записи, перерыв из расписания и ручная блокировка.
    add("Ольга Петрова", "+7 900 000-00-01", s_manicure, demo_day, 10, tg_id=None, source="manual")
    add("Мария Иванова", "+7 900 000-00-02", s_pedicure, demo_day, 15, tg_id=None, source="link")
    db.add_block(demo_day, "17:00", "18:00", "Личные дела")

    # 15-е число следующего месяца — для выбора даты тапом в календаре и видео.
    first_next = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    calendar_day = first_next.replace(day=15)
    add("Ирина Волкова", "+7 900 000-00-03", s_manicure, calendar_day, 11)
    db.add_block(calendar_day, "16:00", "17:00", "Съёмка")

    return db, {
        "manicure": s_manicure,
        "pedicure": s_pedicure,
        "strength": s_strength,
        "demo_day": demo_day,
        "calendar_day": calendar_day,
    }


def start_server(app, port: int) -> threading.Thread:
    loop = asyncio.new_event_loop()

    def run():
        asyncio.set_event_loop(loop)

        async def serve():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", port)
            await site.start()
            await asyncio.Event().wait()

        loop.run_until_complete(serve())

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(0.8)
    return thread


def configure_demo() -> None:
    config.MASTER_DISPLAY_NAME = "Анна Соколова"
    config.MASTER_TAGLINE = "Маникюр и педикюр · уютная студия"
    config.MASTER_PHOTO_URL = ""
    config.MASTER_ADDRESS = "Москва, ул. Примерная, 12, студия 3"
    config.MASTER_MAP_URL = "https://example.org/demo-map"
    config.MASTER_CONTACT = "@demo_master"
    config.MASTER_DIRECTIONS = "Вход со двора, код 000# (демо)"


def open_calendar_next_15(page) -> None:
    page.locator("button.calbtn").click()
    page.wait_for_selector(".calpop")
    page.locator(".calpop button[aria-label='Следующий месяц']").click()
    page.locator(".calpop .cell", has_text="15").first.click()
    page.wait_for_timeout(400)


def make_screenshots(base: str, db: SalonDB, ids: dict, browser) -> None:
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, accept_downloads=True)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    client_hash = "tgWebAppData=" + quote(make_init_data(CLIENT_FLOW), safe="")
    master_hash = "tgWebAppData=" + quote(make_init_data(MASTER), safe="")

    # 01–02. Клиентская запись: подтверждение и успешная запись.
    page.goto(f"{base}/app#{client_hash}")
    page.wait_for_selector("h2:has-text('Выберите услугу')")
    page.locator("button.opt").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Выберите дату')")
    page.locator(".cal .cell:not([disabled])").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Выберите время')")
    page.locator(".tgrid .cell").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Проверьте детали')")
    page.locator("main input").nth(0).fill("Екатерина Смирнова")
    page.locator("main input").nth(1).fill("+7 900 000-00-10")
    page.evaluate("document.activeElement && document.activeElement.blur()")
    page.locator("h2").first.click()
    page.screenshot(path=str(SHOTS / "01_client_booking_confirm.png"), full_page=True)
    page.get_by_role("button", name="Подтвердить запись").click()
    page.wait_for_selector("h2:has-text('Вы записаны!')")
    page.screenshot(path=str(SHOTS / "02_client_booking_success.png"), full_page=True)

    # 03. Несколько активных записей: добавляем ещё две этому же клиенту.
    now = utc_now()
    today = now.astimezone(LOCAL_TZ).date()
    for offset, service_id, hour in (
        (3, ids["pedicure"], 14),
        (5, ids["strength"], 11),
    ):
        day = today + timedelta(days=offset)
        start = datetime.combine(day, time_type(hour, 0), tzinfo=LOCAL_TZ)
        db.create_client_with_booking(
            CLIENT_FLOW, "Екатерина Смирнова", "+7 900 000-00-10",
            service_id, start, source="link", now=now - timedelta(hours=2),
        )
    page.goto(f"{base}/app?again=1#{client_hash}")
    page.wait_for_selector("button:has-text('Мои записи (3)')")
    page.locator("button:has-text('Мои записи (3)')").click()
    page.wait_for_selector("h2:has-text('Активные записи')")
    page.screenshot(path=str(SHOTS / "03_client_active_list.png"), full_page=True)

    # 04. День мастера: записи, свободные окна, перерыв, блокировка.
    page.goto(f"{base}/app/master?date={ids['demo_day'].isoformat()}#{master_hash}")
    page.wait_for_selector(".bkcard")
    page.wait_for_timeout(250)
    height = page.evaluate("document.documentElement.scrollHeight")
    page.set_viewport_size({"width": 390, "height": max(844, height)})
    page.screenshot(path=str(SHOTS / "04_master_day.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})

    # 05. Тап-календарь.
    page.goto(f"{base}/app/master?date={ids['demo_day'].isoformat()}&cal=1#{master_hash}")
    page.wait_for_selector("button.calbtn")
    page.locator("button.calbtn").click()
    page.wait_for_selector(".calpop")
    page.wait_for_timeout(300)
    height = page.evaluate(
        "Math.max(document.documentElement.scrollHeight, document.body.scrollHeight, 1400)"
    )
    page.set_viewport_size({"width": 390, "height": height})
    page.wait_for_timeout(300)
    page.screenshot(path=str(SHOTS / "05_master_calendar.png"), full_page=False)
    page.set_viewport_size({"width": 390, "height": 844})

    # 06. Перенос записи: экран подтверждения «Было / Станет».
    page.goto(f"{base}/app/master?date={ids['demo_day'].isoformat()}&resched=1#{master_hash}")
    page.wait_for_selector(".bkcard:has-text('Ольга')")
    page.locator(".bkcard:has-text('Ольга')").first.click()
    page.get_by_role("button", name="Перенести запись").click()
    page.wait_for_selector("h2:has-text('Выберите дату')")
    page.locator(".cal .cell:not([disabled])").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector(".tgrid .cell")
    page.locator(".tgrid .cell").last.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Подтвердите перенос')")
    page.screenshot(path=str(SHOTS / "06_reschedule_confirm.png"), full_page=True)

    # 07. Подтверждение окончательного удаления услуги (Telegram-preview).
    service = db.get_service(ids["manicure"])
    service_text, service_markup = admin.service_delete_confirm_screen(service)
    render_screen(service_text, service_markup, out_path=str(SHOTS / "07_service_delete_confirm.png"))

    if errors:
        raise SystemExit(f"JS-ошибки на скриншотах: {errors}")
    ctx.close()
    print("OK: 7 скриншотов ->", SHOTS)


def make_video(base: str, ids: dict, browser, tmp_dir: Path) -> Path:
    ctx = browser.new_context(
        viewport={"width": 432, "height": 768},
        record_video_dir=str(tmp_dir),
        record_video_size={"width": 432, "height": 768},
        accept_downloads=True,
    )
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    master_hash = "tgWebAppData=" + quote(make_init_data(MASTER), safe="")
    client_hash = "tgWebAppData=" + quote(make_init_data(CLIENT_VIDEO), safe="")
    pause = page.wait_for_timeout

    # Мастерский день открывается.
    page.goto(f"{base}/app/master?date={ids['demo_day'].isoformat()}#{master_hash}")
    page.wait_for_selector(".bkcard")
    pause(1800)
    page.mouse.wheel(0, 260)
    pause(1000)
    page.mouse.wheel(0, -260)
    pause(500)

    # Выбор даты тапом: следующий месяц -> 15-е число.
    page.locator("button.calbtn").click()
    page.wait_for_selector(".calpop")
    pause(1300)
    page.locator(".calpop button[aria-label='Следующий месяц']").click()
    pause(1300)
    page.locator(".calpop .cell", has_text="15").first.click()
    page.wait_for_selector(".bkcard:has-text('Ирина')")
    pause(1800)

    # Открытие записи и перенос.
    page.locator(".bkcard:has-text('Ирина')").first.click()
    pause(1600)
    page.get_by_role("button", name="Перенести запись").click()
    page.wait_for_selector("h2:has-text('Выберите дату')")
    pause(1200)
    page.locator(".cal .cell:not([disabled])").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector(".tgrid .cell")
    pause(1200)
    page.locator(".tgrid .cell").last.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Подтвердите перенос')")
    pause(2000)
    page.get_by_role("button", name="Подтвердить перенос").click()
    page.wait_for_selector("button:has-text('Сегодня')")
    pause(1800)

    # Клиентская запись через Mini App.
    page.goto(f"{base}/app#{client_hash}")
    page.wait_for_selector("h2:has-text('Выберите услугу')")
    pause(1200)
    page.locator("button.opt").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Выберите дату')")
    pause(1000)
    page.locator(".cal .cell:not([disabled])").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Выберите время')")
    pause(1000)
    page.locator(".tgrid .cell").first.click()
    page.get_by_role("button", name="Продолжить").click()
    page.wait_for_selector("h2:has-text('Проверьте детали')")
    pause(1000)
    page.locator("main input").nth(0).fill("Елена Демидова")
    page.locator("main input").nth(1).fill("+7 900 000-00-11")
    pause(800)
    page.get_by_role("button", name="Подтвердить запись").click()
    page.wait_for_selector("h2:has-text('Вы записаны!')")
    pause(2600)

    if errors:
        raise SystemExit(f"JS-ошибки в видео: {errors}")
    ctx.close()
    webm = sorted(tmp_dir.glob("*.webm"), key=lambda p: p.stat().st_mtime)[-1]
    return webm


def convert_video(webm: Path) -> None:
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    mp4 = OUT / "demo.mp4"
    gif = OUT / "demo.gif"
    subprocess.run(
        [
            ffmpeg, "-y", "-i", str(webm),
            "-vf", "scale=720:1280:flags=lanczos,fps=30",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(mp4),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            ffmpeg, "-y", "-i", str(webm),
            "-vf",
            "fps=10,scale=360:-1:flags=lanczos,split[s0][s1];"
            "[s0]palettegen=max_colors=128[p];[s1][p]paletteuse=dither=bayer",
            str(gif),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f"OK: видео {mp4.name} ({mp4.stat().st_size // 1024} КБ), "
          f"{gif.name} ({gif.stat().st_size // 1024} КБ)")


def run() -> None:
    configure_demo()
    with tempfile.TemporaryDirectory(prefix="salon_demo_", ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        db, ids = build_database(tmp_path / "demo.db")
        port = free_port()
        config.WEBAPP_PUBLIC_URL = f"http://127.0.0.1:{port}"
        app = create_app(StubBot(), db, MASTER, TOKEN)
        start_server(app, port)
        base = f"http://127.0.0.1:{port}"

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            make_screenshots(base, db, ids, browser)
            video_dir = tmp_path / "video"
            video_dir.mkdir()
            webm = make_video(base, ids, browser, video_dir)
            browser.close()
        convert_video(webm)
        db.close()
    print("Готово.")


if __name__ == "__main__":
    run()
