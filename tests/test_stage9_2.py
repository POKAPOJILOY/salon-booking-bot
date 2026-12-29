"""Stage 9.2: точечные bugfix'и.

1. TelegramForbiddenError при напоминании: opt_out + пометка обработанным
   (без бесконечных ретраев), чужие ошибки не останавливают очередь.
2. Перенос записи после мягкого отключения услуги: снимки SB-11 сохранены,
   перенос разрешён и клиенту, и мастеру; новая запись на отключённую услугу
   по-прежнему невозможна.
3. Форма блокировки Mini App сохраняет start/end/reason при перерисовке.
4. Sticky-зона мастера скрывается при открытой форме, контент не перекрывается.
5. demo_client перехватывает SlotUnavailable без фоновой задачи и частичных данных.
6. cleanup_demo_data не удаляет демо-услугу, на которую ссылаются реальные записи.
7. add_block: проверка конфликта и INSERT атомарны (BEGIN IMMEDIATE).
8. validate_init_data отклоняет auth_date из будущего (> 60 секунд).
"""

import contextlib
import hashlib
import hmac
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramForbiddenError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, EditMessageCaption, EditMessageText

import admin
import client as client_module
import demo as demo_module
import texts
from database import LOCAL_TZ, SalonDB, SlotUnavailable, db_time, utc_now
from demo import cleanup_demo_data
from scheduler import process_pending
from test_stage4 import DummySession, click, edited_texts
from webapp import APP_HTML, validate_init_data


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    yield database, service_id
    database.close()


@pytest.fixture
def harness():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    session = DummySession()
    bot = Bot("1:TEST", session=session)
    dp = Dispatcher(storage=MemoryStorage())
    admin.router._parent_router = None
    client_module.router._parent_router = None
    dp.include_router(admin.router)
    dp.include_router(client_module.router)
    admin._panel_messages.clear()
    yield database, service_id, bot, session, dp
    admin.router._parent_router = None
    client_module.router._parent_router = None
    admin._panel_messages.clear()
    database.close()


def tomorrow():
    return (utc_now() + timedelta(days=1)).astimezone(LOCAL_TZ).date()


def at(day, hour, minute=0):
    return datetime.combine(day, datetime.min.time(), tzinfo=LOCAL_TZ) + timedelta(hours=hour, minutes=minute)


def booking_at(database, service_id, tg_id, moment, name="Анна"):
    client_id = database.upsert_client(tg_id, name, f"+79990000{tg_id % 1000:03d}")
    return database.create_booking(client_id, service_id, moment)


def last_edit_markup(session):
    edits = [
        call for call in session.calls
        if isinstance(call, (EditMessageText, EditMessageCaption)) and call.reply_markup
    ]
    return edits[-1].reply_markup


def answers(session):
    return [call.text or "" for call in session.calls if isinstance(call, AnswerCallbackQuery)]


# ------------------------------------------------------------ 1. Forbidden

class ForbiddenBot:
    def __init__(self, fail_for=None):
        self.calls = []
        self.fail_for = fail_for  # chat_id, которым отвечаем блокировкой

    async def send_message(self, chat_id, text, **kwargs):
        self.calls.append(chat_id)
        if self.fail_for is None or chat_id == self.fail_for:
            raise TelegramForbiddenError(
                method=SimpleNamespace(), message="Forbidden: bot was blocked by the user"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,tick_offset",
    [("reminder24_sent", timedelta(hours=23)), ("reminder1_sent", timedelta(minutes=30))],
)
async def test_forbidden_marks_reminder_processed_once(db, kind, tick_offset):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start, now=start - timedelta(hours=25))
    bot = ForbiddenBot()
    await process_pending(bot, database, 1, now=start - tick_offset)
    assert database.get_client_by_tg(100)["reinvite_opt_out"] == 1
    assert database.get_booking(booking_id)[kind] == 1
    await process_pending(bot, database, 1, now=start - tick_offset)
    assert bot.calls.count(100) == 1, "без бесконечных ретраев заблокированному клиенту"


@pytest.mark.asyncio
async def test_forbidden_one_client_does_not_stop_others(db):
    database, service_id = db
    dead_client = database.upsert_client(100, "Анна", "+79990000000")
    ok_client = database.upsert_client(200, "Мария", "+79990000001")
    slots = database.next_slots(service_id, limit=8)
    start = slots[0]
    later = next(s for s in slots if s >= start + timedelta(hours=1))
    dead_id = database.create_booking(dead_client, service_id, start, now=start - timedelta(hours=25))
    ok_id = database.create_booking(ok_client, service_id, later, now=start - timedelta(hours=25))
    bot = ForbiddenBot(fail_for=100)
    # Тик от later: обе записи гарантированно в окне REMINDER_24, даже если
    # «через час» после start рабочий день уже закончился (флак по времени суток).
    await process_pending(bot, database, 1, now=later - timedelta(hours=23))
    assert database.get_booking(dead_id)["reminder24_sent"] == 1
    assert database.get_booking(ok_id)["reminder24_sent"] == 1
    assert 200 in bot.calls, "второй клиент получил напоминание"


