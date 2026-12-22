"""Stage 11: окончательное удаление услуг из прайса (мягкое в БД),
читаемый список услуг, подтверждение удаления, панель Telegram
(«Записи» как WebApp, «Рабочая неделя») и новая подача дня мастера.
"""

from datetime import date as date_type
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage

import admin
import client as client_module
import config
import texts
from database import LOCAL_TZ, SalonDB, utc_now
from keyboards import panel_keyboard
from test_stage4 import DummySession, click
from test_webapp import BOT_TOKEN, CLIENT, MASTER, FakeBot, client_headers, master_headers
from webapp import APP_HTML, create_app, master_day_payload


@pytest.fixture
def db():
    database = SalonDB(":memory:", master_id=1)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", "13:00", "13:30")
    yield database, service_id
    database.close()


def callback(data, user_id=1):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(
            photo=None,
            edit_text=AsyncMock(),
            edit_caption=AsyncMock(),
            delete=AsyncMock(),
            answer=AsyncMock(),
        ),
        answer=AsyncMock(),
    )


def edited_text(query):
    call = query.message.edit_text.await_args or query.message.edit_caption.await_args
    args = call.args
    if args:
        return args[0]
    return call.kwargs.get("text") or call.kwargs.get("caption") or ""


def edited_markup(query):
    call = query.message.edit_text.await_args or query.message.edit_caption.await_args
    if call.args and len(call.args) > 1:
        return call.args[1]
    return call.kwargs.get("reply_markup")


def callbacks(markup):
    return [
        b.callback_data
        for row in markup.inline_keyboard
        for b in row
        if b.callback_data
    ]


def labels(markup):
    return [b.text for row in markup.inline_keyboard for b in row]


async def delete_service(query, database, service_id):
    """Полный путь: старый callback → подтверждение."""
    await admin.service_delete(query, database)
    await admin.service_delete_confirm(query, database)


# ------------------------------------------------- список и карточка услуг

def test_services_list_shows_only_active_without_off_marks(db):
    database, service_id = db
    hidden_id = database.add_service("Старая услуга", 1500, 45)
    database.set_service_active(hidden_id, False)
    text, markup = admin.services_screen(database)
    assert "выкл" not in text.lower()
    assert "выкл" not in " ".join(labels(markup)).lower()
    assert f"service_card:{service_id}" in callbacks(markup)
    assert f"service_card:{hidden_id}" not in callbacks(markup)
    assert all(f"service_card:{hidden_id}" != c for c in callbacks(markup))
    assert not any("Скрыт" in label or "Восстанов" in label or "Включить" in label for label in labels(markup))


def test_service_card_full_readable_and_no_restore(db):
    database, service_id = db
    service = database.get_service(service_id)
    text, markup = admin.service_card_screen(service)
    assert service["name"] in text
    assert "2 000 ₽" in text and "60 минут" in text
    assert f"service_delete:{service_id}" in callbacks(markup)
    assert f"service_toggle:{service_id}:False" not in callbacks(markup)
    assert not any("Включить" in label or "Восстанов" in label for label in labels(markup))


@pytest.mark.asyncio
async def test_long_and_html_like_names_are_readable_and_escaped(db):
    database, _ = db
    name = ("<b>Очень длинное название услуги "
            "с HTML-подобным текстом & символом</b>")[:100]
    long_id = database.add_service(name, 4500, 120)
    _, markup = admin.services_screen(database)
    button = next(b for b in (b for row in markup.inline_keyboard for b in row)
                  if b.callback_data == f"service_card:{long_id}")
    assert len(button.text) > 20 and "…" in button.text
    assert "4 500 ₽" not in button.text and "120" not in button.text
    card = texts.service_card(database.get_service(long_id))
    assert "&lt;b&gt;Очень" in card and "&amp;" in card and "<b>Очень" not in card
    import html as html_lib
    assert html_lib.escape(name) in card
    assert "4 500 ₽" in card and "120 минут" in card
    query = callback(f"service_delete:{long_id}")
    await admin.service_delete(query, database)
    confirm_text = edited_text(query)
    assert "&lt;b&gt;Очень" in confirm_text and "&amp;" in confirm_text
    assert "<b>" not in confirm_text
    assert "Удалить услугу “" in confirm_text


# ------------------------------------------------- подтверждение удаления

