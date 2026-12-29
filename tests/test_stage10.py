"""Stage 10: продуктовая доводка для одного мастера.

Контакты/адрес мастера в сообщениях и Mini App, политика и удаление данных,
управление своей записью из Mini App (перенос/отмена), стабильный UID/SEQUENCE
.ics при переносах, кнопка «Моя ссылка» в онбординге, возврат в панель,
выбор даты в Mini App мастера и единая палитра/контраст.
"""

from datetime import date as date_type, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

import admin
import config
import texts
from client import (
    client_delete_data_cancel,
    client_delete_data_confirm,
    client_delete_data_request,
    client_privacy,
)
from database import LOCAL_TZ, SalonDB, local_time, utc_now, service_quote
from day_widget import DAY_WIDGET_HTML
from keyboards import panel_keyboard
from test_webapp import BOT_TOKEN, CLIENT, MASTER, FakeBot, client_headers, first_slot, make_init_data, master_headers
from views import day_keyboard
from webapp import APP_HTML, create_app, render_page_html, render_privacy_html
from widget import WIDGET_HTML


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


def fsm(uid: int = CLIENT) -> FSMContext:
    return FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=uid, user_id=uid))


def message(text: str = "", user_id: int = CLIENT):
    return SimpleNamespace(text=text, from_user=SimpleNamespace(id=user_id), answer=AsyncMock())


def callback(data: str, user_id: int = CLIENT):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock(), delete=AsyncMock()),
        answer=AsyncMock(),
    )


async def start_client(env):
    client = TestClient(TestServer(env[3]))
    await client.start_server()
    return client


async def create_booking(env, client):
    database, service_id, _, _ = env
    day, start_time = first_slot(database, service_id)
    response = await client.post("/api/booking", headers=client_headers(), json={
        "service_id": service_id, "quote": service_quote(database.get_service(service_id)), "date": day, "time": start_time,
        "name": "Анна", "phone": "+79990000000",
    })
    assert response.status == 200, await response.text()
    return (await response.json())["booking"]


async def find_reschedule_slot(client, booking_id, current_start):
    info = await client.get(f"/api/my/reschedule?booking_id={booking_id}", headers=client_headers())
    assert info.status == 200
    info = await info.json()
    current = datetime.fromisoformat(current_start)
    for day in info["days"]:
        response = await client.get(
            f"/api/my/reschedule/slots?booking_id={booking_id}&date={day['date']}",
            headers=client_headers(),
        )
        assert response.status == 200
        slots = (await response.json())["slots"]
        for slot in slots:
            if datetime.fromisoformat(slot["start"]) != current:
                return slot
    raise AssertionError("не найден альтернативный слот для переноса")


# ------------------------------------------------------- контакты и тексты

def test_booking_card_has_end_time_and_master_contacts(env, monkeypatch):
    database, _, _, _ = env
    day, start_time = first_slot(database, 1)
    client_id = database.create_client(CLIENT, "Анна", "+79990000000")
    start = datetime.combine(date_type.fromisoformat(day), datetime.strptime(start_time, "%H:%M").time(), LOCAL_TZ)
    booking_id = database.create_booking(client_id, 1, start)
    booking = database.get_booking(booking_id)
    local_start = local_time(booking["start_at"])
    local_end = local_time(booking["end_at"])
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Москва, ул. Пример, 1")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/point")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna_nails")
    card = texts.booking_card(booking)
    assert f"{local_start:%H:%M}–{local_end:%H:%M}" in card
    assert "Адрес: Москва, ул. Пример, 1" in card
    assert "Карта: https://maps.example/point" in card
    assert "Связь с мастером: @anna_nails" in card
    monkeypatch.setattr(config, "MASTER_ADDRESS", "")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "")
    monkeypatch.setattr(config, "MASTER_CONTACT", "")
    plain = texts.booking_card(booking)
    assert "Адрес:" not in plain and "Карта:" not in plain


def test_client_card_has_escaped_contacts(env, monkeypatch):
    database, service_id, _, _ = env
    client_id = database.create_client(CLIENT, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, database.next_slots(service_id, limit=1)[0])
    booking = database.get_booking(booking_id)
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Ул. <b>Пример</b>, 1")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/?a=1&b=2")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna")
    card = texts.client_card(booking)
    assert "Адрес: Ул. &lt;b&gt;Пример&lt;/b&gt;, 1" in card
    assert "Связь: @anna" in card
    assert "Открыть карту" in card and "a=1&amp;b=2" in card