@pytest.mark.asyncio
async def test_temporary_error_still_allows_retry(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start, now=start - timedelta(hours=25))
    calls = []

    class FlakyBot:
        async def send_message(self, chat_id, text, **kwargs):
            calls.append(chat_id)
            raise RuntimeError("network down")

    await process_pending(FlakyBot(), database, 1, now=start - timedelta(hours=23))
    assert database.get_booking(booking_id)["reminder24_sent"] == 0
    await process_pending(FlakyBot(), database, 1, now=start - timedelta(hours=23))
    assert calls.count(100) == 2, "временная ошибка — ретрай разрешён"


# ------------------------------------------- 2. Перенос при отключённой услуге

def test_reschedule_allowed_after_service_disabled(db):
    database, service_id = db
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    database.set_service_active(service_id, False)
    new_id = database.reschedule_booking(booking_id, at(day, 12))
    old = database.get_booking(booking_id)
    new = database.get_booking(new_id)
    assert old["status"] == "cancelled"
    assert new["status"] == "active"
    assert (new["service_name_snapshot"], new["service_price_snapshot"], new["service_duration_min_snapshot"]) == (
        "Маникюр", 2000, 60,
    )


def test_grid_for_disabled_service_only_with_internal_flag(db):
    database, service_id = db
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    database.set_service_active(service_id, False)
    # По умолчанию (новая запись, Mini App, reinvite) сетка пуста.
    assert database.available_slots(service_id, day) == []
    assert database.available_dates(service_id) == []
    # Внутренний перенос сетку получает.
    slots = database.available_slots(
        service_id, day, duration_min=60, exclude_booking_id=booking_id,
        allow_inactive_service=True,
    )
    assert slots, "перенос записи с отключённой услугой получает сетку"
    assert day in database.available_dates(
        service_id, duration_min=60, exclude_booking_id=booking_id,
        allow_inactive_service=True,
    )


def test_new_booking_on_disabled_service_still_rejected(db):
    database, service_id = db
    database.set_service_active(service_id, False)
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    with pytest.raises(ValueError):
        database.create_booking(client_id, service_id, at(tomorrow(), 12))


def test_reschedule_with_physically_missing_service_rejected(db, monkeypatch):
    database, service_id = db
    booking_id = booking_at(database, service_id, 100, at(tomorrow(), 10))
    monkeypatch.setattr(database, "get_service", lambda sid: None)
    with pytest.raises(ValueError):
        database.reschedule_booking(booking_id, at(tomorrow(), 12))
    assert database.get_booking(booking_id)["status"] == "active"


@pytest.mark.asyncio
async def test_client_reschedule_flow_with_disabled_service(harness):
    database, service_id, bot, session, dp = harness
    uid = 100
    day = tomorrow()
    booking_id = booking_at(database, service_id, uid, at(day, 10))
    database.set_service_active(service_id, False)

    await dp.feed_update(bot, click(f"reschedule:{booking_id}", user_id=uid), db=database, master_id=1)
    dates_markup = last_edit_markup(session)
    assert any(day.isoformat() in (b.callback_data or "") for row in dates_markup.inline_keyboard for b in row)

    await dp.feed_update(bot, click(f"date:{day.isoformat()}", user_id=uid), db=database, master_id=1)
    times = [
        b.text for row in last_edit_markup(session).inline_keyboard for b in row
        if b.callback_data and b.callback_data.startswith("time:")
    ]
    assert "12:00" in times

    await dp.feed_update(bot, click(f"time:{at(day, 12).isoformat()}", user_id=uid), db=database, master_id=1)
    assert database.get_booking(booking_id)["status"] == "active", "до подтверждения запись не тронута"
    await dp.feed_update(bot, click("reschedule_confirm", user_id=uid), db=database, master_id=1)

    assert database.get_booking(booking_id)["status"] == "cancelled"
    new = database.conn.execute(
        "SELECT * FROM bookings WHERE client_id = ? AND status = 'active'",
        (database.get_booking(booking_id)["client_id"],),
    ).fetchone()
    assert new["service_name_snapshot"] == "Маникюр"
    assert new["service_duration_min_snapshot"] == 60


