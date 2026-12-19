"""Локальный демо-запуск Mini App без Telegram-поллинга.

Поднимает webapp.py на 127.0.0.1:8080 с отдельной базой demo.db и
демонстрационными данными. Боевая авторизация не ослабляется: initData
подписывается настоящим BOT_TOKEN из локального .env (как это делает Telegram),
подпись живёт только в URL на localhost и никуда не копируется.

Запуск:  python local_demo/run_demo.py
Стоп:    Ctrl+C
"""

import asyncio
import hashlib
import hmac
import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from aiohttp import web

import config
from database import LOCAL_TZ, SalonDB, db_time, utc_now
from scheduler import process_pending
from webapp import create_app

DB_PATH = Path(__file__).parent / "demo.db"
DEMO_TG_ID = 777001


def pick_port() -> int:
    """Порт из DEMO_PORT, иначе 8080, а если занят — первый свободный выше."""
    import os
    import socket

    start = int(os.getenv("DEMO_PORT", "8080"))
    for port in range(start, start + 50):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"Нет свободного порта в диапазоне {start}-{start + 49}")


class StubBot:
    """Бот-заглушка: сообщения печатаются в консоль, в Telegram ничего не уходит."""

    async def send_message(self, chat_id, text, **kwargs):
        print(f"\n=== Бот -> {chat_id} ===\n{text}\n")

    async def __call__(self, method):
        return SimpleNamespace(message_id=1)


def sign_init_data(user: dict) -> str:
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAlocaldemo",
        "user": json.dumps(user, ensure_ascii=False),
    }
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    # Как в Telegram: initData приходит в хэше страницы, JS шлёт его заголовком.
    return "tgWebAppData=" + quote(urlencode(pairs), safe="")


def seed(db: SalonDB) -> tuple[int, int, int]:
    manicure = db.add_service("Маникюр", 2000, 60)
    pedicure = db.add_service("Педикюр", 2500, 90)
    old_design = db.add_service("Дизайн ногтей (старый прайс)", 500, 30)
    vip_day = db.add_service("VIP-день", 9000, 600)  # не помещается в рабочий день
    for weekday in range(7):
        db.set_schedule(weekday, True, "10:00", "19:00", "14:00", "14:30")

    now = utc_now()
    # Активная запись на ближайший свободный слот — видна на экране дня мастера.
    client_active = db.create_client(DEMO_TG_ID, "Алёна Демо", "+79990000001")
    slot = db.next_slots(manicure, limit=1, now=now)[0]
    db.create_booking(client_active, manicure, slot, source="link", now=now)

    # Завершённые визиты 22 дня назад — по ним планировщик шлёт приглашения.
    def done_visit(client_id: int, service_id: int) -> int:
        end = now - timedelta(days=22)
        service = db.get_service(service_id)
        cursor = db.conn.execute(
            "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
            " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
            " VALUES (?, ?, ?, ?, ?, 'done', 'link', ?, ?, ?, ?)",
            (
                db.master_id, client_id, service_id,
                db_time(end - timedelta(minutes=service["duration_min"])), db_time(end), db_time(end),
                service["name"], service["price"], service["duration_min"],
            ),
        )
        return cursor.lastrowid

    # У каждого «прошлого» клиента свой tg_id — как в жизни: приглашение
    # привязано к конкретному Telegram-аккаунту, и ссылка подписывается под него.
    invite_ok = done_visit(db.create_client(777002, "Мария Демо", "+79990000002"), pedicure)
    invite_disabled = done_visit(db.create_client(777003, "Ольга Демо", "+79990000003"), old_design)
    invite_no_windows = done_visit(db.create_client(777004, "Вера Демо", "+79990000004"), vip_day)
    db.set_service_active(old_design, False)  # услуга из старой записи отключена
    return invite_ok, invite_disabled, invite_no_windows


async def main() -> None:
    if not config.BOT_TOKEN or not config.MASTER_ID:
        raise SystemExit("Заполните BOT_TOKEN и MASTER_ID в .env — нужны только локально.")
    DB_PATH.unlink(missing_ok=True)
    db = SalonDB(DB_PATH, master_id=config.MASTER_ID)
    invite_ok, invite_disabled, invite_no_windows = seed(db)
    bot = StubBot()

    client_qs = sign_init_data({"id": DEMO_TG_ID, "first_name": "Демо"})
    invite_qs = {
        invite_ok: sign_init_data({"id": 777002, "first_name": "Мария"}),
        invite_disabled: sign_init_data({"id": 777003, "first_name": "Ольга"}),
        invite_no_windows: sign_init_data({"id": 777004, "first_name": "Вера"}),
    }
    master_qs = sign_init_data({"id": config.MASTER_ID, "first_name": "Мастер"})
    port = pick_port()
    base = f"http://127.0.0.1:{port}"

    # Один тик планировщика: показывает отправку приглашений и тихие часы.
    print("=== Тик планировщика (приглашения после завершённых визитов) ===")
    await process_pending(bot, db, config.MASTER_ID)
    if db.reinvites_due(utc_now()):
        print("Часть приглашений отложена тихими часами 10:00-20:00 — это ожидаемо ночью.")

    app = create_app(bot, db, config.MASTER_ID, config.BOT_TOKEN)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()

    print(f"""
Локальное демо запущено: {base}  (база: {DB_PATH.name}, боевые данные не используются)

Откройте в браузере (лучше в мобильной эмуляции, F12 → Ctrl+Shift+M):

1) Новый клиент, запись через Mini App:
   {base}/app#{client_qs}

2) Повторное приглашение с готовыми окнами (услуга активна):
   {base}/app?invite={invite_ok}#{invite_qs[invite_ok]}

3) Приглашение с ОТКЛЮЧЁННОЙ услугой (выбор актуальной):
   {base}/app?invite={invite_disabled}#{invite_qs[invite_disabled]}

4) Приглашение БЕЗ свободных окон (услуга не помещается в рабочий день):
   {base}/app?invite={invite_no_windows}#{invite_qs[invite_no_windows]}

5) Экран дня мастера (записи, свободные окна, отмена записи мастером):
   {base}/app/master#{master_qs}

Ссылки действуют 24 часа (подпись initData). Перезапустите скрипт, чтобы получить свежие.
Остановка: Ctrl+C. Повторный запуск: python local_demo/run_demo.py (база пересоздаётся).
Другой порт: DEMO_PORT=8090 python local_demo/run_demo.py
""")
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()
        db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
