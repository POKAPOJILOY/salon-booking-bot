"""Stage 10.1: точечные исправления к расширенному Stage 10.

- MASTER_DIRECTIONS: только Mini App, пустое значение ничего не рисует;
- LOCATION в .ics: адрес и/или URL карты (4 комбинации), без directions/contact;
- явная «Длительность: N мин» в подтверждении, напоминаниях и после переноса;
- несколько активных записей: компактный список и выбранная запись.
"""

import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

import config
import texts
from database import LOCAL_TZ, SalonDB, local_time, utc_now
from scheduler import process_pending
from test_webapp import BOT_TOKEN, CLIENT, MASTER, FakeBot, client_headers, make_init_data
from webapp import (
    APP_HTML,
    booking_ics,
    create_app,
    ics_location,
    render_page_html,
    render_privacy_html,
)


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


def make_booking(database, service_id, when):
    client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
    return database.create_booking(client_id, service_id, when)


# --------------------------------------------------------- MASTER_DIRECTIONS

def test_master_directions_only_in_mini_app(monkeypatch, env):
    database, service_id, _, _ = env
    monkeypatch.setattr(config, "MASTER_DIRECTIONS", "Вход со двора, код 123")
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Москва, ул. Пример, 1")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/point")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna")
    booking = database.get_booking(make_booking(database, service_id, database.next_slots(service_id, limit=1)[0]))

    page = render_page_html()
    assert "Вход со двора, код 123" in page
    assert "if(MASTER.directions)row('Как добраться',MASTER.directions);" in APP_HTML
    assert "'__MASTER_DIRECTIONS__'" not in page

    # Не в Telegram-текстах, не в .ics, не в политике.
    assert "Вход со двора" not in texts.booking_card(booking)
    assert "Вход со двора" not in texts.client_card(booking)
    assert "Вход со двора" not in booking_ics(booking)["location"]
    assert "Вход со двора" not in render_privacy_html()


def test_master_directions_empty_not_rendered(monkeypatch):
    monkeypatch.setattr(config, "MASTER_DIRECTIONS", "")
    page = render_page_html()
    assert "directions:''" in page or 'directions:""' in page
    assert "directions:'Вход" not in page


# -------------------------------------------------------------- LOCATION .ics

@pytest.mark.parametrize(
    ("address", "map_url", "expected"),
    [
        ("Москва, ул. Пример, 1", "https://maps.example/point", "Москва, ул. Пример, 1, https://maps.example/point"),
        ("Москва, ул. Пример, 1", "", "Москва, ул. Пример, 1"),
        ("", "https://maps.example/point", "https://maps.example/point"),
        ("", "", ""),
    ],
)
def test_ics_location_four_combinations(monkeypatch, address, map_url, expected):
    monkeypatch.setattr(config, "MASTER_ADDRESS", address)
    monkeypatch.setattr(config, "MASTER_MAP_URL", map_url)
    monkeypatch.setattr(config, "MASTER_DIRECTIONS", "Как добраться: вход со двора")
    monkeypatch.setattr(config, "MASTER_CONTACT", "@anna")
    assert ics_location(address, map_url) == expected
    assert "вход со двора" not in ics_location(address, map_url)
    assert "@anna" not in ics_location(address, map_url)


def test_ics_payload_location_matches_config_and_uses_js_field(monkeypatch, env):
    database, service_id, _, _ = env
    monkeypatch.setattr(config, "MASTER_ADDRESS", "Москва, ул. Пример, 1")
    monkeypatch.setattr(config, "MASTER_MAP_URL", "https://maps.example/point")
    booking = database.get_booking(make_booking(database, service_id, database.next_slots(service_id, limit=1)[0]))
    payload = booking_ics(booking)
    assert payload["location"] == "Москва, ул. Пример, 1, https://maps.example/point"
    assert payload["uid"] == f"booking-{booking['id']}@salon-booking-bot"
    assert "sequence" in payload
    # JS строит LOCATION только из b.ics.location, а не из MASTER.address/mapUrl/directions.
    assert "...(b.ics.location?['LOCATION:'+icsEscape(b.ics.location)]:[])," in APP_HTML
    assert "MASTER.address?['LOCATION" not in APP_HTML