@pytest.mark.asyncio
async def test_admin_reschedule_flow_with_disabled_service(harness):
    database, service_id, bot, session, dp = harness
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    database.set_service_active(service_id, False)

    await dp.feed_update(bot, click(f"admin_reschedule:{booking_id}"), db=database, master_id=1)
    dates_markup = last_edit_markup(session)
    assert any(day.isoformat() in (b.callback_data or "") for row in dates_markup.inline_keyboard for b in row)

    await dp.feed_update(bot, click(f"admin_reschedule_date:{day.isoformat()}"), db=database, master_id=1)
    await dp.feed_update(bot, click(f"admin_reschedule_time:{at(day, 12).isoformat()}"), db=database, master_id=1)

    assert database.get_booking(booking_id)["status"] == "cancelled"
    new = database.conn.execute(
        "SELECT * FROM bookings WHERE client_id = ? AND status = 'active'",
        (database.get_booking(booking_id)["client_id"],),
    ).fetchone()
    assert new["service_name_snapshot"] == "Маникюр"


@pytest.mark.asyncio
async def test_client_cannot_reschedule_foreign_booking(harness):
    database, service_id, bot, session, dp = harness
    day = tomorrow()
    booking_id = booking_at(database, service_id, 100, at(day, 10))
    start_before = database.get_booking(booking_id)["start_at"]
    await dp.feed_update(bot, click(f"reschedule:{booking_id}", user_id=200), db=database, master_id=1)
    assert any(texts.BOOKING_NOT_FOUND in text for text in answers(session))
    booking = database.get_booking(booking_id)
    assert booking["status"] == "active"
    assert booking["start_at"] == start_before


# ------------------------------------ 3/4. Форма блокировки и sticky-зона

def test_block_form_preserves_input_in_state():
    for marker in (
        "start.oninput=()=>{sh.start=start.value}",
        "end.oninput=()=>{sh.end=end.value}",
        "reason.oninput=()=>{sh.reason=reason.value}",
        "sh.start=start;sh.end=end;sh.reason=reason;",
    ):
        assert marker in APP_HTML, f"форму блокировки не сохраняет ввод: {marker}"


def test_master_sticky_zone_hidden_when_sheet_open():
    assert "if(!M.sheet){" in APP_HTML, "глобальная кнопка скрывается при открытой форме"
    assert "app.style.paddingBottom=M.sheet?'0':" in APP_HTML, (
        "запас снизу против перекрытия контента sticky-зоной"
    )


# ------------------------------------------------------ 5. demo_client

@pytest.mark.asyncio
async def test_demo_client_without_free_window_alerts_and_stays_clean(db):
    database, service_id = db
    day = tomorrow()
    database.set_schedule(day.weekday(), False, "10:00", "19:00", None, None)
    query = SimpleNamespace(
        data="demo_client",
        message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        answer=AsyncMock(),
        from_user=SimpleNamespace(id=1),
    )
    tasks_before = set(demo_module._background_tasks)
    bookings_before = database.conn.execute("SELECT COUNT(*) AS n FROM bookings").fetchone()["n"]
    await admin.demo_client(query, database, bot=SimpleNamespace(), master_id=1)
    query.answer.assert_awaited_once()
    assert query.answer.await_args.kwargs.get("show_alert") is True
    assert "демо" in query.answer.await_args.args[0].lower()
    assert demo_module._background_tasks == tasks_before, "фоновая демо-задача не создана"
    bookings_after = database.conn.execute("SELECT COUNT(*) AS n FROM bookings").fetchone()["n"]
    assert bookings_after == bookings_before, "частично созданных демо-записей нет"
    clients = database.conn.execute(
        "SELECT COUNT(*) AS n FROM clients WHERE name LIKE '%(демо)%'"
    ).fetchone()["n"]
    assert clients == 0


# ------------------------------------------------------ 6. cleanup_demo_data