@pytest.mark.asyncio
async def test_delete_requires_confirmation_and_does_not_change_before(db):
    database, service_id = db
    query = callback(f"service_delete:{service_id}")
    await admin.service_delete(query, database)
    service = database.get_service(service_id)
    assert service["is_active"] == 1, "до подтверждения услуга остаётся активной"
    text = edited_text(query)
    assert f"Удалить услугу “{texts.esc(service['name'])}”?" in text
    assert "навсегда исчезнет из прайса" in text
    assert "Восстановить её через бота будет нельзя" in text
    assert "История и уже существующие записи сохранятся" in text
    markup = edited_markup(query)
    assert f"service_delete_confirm:{service_id}" in callbacks(markup)
    assert f"service_delete_cancel:{service_id}" in callbacks(markup)
    assert "Да, удалить навсегда" in labels(markup)
    assert "Отмена" in labels(markup)


@pytest.mark.asyncio
async def test_delete_cancel_changes_nothing_and_returns_card(db):
    database, service_id = db
    query = callback(f"service_delete:{service_id}")
    await admin.service_delete(query, database)
    cancel = callback(f"service_delete_cancel:{service_id}")
    await admin.service_delete_cancel(cancel, database)
    assert database.get_service(service_id)["is_active"] == 1
    card_text = edited_text(cancel)
    assert "Маникюр" in card_text
    assert f"service_card:{service_id}" in callbacks(edited_markup(cancel)) or (
        f"service_edit:name:{service_id}" in callbacks(edited_markup(cancel))
    )
    assert f"service_delete:{service_id}" in callbacks(edited_markup(cancel))


@pytest.mark.asyncio
async def test_delete_confirm_hides_from_list_soft_deletes_and_toasts(db):
    database, service_id = db
    query = callback(f"service_delete:{service_id}")
    await admin.service_delete(query, database)
    confirm = callback(f"service_delete_confirm:{service_id}")
    await admin.service_delete_confirm(confirm, database)
    service = database.get_service(service_id)
    assert service is not None, "строка услуги остаётся в БД"
    assert service["is_active"] == 0, "мягкое удаление через is_active"
    assert confirm.answer.await_args.args[0] == "Услуга удалена из прайса"
    assert f"service_card:{service_id}" not in callbacks(edited_markup(confirm))
    assert "Маникюр" not in edited_text(confirm)
    count = database.conn.execute("SELECT COUNT(*) AS n FROM services WHERE id = ?", (service_id,)).fetchone()["n"]
    assert count == 1, "физического DELETE FROM services нет"


@pytest.mark.asyncio
async def test_deleted_service_is_unavailable_for_new_bookings(db):
    database, service_id = db
    day = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    slots_before = database.available_slots(service_id, day, now=utc_now() - timedelta(hours=2))
    assert slots_before, "до удаления слоты есть"
    await delete_service(callback(f"service_delete:{service_id}"), database, service_id)
    assert database.available_slots(service_id, day, now=utc_now() - timedelta(hours=2)) == []
    assert database.available_dates(service_id, now=utc_now() - timedelta(hours=2)) == []
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    with pytest.raises(ValueError):
        database.create_booking(client_id, service_id, slots_before[0])


@pytest.mark.asyncio
async def test_existing_active_bookings_and_snapshots_survive_delete(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start)
    before = database.get_booking(booking_id)
    await delete_service(callback(f"service_delete:{service_id}"), database, service_id)
    after = database.get_booking(booking_id)
    assert after["status"] == "active"
    assert after["service_id"] == service_id
    for column in ("service_name_snapshot", "service_price_snapshot", "service_duration_min_snapshot"):
        assert after[column] == before[column]
    assert after["service_name_snapshot"] == "Маникюр"
    assert after["service_price_snapshot"] == 2000
    assert after["service_duration_min_snapshot"] == 60


