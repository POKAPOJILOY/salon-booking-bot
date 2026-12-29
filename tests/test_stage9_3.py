"""Stage 9.3: онбординг мастера «Услуги → Расписание → Готово» и карточка
успешной записи с одиночным .ics (длительность, время UTC из снимков SB-11).

Онбординг не хранит флагов: шаг вычисляется из текущих данных (активные услуги,
рабочее расписание), поэтому повторный /start и возврат из редакторов просто
пересчитывают актуальный шаг.
"""

from datetime import date as date_type
from datetime import datetime, time as time_type, timedelta, timezone

import pytest
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import EditMessageText, SendMessage, SendPhoto
from aiohttp.test_utils import TestClient, TestServer

import admin
import client as client_module
import config
import texts
from admin import onboarding_done_screen, onboarding_needs, onboarding_screen
from database import LOCAL_TZ, SalonDB, local_time, service_quote
from test_stage4 import DummySession, click, edited_texts, incoming
from test_webapp import BOT_TOKEN, CLIENT, MASTER, client_headers, first_slot, make_init_data
from webapp import booking_ics, create_app

CLIENT_ID = 100


@pytest.fixture
def harness():
    """Пустая база: ни услуг, ни расписания — состояние нового мастера."""
    database = SalonDB(":memory:", master_id=1)
    session = DummySession()
    bot = Bot("1:TEST", session=session)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)
    admin.router._parent_router = None
    client_module.router._parent_router = None
    dp.include_router(admin.router)
    dp.include_router(client_module.router)
    admin._panel_messages.clear()
    yield database, bot, session, storage, dp
    admin.router._parent_router = None
    client_module.router._parent_router = None
    admin._panel_messages.clear()
    database.close()


def configure(database):
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "10:00", "19:00", None, None)
    return service_id


def sent_onboarding_texts(session):
    return [
        call.text for call in session.calls
        if isinstance(call, SendMessage) and "Настройка" in (call.text or "")
    ]


def last_send(session):
    sends = [call for call in session.calls if isinstance(call, SendMessage)]
    return sends[-1]


# ------------------------------------------------------------- онбординг

@pytest.mark.asyncio
async def test_configured_master_start_shows_panel_not_onboarding(harness):
    database, bot, session, _, dp = harness
    configure(database)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    photos = [call for call in session.calls if isinstance(call, SendPhoto)]
    assert len(photos) == 1
    assert sent_onboarding_texts(session) == []


@pytest.mark.asyncio
async def test_master_without_services_starts_with_services_step(harness):
    database, bot, session, _, dp = harness
    database.set_schedule(0, True, "10:00", "19:00", None, None)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    assert [call for call in session.calls if isinstance(call, SendPhoto)] == []
    text = last_send(session).text
    assert "шаг 1 из 3" in text
    assert "Услуг пока нет" in text
    callbacks = [
        b.callback_data for row in last_send(session).reply_markup.inline_keyboard
        for b in row if b.callback_data
    ]
    assert "service_add" in callbacks
    assert "onboarding:schedule" in callbacks


@pytest.mark.asyncio
async def test_master_with_service_without_schedule_gets_schedule_step(harness):
    database, bot, session, _, dp = harness
    database.add_service("Маникюр", 2000, 60)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    text = last_send(session).text
    assert "шаг 2 из 3" in text
    assert "не задано" in text


@pytest.mark.asyncio
async def test_onboarding_completes_to_done_screen(harness):
    database, bot, session, _, dp = harness
    database.add_service("Маникюр", 2000, 60)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    # «Далее» без расписания возвращает на тот же шаг расписания.
    await dp.feed_update(bot, click("onboarding"), db=database, master_id=1)
    assert "шаг 2 из 3" in edited_texts(session)[-1]
    database.set_schedule(0, True, "10:00", "19:00", None, None)
    await dp.feed_update(bot, click("onboarding"), db=database, master_id=1)
    done = edited_texts(session)[-1]
    assert "Настройка завершена" in done
    assert "Пн" in done  # рабочий день попал в резюме
    edits = [c for c in session.calls if isinstance(c, EditMessageText)]
    callbacks = [b.callback_data for row in edits[-1].reply_markup.inline_keyboard for b in row if b.callback_data]
    assert "panel" in callbacks
    # После настройки обычный /start снова показывает панель, без онбординга.
    before = len(sent_onboarding_texts(session))
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    assert [call for call in session.calls if isinstance(call, SendPhoto)]
    assert len(sent_onboarding_texts(session)) == before


