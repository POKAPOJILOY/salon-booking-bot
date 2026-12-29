import asyncio
import logging
from contextlib import suppress

from aiogram import Bot, Dispatcher

import admin
import client
import config
from backup import AutoBackup, is_file_db
from config import BOT_TOKEN, DB_PATH, MASTER_ID
from database import SalonDB
from scheduler import scheduler_loop
from widget import handle_widget_update


def polling_updates(dp: Dispatcher) -> list[str]:
    return [*dp.resolve_used_update_types(), "widget_query"]


def _webapp_crashed(task: "asyncio.Task") -> None:
    """HTTP-сервер Mini App неожиданно завершился: лог и отключение WebApp-ссылок.

    Штатная остановка (cancel при shutdown бота) сбоем не считается.
    Все экраны читают config.WEBAPP_PUBLIC_URL динамически, поэтому после
    сброса новые сообщения строятся по текстовому fallback.
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        return
    logging.error("HTTP-сервер Mini App завершился с ошибкой: %s", exc, exc_info=exc)
    config.WEBAPP_PUBLIC_URL = ""


async def main() -> None:
    if not BOT_TOKEN or not MASTER_ID:
        raise SystemExit("Заполните BOT_TOKEN и MASTER_ID в файле .env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db = SalonDB(master_id=MASTER_ID)
    if config.DEMO_ENABLED and db.demo_has_real_clients():
        db.close()
        raise SystemExit("Для DEMO_ENABLED используйте отдельную пустую базу и отдельного Telegram-бота")
    if not config.DEMO_ENABLED:
        # Legacy demo_mode не должен переноситься в коммерческое окружение.
        # Ничего не удаляем автоматически по имени или телефону.
        if db.conn.execute("SELECT 1 FROM demo_entities WHERE master_id = ? LIMIT 1", (MASTER_ID,)).fetchone():
            db.close()
            raise SystemExit("Демо-база не может быть запущена как production")
        if db.get_master()["demo_mode"]:
            db.close()
            raise SystemExit("В базе активен старый демо-режим. Проверьте копию базы перед отключением; автоматического удаления нет.")
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(admin.router)
    if not config.DEMO_ENABLED:
        dp.include_router(client.router)
    dp.update.register(handle_widget_update)
    # Автобэкапы только для файловой БД; :memory: (тесты) не копируется.
    backup_runner = AutoBackup(DB_PATH) if is_file_db(DB_PATH) else None
    task = asyncio.create_task(scheduler_loop(bot, db, MASTER_ID, backup_runner=backup_runner))
    webapp_task = None
    if config.WEBAPP_PUBLIC_URL:
        import webapp

        webapp_task = asyncio.ensure_future(
            webapp.run(bot, db, MASTER_ID, BOT_TOKEN, config.WEBAPP_PORT)
        )
        webapp_task.add_done_callback(_webapp_crashed)
    try:
        await dp.start_polling(
            bot, db=db, master_id=MASTER_ID, allowed_updates=polling_updates(dp)
        )
    finally:
        task.cancel()
        if webapp_task:
            webapp_task.cancel()
            with suppress(asyncio.CancelledError):
                await webapp_task
        with suppress(asyncio.CancelledError):
            await task
        await bot.session.close()
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