@pytest.mark.asyncio
async def test_repeated_stale_and_unknown_callbacks_are_safe(db):
    database, service_id = db
    other_id = database.add_service("Педикюр", 2500, 90)
    await delete_service(callback(f"service_delete:{service_id}"), database, service_id)

    # повторное подтверждение уже удалённой услуги
    again = callback(f"service_delete_confirm:{service_id}")
    await admin.service_delete_confirm(again, database)
    assert again.answer.await_args.args[0] == "Услуга уже удалена из прайса"
    assert database.get_service(other_id)["is_active"] == 1

    # старый callback удаления уже удалённой
    stale = callback(f"service_delete:{service_id}")
    await admin.service_delete(stale, database)
    assert stale.answer.await_args.args[0] == "Услуга уже удалена из прайса"
    assert database.get_service(other_id)["is_active"] == 1

    # несуществующие и некорректные ID
    for data in (
        "service_delete:999999",
        "service_delete_confirm:999999",
        "service_delete_cancel:999999",
        "service_card:999999",
        "service_delete:abc",
        "service_delete_confirm:abc",
        "service_delete_cancel:abc",
        "service_toggle:abc:False",
    ):
        query = callback(data)
        handler = None
        if data.startswith("service_delete_confirm:"):
            handler = admin.service_delete_confirm
        elif data.startswith("service_delete_cancel:"):
            handler = admin.service_delete_cancel
        elif data.startswith("service_delete:"):
            handler = admin.service_delete
        elif data.startswith("service_card:"):
            handler = admin.service_card_open
        elif data.startswith("service_toggle:"):
            handler = admin.service_toggle
        await handler(query, database)
        assert database.get_service(other_id)["is_active"] == 1
    assert database.get_service(service_id)["is_active"] == 0


@pytest.mark.asyncio
async def test_foreign_master_callback_cannot_delete_service(db):
    database, service_id = db
    session = DummySession()
    bot = Bot("1:TEST", session=session)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    admin.router._parent_router = None
    client_module.router._parent_router = None
    dp.include_router(admin.router)
    admin._panel_messages.clear()
    try:
        await dp.feed_update(
            bot, click(f"service_delete_confirm:{service_id}", user_id=200),
            db=database, master_id=1,
        )
        assert database.get_service(service_id)["is_active"] == 1
        await dp.feed_update(
            bot, click(f"service_delete_confirm:{service_id}", user_id=1),
            db=database, master_id=1,
        )
        assert database.get_service(service_id)["is_active"] == 0
    finally:
        admin.router._parent_router = None
        client_module.router._parent_router = None
        admin._panel_messages.clear()


@pytest.mark.asyncio
async def test_pagination_does_not_break_after_delete(db):
    database, service_id = db
    extra = [database.add_service(f"Услуга {index}", 1000 + index, 30) for index in range(8)]
    assert len(database.list_services()) == 9
    _, markup = admin.services_screen(database, page=0)
    assert "svc_page:1" in callbacks(markup)
    _, page1 = admin.services_screen(database, page=1)
    assert "2/2" in labels(page1)
    assert admin.services_screen(database, page=99)[1] is not None

    # удаляем услугу со второй страницы
    deleted_id = extra[-1]
    await delete_service(callback(f"service_delete:{deleted_id}"), database, deleted_id)
    assert len(database.list_services()) == 8
    text, markup = admin.services_screen(database, page=1)
    assert "Страница" not in text, "после удаления страница схлопнулась и индекс ограничен"
    assert f"service_card:{deleted_id}" not in callbacks(markup)
    assert all("выкл" not in label.lower() for label in labels(markup))

    # удаляем ещё и проверяем, что пустой прайс не ломает экран
    for service in list(database.list_services()):
        database.delete_service(service["id"])
    text, markup = admin.services_screen(database, page=5)
    assert "Услуги" in text
    assert "service_add" in callbacks(markup)
    assert not any(c.startswith("service_card:") for c in callbacks(markup))


# ------------------------------------------------- панель мастера

