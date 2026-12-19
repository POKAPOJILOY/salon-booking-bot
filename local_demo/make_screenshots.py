"""Playwright-проверка Stage 2: проходит сценарии демо в браузере (Edge),
сохраняет скриншоты в local_demo/screenshots и печатает ошибки консоли/сети.

Требует запущенного local_demo/run_demo.py (нужна его demo.db).
"""

import hashlib
import hmac
import json
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright

import config

OUT = Path(__file__).parent / "screenshots"
OUT.mkdir(exist_ok=True)
BASE = "http://127.0.0.1:8080"
DEMO_TG_ID = 777001

console_problems = []


def sign(user: dict) -> str:
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAlocaldemo",
        "user": json.dumps(user, ensure_ascii=False),
    }
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return "tgWebAppData=" + quote(urlencode(pairs), safe="")


CLIENT_QS = sign({"id": DEMO_TG_ID, "first_name": "Демо"})
MASTER_QS = sign({"id": config.MASTER_ID, "first_name": "Мастер"})

conn = sqlite3.connect(Path(__file__).parent / "demo.db")
invites = {
    row[1]: row[0]
    for row in conn.execute(
        "SELECT b.id, c.name FROM bookings b JOIN clients c ON c.id = b.client_id"
        " WHERE b.status = 'done'"
    ).fetchall()
}
conn.close()
invite_ok = invites["Мария Демо"]
invite_disabled = invites["Ольга Демо"]
invite_nowindows = invites["Вера Демо"]

URLS = {
    "CLIENT": f"{BASE}/app#{CLIENT_QS}",
    "INVITE_OK": f"{BASE}/app?invite={invite_ok}#{sign({'id': 777002, 'first_name': 'Мария'})}",
    "INVITE_DISABLED": f"{BASE}/app?invite={invite_disabled}#{sign({'id': 777003, 'first_name': 'Ольга'})}",
    "INVITE_NOWINDOWS": f"{BASE}/app?invite={invite_nowindows}#{sign({'id': 777004, 'first_name': 'Вера'})}",
    "MASTER": f"{BASE}/app/master#{MASTER_QS}",
}


def attach(page, tag):
    page.on("console", lambda msg: console_problems.append(f"{tag} console.{msg.type}: {msg.text}")
            if msg.type in ("error", "warning") else None)
    page.on("requestfailed", lambda req: console_problems.append(f"{tag} requestfailed: {req.url}"))
    page.on("response", lambda resp: console_problems.append(f"{tag} HTTP {resp.status}: {resp.url}")
            if resp.status >= 400 else None)


def shot(page, name):
    page.screenshot(path=str(OUT / f"{name}.png"))
    print(f"screenshot: {name}.png")


def check_width(page, width):
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    status = "OK" if overflow <= 0 else f"ОШИБКА: горизонтальный скролл {overflow}px"
    print(f"  ширина {width}px: {status}")
    return overflow <= 0