def test_render_page_html_injects_contacts_safely(monkeypatch):
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Ул. </script> 1")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/?a=1&b=2")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna")
    page = render_page_html()
    assert "'__MASTER_ADDRESS__'" not in page
    assert "</script> 1" not in page
    assert "<\\/script> 1" in page
    assert "https://maps.example/?a=1&b=2" in page
    assert "@anna" in page


def test_privacy_page_is_public_and_escaped(env, monkeypatch):
    monkeypatch.setattr(config, "MASTER_DISPLAY_NAME", "<b>Анна</b>")
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Москва, ул. Пример, 1")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/point?x=1&y=2")
    html_text = render_privacy_html()
    assert "Политика конфиденциальности" in html_text
    assert "/delete_data" in html_text
    assert "&lt;b&gt;Анна&lt;/b&gt;" in html_text and "<b>Анна</b>" not in html_text
    assert "Москва, ул. Пример, 1" in html_text and "@anna" in html_text
    assert "Открыть карту" in html_text and "https://maps.example/point?x=1&amp;y=2" in html_text
    assert "Политика конфиденциальности" in APP_HTML
    assert "pl.href='/privacy'" in APP_HTML


def test_design_tokens_contrast_and_compact_page():
    assert "--muted:#6F6157" in APP_HTML
    assert "📅 Выбрать дату" in APP_HTML
    assert "function masterCalendar()" in APP_HTML
    assert "calpop" in APP_HTML and "Предыдущий месяц" in APP_HTML and "Следующий месяц" in APP_HTML
    assert "pick.type='date'" not in APP_HTML
    assert "--salon-accent:#7A2E3F" in WIDGET_HTML
    assert "--salon-muted:#6F6157" in WIDGET_HTML
    assert "#7A2E3F" in DAY_WIDGET_HTML and "#6F6157" in DAY_WIDGET_HTML
    assert len(APP_HTML.encode("utf-8")) <= 100 * 1024


# ---------------------------------------------------- Mini App: моя запись

@pytest.mark.asyncio
async def test_my_reschedule_changes_time_and_updates_same_ics_event(env):
    database, _, bot, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    old_id = created["id"]
    assert created["ics"]["uid"] == f"booking-{old_id}@salon-booking-bot"
    assert created["ics"]["sequence"] == 0
    old_row = database.get_booking(old_id)
    slot = await find_reschedule_slot(client, old_id, old_row["start_at"])
    bot.send_message.reset_mock()
    response = await client.post("/api/my/reschedule", headers=client_headers(), json={
        "booking_id": old_id, "start": slot["start"],
    })
    assert response.status == 200, await response.text()
    new_booking = (await response.json())["booking"]
    assert new_booking["id"] != old_id
    assert new_booking["ics"]["uid"] == f"booking-{old_id}@salon-booking-bot"
    assert new_booking["ics"]["sequence"] == 1
    assert database.get_booking(old_id)["status"] == "cancelled"
    assert database.get_booking(new_booking["id"])["status"] == "active"
    link = database.conn.execute(
        "SELECT old_booking_id, new_booking_id FROM booking_reschedules"
    ).fetchone()
    assert (link["old_booking_id"], link["new_booking_id"]) == (old_id, new_booking["id"])
    call_args = [call.args for call in bot.send_message.await_args_list]
    assert any(args and args[0] == MASTER for args in call_args), "мастер уведомлён о переносе"
    assert any(args and args[0] == CLIENT and "Вы записаны" in args[1] for args in call_args)
    # повторный перенос продолжает цепочку: тот же UID, SEQUENCE=2
    second_slot = await find_reschedule_slot(client, new_booking["id"], database.get_booking(new_booking["id"])["start_at"])
    response = await client.post("/api/my/reschedule", headers=client_headers(), json={
        "booking_id": new_booking["id"], "start": second_slot["start"],
    })
    assert response.status == 200
    third = (await response.json())["booking"]
    assert third["ics"]["uid"] == f"booking-{old_id}@salon-booking-bot"
    assert third["ics"]["sequence"] == 2
    await client.close()


@pytest.mark.asyncio
async def test_my_reschedule_works_when_service_disabled(env):
    database, service_id, _, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    database.set_service_active(service_id, False)
    booking = database.get_booking(created["id"])
    slot = await find_reschedule_slot(client, created["id"], booking["start_at"])
    response = await client.post("/api/my/reschedule", headers=client_headers(), json={
        "booking_id": created["id"], "start": slot["start"],
    })
    assert response.status == 200, await response.text()
    new_row = database.get_booking((await response.json())["booking"]["id"])
    assert new_row["service_name"] == "Маникюр" and new_row["duration_min"] == 60
    await client.close()


