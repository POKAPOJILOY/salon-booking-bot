import asyncio
import logging
from datetime import datetime, time as day_time

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

import texts
from database import LOCAL_TZ, SalonDB, to_utc, utc_now
from keyboards import booking_actions

# Тихие часы: повторные приглашения клиентам отправляем только днём.
REINVITE_SEND_START = day_time(10, 0)
REINVITE_SEND_END = day_time(20, 0)


def _is_chat_not_found(exc: Exception) -> bool:
    # Постоянная недоставляемость (например, клиент удалил чат): ретраи бессмысленны.
    return isinstance(exc, TelegramBadRequest) and "chat not found" in str(exc).lower()


def reinvite_send_allowed(now: datetime) -> bool:
    local = to_utc(now).astimezone(LOCAL_TZ).time()
    return REINVITE_SEND_START <= local < REINVITE_SEND_END


async def send_reinvite(bot, booking, db: SalonDB) -> bool:
    from widget import send_reinvite_message

    return await send_reinvite_message(bot, db, booking)


async def process_pending(
    bot,
    db: SalonDB,
    master_id: int,
    now: datetime | None = None,
    reinvite_sender=None,
) -> None:
    now = now or utc_now()
    completed = db.complete_visits(now)
    if completed:
        from day_widget import safe_refresh_open_day

        await safe_refresh_open_day(bot, db, master_id)
    for kind in ("reminder24_sent", "reminder1_sent"):
        for booking in db.due_reminders(kind, now):
            template = (
                texts.reminder24_text(booking)
                if kind == "reminder24_sent"
                else texts.REMINDER_1
            )
            try:
                text = f"{template}\n\n{texts.booking_card(booking)}"
                await bot.send_message(
                    booking["tg_id"], text, reply_markup=booking_actions(booking["id"])
                )
            except TelegramForbiddenError:
                db.set_reinvite_opt_out_by_tg(booking["tg_id"])
                # Постоянная недоставляемость: opt_out ставится на приглашения,
                # а напоминание помечаем обработанным, чтобы не ретраить каждый цикл.
                logging.warning(
                    "Напоминание (%s) для записи %s недоставлено: бот заблокирован клиентом",
                    kind,
                    booking["id"],
                )
                db.mark_reminder_sent(booking["id"], kind)
            except Exception as exc:
                if _is_chat_not_found(exc):
                    logging.warning(
                        "Напоминание (%s) для записи %s недоставляемо: %s", kind, booking["id"], exc
                    )
                    db.mark_reminder_sent(booking["id"], kind)
                else:
                    logging.exception("Не удалось отправить напоминание для записи %s", booking["id"])
            else:
                db.mark_reminder_sent(booking["id"], kind)
    sender = reinvite_sender or (lambda current_bot, row: send_reinvite(current_bot, row, db))
    for booking in db.reinvites_due(now):
        # В тихие часы приглашение не отправляем и не помечаем: оно остаётся
        # в списке должников и уйдёт в ближайшее разрешённое время.
        # Демо-приглашения идут сразу — их запускает сам мастер.
        if not booking["demo_mode"] and not reinvite_send_allowed(now):
            continue
        try:
            sent = await sender(bot, booking)
        except TelegramForbiddenError:
            db.set_reinvite_opt_out_by_tg(booking["tg_id"])
        except Exception as exc:
            if _is_chat_not_found(exc):
                # Помечаем как обработанное, чтобы не слать каждую минуту;
                # это не пользовательский отказ — opt_out не трогаем.
                logging.warning(
                    "Приглашение для записи %s недоставляемо: %s", booking["id"], exc
                )
                with db.transaction() as conn:
                    conn.execute("UPDATE bookings SET reinvite_sent = 1 WHERE id = ?", (booking["id"],))
            else:
                logging.exception("Не удалось отправить приглашение для записи %s", booking["id"])
        else:
            if sent:
                with db.transaction() as conn:
                    conn.execute("UPDATE bookings SET reinvite_sent = 1 WHERE id = ?", (booking["id"],))


async def scheduler_tick(bot, db: SalonDB, master_id: int, backup_runner=None) -> None:
    """Одна итерация планировщика: напоминания/reinvites и, если наступил
    срок, резервная копия. Сбой бэкапа не влияет на уведомления и наоборот."""
    try:
        await process_pending(bot, db, master_id)
    except Exception:
        logging.exception("Ошибка фоновой обработки записей")
    if backup_runner is not None:
        try:
            await backup_runner.backup_if_due()
        except Exception:
            logging.exception("Ошибка резервного копирования")


async def scheduler_loop(bot, db: SalonDB, master_id: int, backup_runner=None) -> None:
    while True:
        await scheduler_tick(bot, db, master_id, backup_runner)
        await asyncio.sleep(60)