widths_ok = True

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge")
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page = context.new_page()
    attach(page, "client")

    # --- 1. Новый клиент: полный путь до созданной записи ---
    print("Сценарий 1: новый клиент, полный путь")
    page.goto(URLS["CLIENT"])
    page.wait_for_selector("text=Выберите услугу")
    assert page.locator(".btn-primary").is_disabled(), "CTA должна быть выключена без выбора услуги"
    shot(page, "01_services_new_client")

    page.locator(".opt", has_text="Маникюр").click()
    assert not page.locator(".btn-primary").is_disabled()
    assert page.locator(".opt.on").count() == 1, "выбранная услуга должна подсвечиваться"
    page.locator(".btn-primary").click()

    page.wait_for_selector(".cal .cell:not(.off):not([disabled])")
    page.wait_for_timeout(300)
    shot(page, "02_calendar")

    # Возврат назад: услуга не должна сброситься
    page.locator("button.back").click()
    page.wait_for_selector(".opt.on")
    print("  назад с даты: услуга осталась выбранной — OK")
    page.locator(".btn-primary").click()
    page.wait_for_selector(".cal .cell:not(.off):not([disabled])")

    page.locator(".cal .cell:not(.off):not([disabled])").first.click()
    page.wait_for_selector(".cal .cell.on")
    page.locator(".btn-primary").click()

    page.wait_for_selector(".tgrid .cell")
    page.wait_for_timeout(300)
    shot(page, "03_time_slots")
    page.locator(".tgrid .cell").first.click()
    page.wait_for_selector(".tgrid .cell.on")
    page.locator(".btn-primary").click()

    page.wait_for_selector("text=Проверьте детали")
    page.fill("input >> nth=0", "Демо Клиент")
    page.fill("input >> nth=1", "+79990000009")
    shot(page, "04_confirm")

    page.locator(".btn-primary", has_text="Подтвердить запись").click()
    page.wait_for_selector("text=Вы записаны!")
    page.wait_for_timeout(300)
    shot(page, "05_success")
    print("  запись создана — OK")

    # --- 2. Повторное приглашение: готовые окна ---
    print("Сценарий 2: реинвайт через готовое окно")
    page.goto(URLS["INVITE_OK"])
    page.wait_for_selector("text=Записаться снова")
    page.wait_for_selector(".opt .when")
    n_windows = page.locator(".opt .when").count()
    assert 1 <= n_windows <= 4, f"окон должно быть 1-4, получено {n_windows}"
    shot(page, "06_reinvite_windows")

    page.locator(".opt .when").first.click()
    page.locator(".btn-primary", has_text="Продолжить").click()
    page.wait_for_selector("text=Проверьте детали")
    # Имя и телефон подставлены из прошлого визита и остаются редактируемыми
    assert page.locator("input >> nth=0").input_value() == "Мария Демо"
    assert page.locator("input >> nth=1").input_value() == "+79990000002"
    print("  имя/телефон подставлены из прошлого визита — OK")
    shot(page, "07_reinvite_confirm")
    page.locator(".btn-primary", has_text="Подтвердить запись").click()  # без ручного редактирования
    page.wait_for_selector("text=Вы записаны!")
    shot(page, "08_reinvite_success")

    # Повторный заход по тому же приглашению: экран «уже есть запись», дубля нет.
    # Добавляем лишний query-параметр, иначе браузер считает переход на тот же URL
    # same-document навигацией и страница не перезагружается.
    page.goto(URLS["INVITE_OK"].replace("#", "&again=1#"))
    page.wait_for_selector("text=У вас уже есть запись")
    shot(page, "09_reinvite_already")
    conn = sqlite3.connect(Path(__file__).parent / "demo.db")
    n_active = conn.execute(
        "SELECT COUNT(*) FROM bookings WHERE status='active' AND client_id="
        "(SELECT id FROM clients WHERE tg_id=777002)"
    ).fetchone()[0]
    conn.close()
    assert n_active == 1, f"должна быть ровно 1 активная запись Марии, получено {n_active}"
    print("  повторный заход по приглашению: дубль не создан — OK")

    # --- 3. Приглашение с отключённой услугой ---
    print("Сценарий 3: отключённая услуга")
    page.goto(URLS["INVITE_DISABLED"])
    page.wait_for_selector("text=больше нет в прайсе")
    page.wait_for_timeout(300)
    shot(page, "10_invite_disabled_service")

    # --- 4. Приглашение без свободных окон ---
    print("Сценарий 4: нет свободных окон")
    page.goto(URLS["INVITE_NOWINDOWS"])
    page.wait_for_selector("text=Свободных окон нет")
    page.wait_for_timeout(300)
    shot(page, "11_invite_no_windows")

    # --- 4b. Недействительное приглашение ---
    print("Сценарий 4b: недействительное приглашение")
    page.goto(f"{BASE}/app?invite=999999#{CLIENT_QS}")
    page.wait_for_selector("text=Ссылка устарела")
    page.wait_for_timeout(300)
    shot(page, "11b_bad_invite")

    # --- 5. Рабочий день мастера ---
    print("Сценарий 5: день мастера — навигация")
    from database import SalonDB, local_time
    db = SalonDB(Path(__file__).parent / "demo.db", master_id=config.MASTER_ID)
    row = db.conn.execute(
        "SELECT start_at FROM bookings WHERE status='active' ORDER BY start_at LIMIT 1"
    ).fetchone()
    day = local_time(row["start_at"]).date().isoformat()
    db.close()
    master_day = URLS["MASTER"].replace("/app/master#", f"/app/master?date={day}#")
    page.goto(master_day)
    page.wait_for_selector(".mrow")
    page.wait_for_timeout(300)
    shot(page, "12_master_day")
    title_before = page.locator("h2").first.inner_text()
    page.locator(".nav button", has_text="Завтра").click()
    page.wait_for_function(
        "t => document.querySelector('h2') && document.querySelector('h2').textContent !== t",
        arg=title_before,
    )
    title_next = page.locator("h2").first.inner_text()
    assert title_next != title_before
    page.locator(".nav button", has_text="Вчера").click()
    page.wait_for_function(
        "t => document.querySelector('h2') && document.querySelector('h2').textContent !== t",
        arg=title_next,
    )
    assert page.locator("h2").first.inner_text() == title_before
    print("  переключение дат — OK")

    print("Сценарий 5b: отмена записи мастером")
    n_before = page.locator("button.mrow", has_text="Демо Клиент").count()
    page.locator("button.mrow", has_text="Демо Клиент").first.click()
    page.wait_for_selector("text=Телефон")
    shot(page, "13_master_booking_detail")
    page.locator(".card .btn-ghost", has_text="Отменить запись").click()
    page.wait_for_selector("text=Да, отменить")
    shot(page, "13b_master_cancel_confirm")
    page.locator(".danger", has_text="Да, отменить").click()
    page.wait_for_timeout(600)
    # У клиента две записи в этот день (seed + сценарий 1) — одна отменена, вторая осталась
    assert page.locator("button.mrow", has_text="Демо Клиент").count() == n_before - 1
    conn = sqlite3.connect(Path(__file__).parent / "demo.db")
    n_cancelled = conn.execute("SELECT COUNT(*) FROM bookings WHERE status='cancelled'").fetchone()[0]
    conn.close()
    assert n_cancelled == 1
    shot(page, "13c_master_after_cancel")
    print("  запись отменена, день обновился — OK")

    print("Сценарий 5c: ручная запись из свободного окна")
    page.locator("button.mrow.free").first.click()
    page.wait_for_selector(".sheet .opt")
    shot(page, "13d_master_sheet")
    page.locator(".sheet .opt", has_text="Маникюр").click()
    page.wait_for_selector(".sheet .tgrid .cell")
    page.locator(".sheet .tgrid .cell").first.click()
    page.fill(".sheet input >> nth=0", "Пётр Демо")
    page.fill(".sheet input >> nth=1", "+79990000010")
    shot(page, "13e_master_manual_form")
    page.locator(".sheet .btn-primary", has_text="Подтвердить запись").click()
    page.wait_for_selector("button.mrow:has-text('Пётр Демо')")
    shot(page, "13f_master_after_manual")
    conn = sqlite3.connect(Path(__file__).parent / "demo.db")
    src = conn.execute(
        "SELECT source FROM bookings WHERE client_id=(SELECT id FROM clients WHERE name='Пётр Демо')"
    ).fetchone()[0]
    conn.close()
    assert src == "manual", f"источник должен быть manual, получено {src}"
    print("  ручная запись создана (source=manual) и видна в дне — OK")

    print("Сценарий 5d: блокировка и удаление блока")
    page.locator(".cta-zone .btn-ghost", has_text="Заблокировать время").click()
    page.wait_for_selector(".sheet")
    page.locator(".sheet .nav button", has_text="Заблокировать").click()
    page.fill(".sheet input >> nth=0", "16:00")
    page.fill(".sheet input >> nth=1", "16:30")
    page.fill(".sheet input >> nth=2", '<img src=x onerror="window.__xss2=1">Личное')
    page.locator(".sheet .btn-primary", has_text="Заблокировать").click()
    page.wait_for_selector(".mrow.blk")
    assert page.evaluate("window.__xss2 === undefined"), "onerror в причине блока исполнился!"
    assert page.locator(".mrow.blk img").count() == 0
    assert "<img" in page.locator(".mrow.blk").first.inner_text()
    shot(page, "13g_master_block_listed")
    print("  причина блока с HTML отображается текстом — OK")
    page.locator(".mrow.blk").first.click()
    page.wait_for_selector("text=Удалить блок")
    page.locator(".danger", has_text="Удалить блок").click()
    page.wait_for_timeout(600)
    assert page.locator(".mrow.blk").count() == 0
    print("  блок создан и удалён — OK")

    print("Сценарий 5e: клиент не имеет доступа к master API")
    page.goto(f"{BASE}/app/master#{CLIENT_QS}")
    page.wait_for_selector("text=Этот раздел доступен только мастеру")
    shot(page, "13h_master_client_forbidden")
    print("  403 для клиента — OK")

    # --- 6. Ширины 320 / 360 / 390 ---
    print("Сценарий 6: проверка ширин")
    for w in (320, 360, 390):
        page.set_viewport_size({"width": w, "height": 844})
        page.goto(URLS["CLIENT"])
        page.wait_for_selector("text=Выберите услугу")
        widths_ok = check_width(page, w) and widths_ok
    page.set_viewport_size({"width": 390, "height": 844})

    # --- 7. Десктоп: центрированная мобильная колонка ---
    print("Сценарий 7: десктопный вид")
    desktop = browser.new_context(viewport={"width": 1280, "height": 900})
    dpage = desktop.new_page()
    attach(dpage, "desktop")
    dpage.goto(URLS["CLIENT"])
    dpage.wait_for_selector("text=Выберите услугу")
    dpage.wait_for_timeout(300)
    dpage.screenshot(path=str(OUT / "14_desktop.png"))
    print("screenshot: 14_desktop.png")
    desktop.close()

    # --- 8. Регрессия: HTML в названии услуги не исполняется ---
    print("Сценарий 8: HTML-инъекция в названии услуги")
    evil = '<img src=x onerror="window.__xss=1"><b>Хак</b>'
    conn = sqlite3.connect(Path(__file__).parent / "demo.db")
    cur = conn.execute(
        "INSERT INTO services(master_id, name, price, duration_min, is_active) VALUES (?, ?, 100, 30, 1)",
        (config.MASTER_ID, evil),
    )
    evil_id = cur.lastrowid
    conn.commit()
    page.goto(f"{BASE}/app?xss=1#{CLIENT_QS}")
    page.wait_for_selector("text=Хак")
    assert page.evaluate("window.__xss === undefined"), "onerror исполнился — инъекция!"
    n_imgs = page.locator(".list .opt img").count()
    assert n_imgs == 0, f"HTML из названия услуги создал элементы (img: {n_imgs})"
    text = page.locator(".list .opt", has_text="Хак").first.inner_text()
    assert "<img" in text, "разметка должна отображаться как обычный текст"
    print("  название с HTML отображается текстом, элементы не созданы, JS не исполнен — OK")
    conn.execute("DELETE FROM services WHERE id = ?", (evil_id,))
    conn.commit()
    conn.close()

    browser.close()

print()
if console_problems:
    print("ПРОБЛЕМЫ КОНСОЛИ/СЕТИ:")
    for problem in console_problems:
        print(" -", problem)
else:
    print("Консоль чистая, сетевых ошибок нет.")
print("Ширины 320/360/390:", "OK" if widths_ok else "ЕСТЬ ГОРИЗОНТАЛЬНЫЙ СКРОЛЛ")