@pytest.mark.asyncio
async def test_my_booking_endpoints_reject_foreign_and_cancelled(env):
    database, _, _, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    booking_id = created["id"]
    other_headers = {"X-Telegram-Init-Data": make_init_data(777)}
    for method, path, payload in (
        ("get", f"/api/my/reschedule?booking_id={booking_id}", None),
        ("get", f"/api/my/reschedule/slots?booking_id={booking_id}&date=2030-01-01", None),
        ("post", "/api/my/reschedule", {"booking_id": booking_id, "start": utc_now().isoformat()}),
        ("post", "/api/my/cancel", {"booking_id": booking_id}),
    ):
        if method == "get":
            response = await client.get(path, headers=other_headers)
        else:
            response = await client.post(path, headers=other_headers, json=payload)
        assert response.status == 404, path
    # чужие попытки не изменили запись
    assert database.get_booking(booking_id)["status"] == "active"
    # после отмены своей записью — 404 на повторные операции
    response = await client.post("/api/my/cancel", headers=client_headers(), json={"booking_id": booking_id})
    assert response.status == 200
    assert database.get_booking(booking_id)["status"] == "cancelled"
    response = await client.post("/api/my/cancel", headers=client_headers(), json={"booking_id": booking_id})
    assert response.status == 404
    response = await client.get(f"/api/my/reschedule?booking_id={booking_id}", headers=client_headers())
    assert response.status == 404
    await client.close()


@pytest.mark.asyncio
async def test_my_cancel_notifies_master_and_frees_slot(env):
    database, _, bot, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    booking_id = created["id"]
    old_start = database.get_booking(booking_id)["start_at"]
    bot.send_message.reset_mock()
    response = await client.post("/api/my/cancel", headers=client_headers(), json={"booking_id": booking_id})
    assert response.status == 200
    assert database.get_booking(booking_id)["status"] == "cancelled"
    assert any(call.args and call.args[0] == MASTER for call in bot.send_message.await_args_list)
    # слот снова доступен
    day = local_time(old_start).date()
    slots = database.available_slots(1, day)
    assert any(slot == datetime.fromisoformat(old_start) for slot in slots)
    await client.close()


@pytest.mark.asyncio
async def test_my_api_requires_init_data(env):
    client = await start_client(env)
    response = await client.get("/api/my/reschedule?booking_id=1")
    assert response.status == 401
    response = await client.post("/api/my/cancel", json={"booking_id": 1})
    assert response.status == 401
    await client.close()


# ----------------------------------------------- приватность и удаление данных

def test_delete_client_data_removes_only_this_client(env):
    database, service_id, _, _ = env
    first = database.upsert_client(CLIENT, "Анна", "+79990000000")
    second = database.upsert_client(200, "Мария", "+79990000001")
    # Ручной профиль с совпавшим телефоном не принадлежит подтверждённому Telegram ID.
    manual_same = database.create_client(None, "Анна", "+7 (999) 000-00-00")
    manual_other = database.create_client(None, "Светлана", "+79995550000")
    start = database.next_slots(service_id, limit=1)[0]
    first_booking = database.create_booking(first, service_id, start)
    moved = database.reschedule_booking(first_booking, start + timedelta(days=1))
    day2 = start.astimezone(LOCAL_TZ).date() + timedelta(days=2)
    second_booking = database.create_booking(second, service_id, database.available_slots(service_id, day2)[0])
    manual_booking = database.create_booking(manual_same, service_id, database.available_slots(service_id, day2)[2])
    other_booking = database.create_booking(manual_other, service_id, database.available_slots(service_id, day2)[4])
    assert database.reschedule_root_and_count(moved) == (first_booking, 1)
    active_before = database.active_bookings_for_deletion(CLIENT)
    assert {row["id"] for row in active_before} == {moved}
    deleted = database.delete_client_data(CLIENT)
    assert deleted == 1  # только подтверждённый Telegram-профиль
    assert database.get_client_by_tg(CLIENT) is None
    assert database.get_client(manual_same) is not None
    assert database.get_booking(first_booking) is None and database.get_booking(moved) is None
    assert database.get_booking(manual_booking) is not None
    assert database.conn.execute("SELECT COUNT(*) AS n FROM booking_reschedules").fetchone()["n"] == 0
    assert database.get_booking(second_booking)["status"] == "active"
    assert database.get_booking(other_booking)["status"] == "active"
    assert database.get_client(manual_other) is not None
    assert database.delete_client_data(CLIENT) == 0