def test_cleanup_keeps_service_referenced_by_real_booking(db):
    database, service_id = db
    demo_service_id = database.add_service("Гель (демо)", 1500, 45, demo=True)
    demo_client = database.create_client(1, "Анна (демо)", "+79990000001", demo=True)
    real_client = database.create_client(1, "Ольга", "+79990000002")
    slots = database.next_slots(demo_service_id, limit=8)
    demo_booking = database.create_booking(demo_client, demo_service_id, slots[0])
    later = next(s for s in slots if s >= slots[0] + timedelta(minutes=45))
    real_booking = database.create_booking(real_client, demo_service_id, later)

    cleanup_demo_data(database)  # без sqlite3.IntegrityError

    assert database.get_booking(demo_booking) is None, "демо-записи удалены"
    real = database.get_booking(real_booking)
    assert real is not None
    assert real["service_id"] == demo_service_id
    assert (real["service_name_snapshot"], real["service_price_snapshot"], real["service_duration_min_snapshot"]) == (
        "Гель (демо)", 1500, 45,
    )
    service = database.get_service(demo_service_id)
    assert service is not None, "услуга с реальными записями сохранена"
    assert service["is_active"] == 0

    unused = database.add_service("Педикюр (демо)", 2500, 90, demo=True)
    cleanup_demo_data(database)
    assert database.get_service(unused) is None, "неиспользуемая демо-услуга удаляется"


# ------------------------------------------------------ 7. add_block атомарность

def _race_booking_vs_block(tmp_path, booking_first: bool):
    path = tmp_path / ("race_a.db" if booking_first else "race_b.db")
    db_booking = SalonDB(path, master_id=1)
    db_block = SalonDB(path, master_id=1)
    entered = threading.Event()
    proceed = threading.Event()
    results = {}
    try:
        service_id = db_booking.add_service("Маникюр", 2000, 60)
        for weekday in range(7):
            db_booking.set_schedule(weekday, True, "09:00", "20:00", None, None)
        day = tomorrow()
        start = at(day, 10)

        def do_booking():
            try:
                client_id = db_booking.upsert_client(100, "Анна", "+79990000000")
                results["booking"] = db_booking.create_booking(client_id, service_id, start)
            except Exception as exc:  # noqa: BLE001 — фиксируем для проверки
                results["booking_error"] = exc

        def do_block():
            try:
                results["block"] = db_block.add_block(day, "10:00", "12:00", "тест")
            except Exception as exc:  # noqa: BLE001
                results["block_error"] = exc

        first_db = db_booking if booking_first else db_block
        if booking_first:
            orig = SalonDB._insert_booking

            def patched(conn, *args, **kwargs):
                entered.set()
                assert proceed.wait(timeout=10)
                return orig(first_db, conn, *args, **kwargs)

            first_db._insert_booking = patched
        else:
            orig_tx = SalonDB.transaction

            @contextlib.contextmanager
            def patched_tx(self):
                with orig_tx(self) as conn:
                    entered.set()
                    assert proceed.wait(timeout=10)
                    yield conn

            first_db.transaction = lambda: patched_tx(first_db)

        first = threading.Thread(target=do_booking if booking_first else do_block)
        second = threading.Thread(target=do_block if booking_first else do_booking)
        first.start()
        assert entered.wait(timeout=10), "первый поток вошёл в транзакцию"
        second.start()
        proceed.set()
        first.join(10)
        second.join(10)
        assert not first.is_alive() and not second.is_alive()
    finally:
        db_booking.close()
        db_block.close()
        for leftover in tmp_path.glob("race_*"):
            leftover.unlink()
    return results


def test_add_block_and_booking_never_coexist(tmp_path):
    # Запись первой: блок обязан отклониться конфликтом.
    results = _race_booking_vs_block(tmp_path, booking_first=True)
    assert "booking" in results
    assert isinstance(results.get("block_error"), ValueError)
    # Блок первым: запись обязана отклониться занятым слотом.
    results = _race_booking_vs_block(tmp_path, booking_first=False)
    assert "block" in results
    assert isinstance(results.get("booking_error"), SlotUnavailable)


# ------------------------------------------------------ 8. auth_date из будущего

BOT_TOKEN = "stage92-test-token"


def make_init_data(auth_date, token=BOT_TOKEN):
    pairs = {
        "auth_date": str(int(auth_date)),
        "query_id": "AAtest",
        "user": json.dumps({"id": 100, "first_name": "Анна"}, ensure_ascii=False),
    }
    data_check = "\n".join(f"{key}={value}" for key, value in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def test_auth_date_from_future_rejected():
    assert validate_init_data(make_init_data(time.time() + 86400), BOT_TOKEN) is None


def test_auth_date_small_clock_skew_accepted():
    assert validate_init_data(make_init_data(time.time() + 59), BOT_TOKEN) is not None


def test_auth_date_current_accepted():
    assert validate_init_data(make_init_data(time.time()), BOT_TOKEN) is not None


def test_auth_date_expired_rejected():
    assert validate_init_data(make_init_data(time.time() - 86400 - 10), BOT_TOKEN) is None


def test_auth_date_bad_hmac_rejected():
    assert validate_init_data(make_init_data(time.time(), token="wrong-token"), BOT_TOKEN) is None