@pytest.mark.asyncio
async def test_onboarding_back_navigation(harness):
    database, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    await dp.feed_update(bot, click("onboarding:schedule"), db=database, master_id=1)
    assert "шаг 2 из 3" in edited_texts(session)[-1]
    await dp.feed_update(bot, click("onboarding:services"), db=database, master_id=1)
    assert "шаг 1 из 3" in edited_texts(session)[-1]


@pytest.mark.asyncio
async def test_service_add_from_onboarding_keeps_fsm_and_recomputes(harness):
    database, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    await dp.feed_update(bot, click("service_add"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("Маникюр"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("2000"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("60"), db=database, master_id=1)
    assert database.list_services(), "услуга должна сохраниться через существующий FSM"
    # Возврат в меню пересчитывает состояние: услуги есть → шаг расписания.
    await dp.feed_update(bot, incoming("Меню"), db=database, master_id=1)
    assert "шаг 2 из 3" in last_send(session).text


@pytest.mark.asyncio
async def test_repeated_start_does_not_stick(harness):
    database, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    assert len(sent_onboarding_texts(session)) == 2


@pytest.mark.asyncio
async def test_client_start_has_no_onboarding(harness):
    database, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming("/start", user_id=CLIENT_ID), db=database, master_id=1)
    texts_sent = [call.text for call in session.calls if isinstance(call, SendMessage)]
    assert any(texts.WELCOME in text for text in texts_sent)
    assert not any("шаг 1 из 3" in text or "шаг 2 из 3" in text for text in texts_sent)


@pytest.mark.asyncio
async def test_client_without_services_gets_unavailable_state(harness, monkeypatch):
    """Без активных услуг клиент получает понятное состояние, а не пустой экран."""
    monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "")
    database, bot, session, _, dp = harness
    await dp.feed_update(bot, incoming(texts.CLIENT_BOOK, user_id=CLIENT_ID), db=database, master_id=1)
    assert last_send(session).text == texts.NO_SERVICES


@pytest.mark.asyncio
async def test_disabling_all_services_returns_master_to_step1(harness):
    database, bot, session, _, dp = harness
    service_id = configure(database)
    database.set_service_active(service_id, False)
    await dp.feed_update(bot, incoming("/start"), db=database, master_id=1)
    text = last_send(session).text
    assert "шаг 1 из 3" in text
    assert "отключена" in text  # отключённая услуга видна в списке онбординга


def test_onboarding_needs_combinations():
    database = SalonDB(":memory:", master_id=1)
    try:
        assert onboarding_needs(database) == (True, True)
        database.add_service("Маникюр", 2000, 60)
        assert onboarding_needs(database) == (False, True)
        database.set_schedule(0, True, "10:00", "19:00", None, None)
        assert onboarding_needs(database) == (False, False)
    finally:
        database.close()


def test_onboarding_done_webapp_button(monkeypatch):
    database = SalonDB(":memory:", master_id=1)
    try:
        service_id = database.add_service("Маникюр", 2000, 60)
        assert service_id
        database.set_schedule(0, True, "10:00", "19:00", None, None)
        _, markup = onboarding_done_screen(database)
        assert all(not getattr(b, "web_app", None) for row in markup.inline_keyboard for b in row)
        monkeypatch.setattr(config, "WEBAPP_PUBLIC_URL", "https://salon.example")
        _, markup = onboarding_done_screen(database)
        web_buttons = [b for row in markup.inline_keyboard for b in row if getattr(b, "web_app", None)]
        assert web_buttons and web_buttons[0].web_app.url == "https://salon.example/app"
    finally:
        database.close()


# ------------------------------------------------------------- .ics и карточка

@pytest.fixture
def env():
    database = SalonDB(":memory:", master_id=MASTER)
    service_id = database.add_service("Маникюр", 2000, 60)
    for weekday in range(7):
        database.set_schedule(weekday, True, "09:00", "20:00", None, None)
    from test_webapp import FakeBot

    bot = FakeBot()
    app = create_app(bot, database, MASTER, BOT_TOKEN)
    yield database, service_id, bot, app
    database.close()


async def api_booking(env):
    database, service_id, _, app = env
    client = TestClient(TestServer(app))
    await client.start_server()
    day, start_time = first_slot(database, service_id)
    response = await client.post(
        "/api/booking",
        json={
            "service_id": service_id, "quote": service_quote(database.get_service(service_id)), "date": day, "time": start_time,
            "name": "Анна", "phone": "+79990000000",
        },
        headers=client_headers(),
    )
    assert response.status == 200, await response.text()
    payload = (await response.json())["booking"]
    await client.close()
    start_local = datetime.combine(
        date_type.fromisoformat(day), time_type.fromisoformat(start_time), LOCAL_TZ
    )
    return payload, start_local


@pytest.mark.asyncio
async def test_booking_payload_has_duration_and_ics(env):
    payload, start_local = await api_booking(env)
    assert payload["duration_min"] == 60
    ics = payload["ics"]
    assert ics["uid"] == f"booking-{payload['id']}@salon-booking-bot"
    expected_start = start_local.astimezone(timezone.utc)
    assert ics["dtstart"] == expected_start.strftime("%Y%m%dT%H%M%SZ")
    assert ics["dtend"] == (expected_start + timedelta(minutes=60)).strftime("%Y%m%dT%H%M%SZ")
    assert ics["dtstamp"].endswith("Z")


@pytest.mark.asyncio
async def test_ics_uses_snapshots_after_catalog_edit(env):
    payload, start_local = await api_booking(env)
    database, service_id, _, _ = env
    database.update_service(service_id, name="Гель-лак", duration_min=90)
    booking = database.get_booking(payload["id"])
    ics = booking_ics(booking)
    assert booking["service_name"] == "Маникюр"  # исторический снимок
    assert booking["duration_min"] == 60
    expected_start = start_local.astimezone(timezone.utc)
    assert ics["dtstart"] == expected_start.strftime("%Y%m%dT%H%M%SZ")
    assert ics["dtend"] == (expected_start + timedelta(minutes=60)).strftime("%Y%m%dT%H%M%SZ")


@pytest.mark.asyncio
async def test_rescheduled_booking_ics_has_new_time(env):
    payload, start_local = await api_booking(env)
    database, service_id, _, _ = env
    new_start = start_local + timedelta(days=1)
    new_id = database.reschedule_booking(payload["id"], new_start)
    ics = booking_ics(database.get_booking(new_id))
    expected_start = new_start.astimezone(timezone.utc)
    assert ics["dtstart"] == expected_start.strftime("%Y%m%dT%H%M%SZ")
    assert ics["dtend"] == (expected_start + timedelta(minutes=60)).strftime("%Y%m%dT%H%M%SZ")


@pytest.mark.asyncio
async def test_invite_active_booking_has_duration_and_ics_for_manage(env):
    """Stage 10: экран «у вас уже есть запись» умеет управлять записью и
    перекачивать актуальный .ics (тот же UID/SEQUENCE), поэтому ics там есть."""
    database, service_id, _, app = env
    from test_webapp import completed_visit

    done_id = completed_visit(database, service_id)
    client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
    slot = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, local_time(slot.isoformat()))
    client = TestClient(TestServer(app))
    await client.start_server()
    response = await client.get(f"/api/invite?token={done_id}", headers=client_headers())
    assert response.status == 200
    payload = await response.json()
    await client.close()
    assert payload["active_booking"]["duration_min"] == 60
    assert payload["active_booking"]["id"] == booking_id
    assert payload["active_booking"]["ics"]["uid"] == f"booking-{booking_id}@salon-booking-bot"
    assert payload["active_booking"]["ics"]["sequence"] == 0


@pytest.mark.asyncio
async def test_cancelled_booking_invite_rejected(env):
    """Отменённая запись не обрабатывается как активная: приглашение недействительно."""
    database, service_id, _, app = env
    client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
    slot = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, local_time(slot.isoformat()))
    database.cancel_booking(booking_id)
    client = TestClient(TestServer(app))
    await client.start_server()
    response = await client.get(f"/api/invite?token={booking_id}", headers=client_headers())
    await client.close()
    assert response.status == 403