@pytest.mark.asyncio
async def test_client_delete_data_handlers(env):
    database, service_id, _, _ = env
    client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
    booking_id = database.create_booking(client_id, service_id, database.next_slots(service_id, limit=1)[0])
    request_msg = message("/delete_data")
    await client_delete_data_request(request_msg, fsm(), MASTER)
    markup = request_msg.answer.await_args.kwargs["reply_markup"]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert callbacks == ["client_delete_yes", "client_delete_no"]
    cancel = callback("client_delete_no")
    await client_delete_data_cancel(cancel)
    cancel.message.edit_text.assert_awaited_once_with(texts.DELETE_DATA_CANCELLED)
    assert database.get_client_by_tg(CLIENT) is not None

    class DummyBot:
        def __init__(self):
            self.send_message = AsyncMock()

        async def __call__(self, method):
            return None

    bot = DummyBot()
    confirm = callback("client_delete_yes")
    await client_delete_data_confirm(confirm, fsm(), database, bot, MASTER)
    confirm.message.edit_text.assert_awaited_once_with(texts.DELETE_DATA_DONE)
    assert database.get_client_by_tg(CLIENT) is None
    assert database.get_booking(booking_id) is None
    # мастер уведомлён об освободившемся слоте
    assert any(call.args and call.args[0] == MASTER for call in bot.send_message.await_args_list)
    # повторное нажатие — данных уже нет
    again = callback("client_delete_yes")
    await client_delete_data_confirm(again, fsm(), database, bot, MASTER)
    again.message.edit_text.assert_awaited_once_with(texts.DELETE_DATA_EMPTY)