@pytest.mark.skipif(shutil.which("node") is None, reason="node не установлен")
def test_ics_location_long_utf8_folding(monkeypatch):
    address = (
        "Москва, улица Очень Длинная, дом 123, корпус 4, строение 5, "
        "вход со стороны двора, нажмите на калитку; позвоните мастеру"
    )
    map_url = "https://maps.example/point?text=салон,маникюр;вход&x=1"
    monkeypatch.setattr(config, "MASTER_ADDRESS", address)
    monkeypatch.setattr(config, "MASTER_MAP_URL", map_url)
    monkeypatch.setattr(config, "MASTER_DIRECTIONS", "НЕ ДОЛЖНО_ПОПАСТЬ_В_ICS")
    location = ics_location(address, map_url)
    assert len(location.encode("utf-8")) > 75
    assert ics_location(address, map_url) == f"{address}, {map_url}"
    page = render_page_html()
    code = page[page.index("function icsEscape"):page.index("/* Одиночное событие")]
    script = (
        code
        + "\nconst loc = " + json.dumps(location, ensure_ascii=False) + ";\n"
        + "const line = 'LOCATION:' + icsEscape(loc);\n"
        + "console.log(JSON.stringify({line: line, folded: foldIcs(line)}));\n"
    )
    result = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True
    )
    data = json.loads(result.stdout)
    line, folded = data["line"], data["folded"]
    assert line.startswith("LOCATION:")
    assert "\\," in line and "\\;" in line  # запятые и точка с запятой экранированы
    assert "НЕ ДОЛЖНО" not in line
    assert len(folded) > 1
    for physical in folded:
        assert len(physical.encode("utf-8")) <= 75
    for continuation in folded[1:]:
        assert continuation.startswith(" ")
    unfolded = folded[0] + "".join(part[1:] for part in folded[1:])
    assert unfolded == line
    # CRLF-склейка байтами сохраняет исходную строку DOS/Windows-совместимой.
    joined = "\r\n".join(folded)
    assert joined.split("\r\n")[0] == folded[0]


# --------------------------------------------------------- явная длительность

def test_booking_and_client_cards_have_explicit_duration_from_snapshot(env):
    database, service_id, _, _ = env
    booking_id = make_booking(database, service_id, database.next_slots(service_id, limit=1)[0])
    database.update_service(service_id, duration_min=90)
    booking = database.get_booking(booking_id)
    assert booking["duration_min"] == 60  # снимок SB-11, не текущие 90
    for card in (texts.booking_card(booking), texts.confirmation(booking), texts.client_card(booking)):
        assert "Длительность: 60 мин" in card
        assert "Длительность: 90 мин" not in card
    start = local_time(booking["start_at"])
    end = local_time(booking["end_at"])
    assert f"{start:%H:%M}–{end:%H:%M}" in texts.booking_card(booking)
    assert f"{start:%H:%M}–{end:%H:%M}" in texts.client_card(booking)


def test_empty_contacts_leave_no_empty_lines(monkeypatch, env):
    database, service_id, _, _ = env
    for name in ("MASTER_ADDRESS", "MASTER_MAP_URL", "MASTER_CONTACT", "MASTER_DIRECTIONS"):
        monkeypatch.setattr(config, name, "")
    booking = database.get_booking(make_booking(database, service_id, database.next_slots(service_id, limit=1)[0]))
    for card in (texts.booking_card(booking), texts.client_card(booking)):
        assert "Адрес:" not in card and "Связь" not in card and "Карта:" not in card
        assert "\n\n" not in card
        assert all(line.strip() for line in card.splitlines())