def test_panel_bookings_webapp_and_fallback(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    markup = panel_keyboard()
    buttons = [b for row in markup.inline_keyboard for b in row]
    by_label = {b.text: b for b in buttons}
    assert "Рабочая неделя" in by_label
    assert "Расписание" not in by_label
    assert by_label["Рабочая неделя"].callback_data == "panel:schedule"
    assert by_label["Записи"].callback_data == "panel:bookings"
    assert not getattr(by_label["Записи"], "web_app", None)
    assert not any(getattr(b, "web_app", None) for b in buttons)

    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    markup = panel_keyboard()
    buttons = [b for row in markup.inline_keyboard for b in row]
    by_label = {b.text: b for b in buttons}
    assert by_label["Записи"].web_app.url == "https://salon.example/app/master"
    assert by_label["Записи"].callback_data is None
    web = [b for b in buttons if getattr(b, "web_app", None)]
    assert len(web) == 1


@pytest.mark.asyncio
async def test_old_bookings_callbacks_still_work(db):
    database, _ = db
    for data in ("panel:bookings", "admin_bookings"):
        query = callback(data)
        await admin.bookings(query, db=database, bot=None)
        assert query.message.edit_text.await_args is not None
        assert "Записи" in edited_text(query) or "Сегодня" in edited_text(query)
        assert f"admin_day:{utc_now().astimezone(LOCAL_TZ).date().isoformat()}" in callbacks(
            edited_markup(query)
        ) or any(c.startswith("admin_day:") for c in callbacks(edited_markup(query)))


# ------------------------------------------------- защита master API

@pytest.fixture
def env():
    database = SalonDB(":memory:", master_id=MASTER)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", None, None)
    bot = FakeBot()
    app = create_app(bot, database, MASTER, BOT_TOKEN)
    yield database, service_id, bot, app
    database.close()


@pytest.mark.asyncio
async def test_master_api_requires_valid_init_data_and_master_role(env):
    database, service_id, bot, app = env
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)).isoformat()
    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        start = database.next_slots(service_id, limit=1)[0]
        client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
        booking_id = database.create_booking(client_id, service_id, start, now=utc_now() - timedelta(hours=2))
        get_urls = [
            "/api/day",
            f"/api/day?date={day}",
            f"/api/day/reschedule?booking_id={booking_id}",
            f"/api/day/reschedule/slots?booking_id={booking_id}&date={day}",
        ]
        post_urls = [
            "/api/day/booking",
            "/api/day/cancel",
            "/api/day/block",
            "/api/day/unblock",
            "/api/day/reschedule",
        ]
        for url in get_urls:
            assert (await client.get(url)).status == 401
            assert (await client.get(url, headers=client_headers())).status == 403
        for url in post_urls:
            assert (await client.post(url, json={})).status == 401
            assert (await client.post(url, headers=client_headers(), json={})).status == 403
        response = await client.get(f"/api/day?date={day}", headers=master_headers())
        assert response.status == 200
        payload = await response.json()
        assert payload["date"] == day
        assert "today" in payload
    finally:
        await client.close()


# ------------------------------------------------- экран дня мастера

def test_master_day_screen_has_distinct_sections_and_cards():
    for marker in (
        "function masterCalendar()",
        "📅 Выбрать дату",
        "aria-label','Предыдущий месяц'",
        "aria-label','Следующий месяц'",
        "function msection(",
        "bkcard",
        "freecard",
        "breakcard",
        "blockcard",
        "bktime",
        "bkstart",
        "bkend",
        "bkclient",
        "bksvc",
        "bkprice",
        "Свободные окна",
        "Перерыв",
        "Блокировки",
        "Записать или заблокировать",
        "Ручная блокировка",
        "if(!M.sheet){",
        "app.style.paddingBottom=M.sheet?'0':",
    ):
        assert marker in APP_HTML, marker
    assert "mrow" not in APP_HTML.split("function renderMaster(){")[1].split("function bookingDetail(")[0]
    assert "insertAdjacentHTML" not in APP_HTML


def test_master_day_payload_has_booking_free_break_and_block(db):
    database, service_id = db
    day = (utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1))
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = datetime.combine(day, time(10, 0), tzinfo=LOCAL_TZ)
    booking_id = database.create_booking(client_id, service_id, start, now=utc_now() - timedelta(hours=3))
    block_id = database.add_block(day, "15:00", "16:00", "Обед")
    payload = master_day_payload(database, day, now=start - timedelta(hours=2))
    types = {item["type"] for item in payload["items"]}
    assert {"booking", "free", "break", "block"} <= types
    booking = next(item for item in payload["items"] if item["type"] == "booking")
    assert booking["id"] == booking_id
    assert booking["start"] == "10:00" and booking["end"] == "11:00"
    assert booking["client"] == "Анна"
    assert booking["service"] == "Маникюр"
    assert booking["duration_min"] == 60
    assert booking["price"] == texts.money(2000)
    block = next(item for item in payload["items"] if item["type"] == "block")
    assert block["id"] == block_id and block["reason"] == "Обед"
    brk = next(item for item in payload["items"] if item["type"] == "break")
    assert brk["start"] == "13:00" and brk["end"] == "13:30"