@pytest.mark.asyncio
async def test_client_privacy_command_uses_public_link(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    msg = message("/privacy")
    await client_privacy(msg, fsm(), MASTER)
    sent = msg.answer.await_args.args[0]
    assert "https://salon.example/privacy" in sent
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    msg = message("/privacy")
    await client_privacy(msg, fsm(), MASTER)
    assert texts.PRIVACY_TITLE in msg.answer.await_args.args[0]
    assert "https://" not in msg.answer.await_args.args[0]


# ------------------------------------------------- онбординг и навигация

def test_onboarding_done_has_copy_link_button(monkeypatch):
    database = SalonDB(":memory:", master_id=1)
    try:
        database.add_service("Маникюр", 2000, 60)
        database.set_schedule(0, True, "10:00", "19:00", None, None)
        monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
        _, markup = admin.onboarding_done_screen(database)
        callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
        assert "admin_link" in callbacks
        assert any(b.text == texts.ONBOARDING_COPY_LINK for row in markup.inline_keyboard for b in row)
    finally:
        database.close()


def test_panel_keyboard_open_app_button_only_with_url(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    markup = panel_keyboard()
    assert not any(getattr(b, "web_app", None) for row in markup.inline_keyboard for b in row)
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
    markup = panel_keyboard()
    web = [b for row in markup.inline_keyboard for b in row if getattr(b, "web_app", None)]
    assert len(web) == 1 and web[0].web_app.url == "https://salon.example/app/master"


@pytest.mark.asyncio
async def test_day_keyboard_and_day_pick_have_back_to_panel(monkeypatch):
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database = SalonDB(":memory:", master_id=1)
    try:
        database.add_service("Маникюр", 2000, 60)
        for weekday in range(7):
            database.set_schedule(weekday, True, "10:00", "19:00", None, None)
        day = utc_now().astimezone(LOCAL_TZ).date()
        callbacks = [b.callback_data for row in day_keyboard(database, day).inline_keyboard for b in row]
        assert "panel" in callbacks
        query = callback("admin_day_pick", user_id=MASTER)
        await admin.day_pick(query, fsm(MASTER))
        markup = query.message.edit_text.await_args.kwargs["reply_markup"]
        assert "panel" in [b.callback_data for row in markup.inline_keyboard for b in row]
    finally:
        database.close()


@pytest.mark.asyncio
async def test_privacy_page_http(env, monkeypatch):
    monkeypatch.setattr(config, "MASTER_DISPLAY_NAME", "Анна")
    client = await start_client(env)
    response = await client.get("/privacy")
    assert response.status == 200
    body = await response.text()
    assert "Политика конфиденциальности" in body
    assert "Анна" in body and "/delete_data" in body
    await client.close()


@pytest.mark.asyncio
async def test_my_active_bookings_lists_only_current_client(env):
    database, service_id, _, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    other = database.upsert_client(200, "Мария", "+79990000001")
    start = database.available_slots(service_id, local_time(database.get_booking(created["id"])["start_at"]).date() + timedelta(days=2))[0]
    other_booking = database.create_booking(other, service_id, start)
    response = await client.get("/api/my/active", headers=client_headers())
    assert response.status == 200
    bookings = (await response.json())["bookings"]
    assert [b["id"] for b in bookings] == [created["id"]]
    assert bookings[0]["service_name"] == "Маникюр" and bookings[0]["duration_min"] == 60
    assert bookings[0]["ics"]["uid"] == f"booking-{created['id']}@salon-booking-bot"
    assert bookings[0]["ics"]["sequence"] == 0
    response = await client.get("/api/my/active", headers={"X-Telegram-Init-Data": make_init_data(777)})
    assert (await response.json())["bookings"] == []
    assert database.get_booking(other_booking)["status"] == "active"
    await client.close()


@pytest.mark.asyncio
async def test_master_reschedule_api_reschedules_and_notifies_client(env):
    database, service_id, bot, _ = env
    client = await start_client(env)
    created = await create_booking(env, client)
    old_id = created["id"]
    old_row = database.get_booking(old_id)
    # клиент не может пользоваться мастерским API
    info_resp = await client.get(f"/api/day/reschedule?booking_id={old_id}", headers=client_headers())
    assert info_resp.status == 403
    info = await client.get(f"/api/day/reschedule?booking_id={old_id}", headers=master_headers())
    assert info.status == 200
    days = (await info.json())["days"]
    assert days
    chosen = None
    current = datetime.fromisoformat(old_row["start_at"])
    for day in days:
        slots_resp = await client.get(
            f"/api/day/reschedule/slots?booking_id={old_id}&date={day['date']}", headers=master_headers()
        )
        assert slots_resp.status == 200
        for slot in (await slots_resp.json())["slots"]:
            if datetime.fromisoformat(slot["start"]) != current:
                chosen = slot
                break
        if chosen:
            break
    assert chosen is not None
    bot.send_message.reset_mock()
    response = await client.post("/api/day/reschedule", headers=master_headers(), json={
        "booking_id": old_id, "start": chosen["start"],
    })
    assert response.status == 200, await response.text()
    payload = await response.json()
    assert payload["ok"] is True and payload["notification_failed"] is False
    new_id = payload["booking"]["id"]
    assert new_id != old_id
    assert database.get_booking(old_id)["status"] == "cancelled"
    assert database.get_booking(new_id)["status"] == "active"
    assert payload["booking"]["ics"]["uid"] == f"booking-{old_id}@salon-booking-bot"
    assert payload["booking"]["ics"]["sequence"] == 1
    assert any(call.args and call.args[0] == CLIENT for call in bot.send_message.await_args_list)
    await client.close()


@pytest.mark.asyncio
async def test_invite_active_booking_has_id_for_manage(env):
    database, service_id, _, _ = env
    database.upsert_client(CLIENT, "Анна", "+79990000000")
    now = utc_now()
    cursor = database.conn.execute(
        "INSERT INTO bookings(master_id, client_id, service_id, start_at, end_at, status, source, created_at,"
        " service_name_snapshot, service_price_snapshot, service_duration_min_snapshot)"
        " VALUES (?, ?, ?, ?, ?, 'done', 'link', ?, 'Маникюр', 2000, 60)",
        (MASTER, database.get_client_by_tg(CLIENT)["id"], service_id,
         (now - timedelta(days=22)).isoformat(timespec="seconds"),
         (now - timedelta(days=21)).isoformat(timespec="seconds"), now.isoformat(timespec="seconds")),
    )
    old_id = cursor.lastrowid
    client_id = database.get_client_by_tg(CLIENT)["id"]
    booking_id = database.create_booking(client_id, service_id, database.next_slots(service_id, limit=1)[0])
    client = await start_client(env)
    response = await client.get(f"/api/invite?token={old_id}", headers=client_headers())
    payload = await response.json()
    assert payload["active_booking"]["id"] == booking_id
    await client.close()