@pytest.mark.asyncio
async def test_reminders_include_explicit_duration_from_snapshot(env, monkeypatch):
    database, service_id, _, _ = env
    for weekday in range(7):
        database.set_schedule(weekday, True, "00:00", "23:59", None, None)
    day = (utc_now() + timedelta(days=2)).astimezone(LOCAL_TZ).date()
    start_local = datetime.combine(day, datetime.strptime("12:00", "%H:%M").time(), LOCAL_TZ)
    booking_id = make_booking(database, service_id, start_local)
    database.update_service(service_id, duration_min=90)
    start = database.get_booking(booking_id)["start_at"]
    start_dt = datetime.fromisoformat(start)

    class ReminderBot:
        def __init__(self):
            self.messages = []

        async def send_message(self, chat_id, text, **kwargs):
            self.messages.append(text)

    bot = ReminderBot()
    await process_pending(bot, database, MASTER, now=start_dt - timedelta(hours=23))
    assert any("Напоминаем" in m and "Длительность: 60 мин" in m for m in bot.messages)
    await process_pending(bot, database, MASTER, now=start_dt - timedelta(minutes=30))
    assert any("через час" in m and "Длительность: 60 мин" in m for m in bot.messages)
    assert all("Длительность: 90 мин" not in m for m in bot.messages)


def test_reschedule_message_card_has_explicit_duration(env):
    database, service_id, _, _ = env
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = make_booking(database, service_id, start)
    rescheduled_id = database.reschedule_booking(booking_id, start + timedelta(days=1))
    booking = database.get_booking(rescheduled_id)
    message = f"{texts.done_text('запись перенесена')}\n\n{texts.client_card(booking)}"
    assert "Длительность: 60 мин" in message
    # и в подтверждении переноса из Mini App/бота (booking_card)
    assert "Длительность: 60 мин" in texts.confirmation(booking)


# ------------------------------------------------ несколько активных записей

@pytest.mark.asyncio
async def test_active_bookings_returns_all_with_range_and_duration(env):
    database, service_id, _, _ = env
    service2 = database.add_service("Педикюр", 3000, 90)
    client_id = database.upsert_client(CLIENT, "Анна", "+79990000000")
    day1 = (utc_now() + timedelta(days=2)).astimezone(LOCAL_TZ).date()
    day2 = day1 + timedelta(days=1)
    first_start = datetime.combine(day1, datetime.strptime("10:00", "%H:%M").time(), LOCAL_TZ)
    second_start = datetime.combine(day2, datetime.strptime("12:00", "%H:%M").time(), LOCAL_TZ)
    first_id = database.create_booking(client_id, service_id, first_start)
    second_id = database.create_booking(client_id, service2, second_start)
    client = TestClient(TestServer(env[3]))
    await client.start_server()
    response = await client.get("/api/my/active", headers=client_headers())
    assert response.status == 200
    bookings = (await response.json())["bookings"]
    await client.close()
    assert [b["id"] for b in bookings] == [first_id, second_id]
    assert bookings[0]["service_name"] == "Маникюр"
    assert bookings[0]["time"] == "10:00" and bookings[0]["time_end"] == "11:00"
    assert bookings[0]["duration_min"] == 60
    assert bookings[1]["service_name"] == "Педикюр"
    assert bookings[1]["time"] == "12:00" and bookings[1]["time_end"] == "13:30"
    assert bookings[1]["duration_min"] == 90
    for item in bookings:
        assert item["day_label"] and item["ics"]["uid"] == f"booking-{item['id']}@salon-booking-bot"


def test_mini_app_uses_all_active_bookings_not_only_first():
    assert "(mine.bookings||[])[0]" not in APP_HTML
    assert "S.activeList=mine.bookings||[]" in APP_HTML
    assert "function renderActiveList()" in APP_HTML
    assert "active_list:renderActiveList" in APP_HTML
    # В списке показываются услуга, дата, диапазон времени и длительность.
    assert "b.service_name" in APP_HTML
    assert "b.day_label+' · '+b.time+(b.time_end?'–'+b.time_end:'')+' · '+b.duration_min+' мин'" in APP_HTML
    # Открытие из списка выбирает именно эту запись, а операции идут по S.booking.
    assert "btn.onclick=()=>openActiveBooking(b);" in APP_HTML
    assert "if(S.booking.id)" in APP_HTML or "S.booking&&S.booking.id" in APP_HTML
    assert "startMyReschedule" in APP_HTML and "S.booking.id" in APP_HTML
    # Для нескольких записей есть возврат к списку.
    assert "← Мои записи" in APP_HTML
