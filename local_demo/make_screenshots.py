"""Проходит ключевые сценарии демо в браузере (Edge, мобильный viewport),
сохраняет скриншоты в local_demo/screenshots и печатает ошибки консоли/сети."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright

OUT = Path(__file__).parent / "screenshots"
OUT.mkdir(exist_ok=True)

urls = {}
for line in (Path(__file__).parent / "urls.txt").read_text(encoding="utf-8").splitlines():
    key, _, url = line.partition("|")
    urls[key] = url

console_problems = []


def attach(page, tag):
    page.on("console", lambda msg: console_problems.append(f"{tag} console.{msg.type}: {msg.text}")
            if msg.type in ("error", "warning") else None)
    page.on("requestfailed", lambda req: console_problems.append(f"{tag} requestfailed: {req.url}"))
    page.on("response", lambda resp: console_problems.append(f"{tag} HTTP {resp.status}: {resp.url}")
            if resp.status >= 400 else None)


def shot(page, name):
    page.screenshot(path=str(OUT / f"{name}.png"))
    print(f"screenshot: {name}.png")


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    context = browser.new_context(viewport={"width": 393, "height": 852}, is_mobile=True, has_touch=True)
    page = context.new_page()
    attach(page, "client")

    # 1. Новый клиент: выбор услуги
    page.goto(urls["CLIENT"])
    page.wait_for_selector("text=Выберите услугу")
    shot(page, "01_services_new_client")

    # 2. Выбор услуги -> календарь
    page.click("text=Маникюр · 2 000 ₽")
    page.wait_for_selector(".cal .chip:not(.off):not([disabled])")
    page.wait_for_timeout(300)
    shot(page, "02_calendar")

    # 3. Выбор даты -> время
    page.locator(".cal .chip:not(.off):not([disabled])").first.click()
    page.wait_for_selector(".chips .chip")
    page.wait_for_timeout(300)
    shot(page, "03_time_slots")

    # 4. Выбор времени -> подтверждение
    page.locator(".chips .chip").first.click()
    page.wait_for_selector("text=Проверьте детали")
    page.fill("input >> nth=0", "Демо Клиент")
    page.fill("input >> nth=1", "+79990000009")
    shot(page, "04_confirm")

    # 5. Запись -> успех
    page.click("button.cta")
    page.wait_for_selector("text=Вы записаны!")
    page.wait_for_timeout(300)
    shot(page, "05_success")

    # 6. Повторное приглашение (услуга активна) — сразу календарь
    page.goto(urls["INVITE_OK"])
    page.wait_for_selector("text=Пора обновить маникюр")
    page.wait_for_timeout(300)
    shot(page, "06_reinvite")

    # 7. Приглашение с отключённой услугой — выбор актуальной
    page.goto(urls["INVITE_DISABLED"])
    page.wait_for_selector("text=больше нет в прайсе")
    page.wait_for_timeout(300)
    shot(page, "07_invite_disabled_service")

    # 8. Экран дня мастера — день с записями
    import config
    from database import SalonDB, local_time
    db = SalonDB(Path(__file__).parent / "demo.db", master_id=config.MASTER_ID)
    row = db.conn.execute(
        "SELECT start_at FROM bookings WHERE status='active' ORDER BY start_at LIMIT 1"
    ).fetchone()
    day = local_time(row["start_at"]).date().isoformat()
    db.close()
    page.goto(urls["MASTER"].replace("/app/master#", f"/app/master?date={day}#"))
    page.wait_for_selector(".bk")
    page.wait_for_timeout(400)
    shot(page, "08_master_day")

    # 9. Отмена записи мастером — кнопки подтверждения
    page.locator(".bk").first.click()
    page.wait_for_selector("text=Оставить")
    shot(page, "09_master_cancel_confirm")
    page.click("text=Оставить")
    page.wait_for_timeout(300)

    browser.close()

print()
if console_problems:
    print("ПРОБЛЕМЫ КОНСОЛИ/СЕТИ:")
    for problem in console_problems:
        print(" -", problem)
else:
    print("Консоль чистая, сетевых ошибок нет.")
