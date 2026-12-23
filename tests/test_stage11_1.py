"""Stage 11.1 hotfix: старые service_toggle-callback больше не обходят
подтверждение удаления и не восстанавливают удалённые услуги."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import admin
import texts
from database import LOCAL_TZ, SalonDB, utc_now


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


def callbacks(markup):
    return [
        b.callback_data
        for row in markup.inline_keyboard
        for b in row
        if b.callback_data
    ]


def list_callbacks(database):
    _, markup = admin.services_screen(database)
    return callbacks(markup)


@pytest.mark.asyncio
async def test_legacy_true_does_not_restore_deleted_service(db):
    database, service_id = db
    other_id = database.add_service("Педикюр", 2500, 90)
    database.delete_service(service_id)
    assert database.get_service(service_id)["is_active"] == 0

    query = callback(f"service_toggle:{service_id}:True")
    await admin.service_toggle(query, database)

    assert database.get_service(service_id)["is_active"] == 0, "True не восстанавливает"
    assert database.get_service(other_id)["is_active"] == 1, "другая услуга не затронута"
    assert query.answer.await_args.args[0] == texts.SERVICE_ALREADY_DELETED
    assert edited_text(query) == admin.services_screen(database)[0]
    assert f"service_card:{service_id}" not in list_callbacks(database)
    assert "Маникюр" not in edited_text(query)


@pytest.mark.asyncio
async def test_legacy_false_opens_confirmation_without_deactivating(db):
    database, service_id = db
    query = callback(f"service_toggle:{service_id}:False")
    await admin.service_toggle(query, database)

    assert database.get_service(service_id)["is_active"] == 1, "False не отключает сразу"
    text = edited_text(query)
    assert "Удалить услугу “Маникюр”?" in text
    assert "навсегда исчезнет из прайса" in text
    markup = query.message.edit_text.await_args.kwargs["reply_markup"]
    assert f"service_delete_confirm:{service_id}" in callbacks(markup)
    assert f"service_delete_cancel:{service_id}" in callbacks(markup)
    assert "Да, удалить навсегда" in [b.text for row in markup.inline_keyboard for b in row]
    assert query.answer.await_args.args == ()


@pytest.mark.asyncio
async def test_only_confirm_changes_is_active_and_keeps_bookings_snapshots(db):
    database, service_id = db
    client_id = database.upsert_client(100, "Анна", "+79990000000")
    start = database.next_slots(service_id, limit=1)[0]
    booking_id = database.create_booking(client_id, service_id, start)
    before = database.get_booking(booking_id)

    # Старый False: только экран подтверждения, БД не меняется.
    await admin.service_toggle(callback(f"service_toggle:{service_id}:False"), database)
    assert database.get_service(service_id)["is_active"] == 1

    # Старый True для активной услуги тоже ничего не меняет.
    await admin.service_toggle(callback(f"service_toggle:{service_id}:True"), database)
    assert database.get_service(service_id)["is_active"] == 1

    # Удаление меняет только подтверждение.
    confirm = callback(f"service_delete_confirm:{service_id}")
    await admin.service_delete_confirm(confirm, database)
    assert database.get_service(service_id)["is_active"] == 0
    assert confirm.answer.await_args.args[0] == texts.SERVICE_DELETED_TOAST

    after = database.get_booking(booking_id)
    assert after["status"] == "active", "существующая запись остаётся активной"
    for column in (
        "service_name_snapshot",
        "service_price_snapshot",
        "service_duration_min_snapshot",
    ):
        assert after[column] == before[column]
    assert database.conn.execute(
        "SELECT COUNT(*) AS n FROM services WHERE id = ?", (service_id,)
    ).fetchone()["n"] == 1, "строка услуги сохранена в SQLite"

    # И после удаления старый True не возвращает услугу.
    await admin.service_toggle(callback(f"service_toggle:{service_id}:True"), database)
    assert database.get_service(service_id)["is_active"] == 0
    day = utc_now().astimezone(LOCAL_TZ).date() + timedelta(days=1)
    assert database.available_slots(service_id, day, now=utc_now() - timedelta(hours=2)) == []


@pytest.mark.asyncio
async def test_legacy_toggle_invalid_and_missing_ids_are_safe(db):
    database, service_id = db
    other_id = database.add_service("Педикюр", 2500, 90)
    for data in (
        "service_toggle:999999:True",
        "service_toggle:999999:False",
        "service_toggle:abc:False",
        "service_toggle:abc:True",
        "service_toggle:",
        "service_toggle:1",
        "service_toggle:abc:xyz",
    ):
        query = callback(data)
        await admin.service_toggle(query, database)
        assert database.get_service(other_id)["is_active"] == 1
        assert database.get_service(service_id)["is_active"] == 1
    # Несуществующий/некорректный ID — безопасный экран «устарел», без traceback.
    query = callback("service_toggle:999999:True")
    await admin.service_toggle(query, database)
    assert texts.STALE_SCREEN in edited_text(query)
