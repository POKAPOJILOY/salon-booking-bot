# Stage 7.1 — сетка слотов при переносе по исторической длительности

Основа: GitHub `main` после Stage 7 (`29ee851`).
Итоговый код Stage 7.1: коммит `56a4e06` + этот отчёт отдельным коммитом.

## Дефект и исправление

`reschedule_booking` (Stage 7) уже использовал историческую длительность
записи и исключал её из конфликтов, но `available_slots`/`available_dates` и
клавиатуры строили сетку по текущей `services.duration_min` без исключения
переносимой записи. Из-за этого UI скрывал допустимое время (60→90) или
предлагал заведомо недоступное (90→60).

Исправление — единые параметры сетки для всех уровней переноса:

- `database.py`: `available_slots` и `available_dates` принимают необязательные
  `duration_min` и `exclude_booking_id` и пробрасывают их в `_slot_available`
  (те же значения, что использует финальная `reschedule_booking`: кандидаты,
  рабочее время, перерывы, блоки и конфликты проверяются одинаково).
  Поведение по умолчанию не изменилось: новая клиентская запись, ручная
  запись мастером, reinvite, Mini App, демо и `next_slots` используют
  актуальную `services.duration_min` и ничего не исключают.
- `keyboards.py`: `dates_keyboard`/`times_keyboard` принимают те же параметры.
- `client.py`: `reschedule_grid()` перечитывает запись из БД (актуальный
  статус, владелец, snapshot duration, id — без доверия одной FSM) и
  применяется на всём пути переноса: `show_dates` (включая повторный показ
  после SLOT_TAKEN), `choose_date`, `reschedule_back`. Проверки SB-01 и
  финальная `reschedule_booking` не ослаблены.
- `admin.py`: `admin_reschedule` строит даты по исторической длительности с
  исключением записи; `admin_reschedule_date` перечитывает запись из БД
  (не active → stale) и строит время по тем же параметрам.

Схема БД, snapshot-поля, backfill, миграция SB-11 и backup/restore не менялись.

## Результаты независимо воспроизведённых сценариев

Сценарий 1 — история 60 мин → прайс 90 (на целевой дате запись в 12:00):

```
кнопка 11:00 до исправления (сетка по 90 мин): ОТСУТСТВУЕТ (дефект)
кнопка 11:00 после исправления (сетка по историческим 60): есть
reschedule_booking на 11:00: успех, end_at=12:00, снимок='Маникюр'/2000/60
```

Сценарий 2 — история 90 мин → прайс 60:

```
кнопка 11:00 до исправления (сетка по 60 мин): ЕСТЬ (дефект)
кнопка 11:00 после исправления (сетка по историческим 90): скрыта
forged reschedule_booking на 11:00: SlotUnavailable; старая запись: active, start=10:00 — не изменилась
```

Same-day перенос: исключается только переносимая запись — своё
освобождаемое время доступно, чужие записи продолжают блокировать.

## Изменённые файлы

Код: `database.py`, `keyboards.py`, `client.py`, `admin.py`, `AGENTS.md`.
Тесты: новый `tests/test_stage7_1.py` (9 тестов).

## Тесты

- До: 427 тестов (Stage 7). После: **436 тестов** (427 + 9 новых).
- Локально зелёные во всех четырёх окружениях: обычное (Europe/Moscow),
  TZ=UTC, TZ=Asia/Tokyo, TZ=America/New_York — 436 passed в каждом.
- `scripts/check_hygiene.py` — OK (exit 0).

Добавленные тесты `tests/test_stage7_1.py`:

1. `test_grid_60_to_90_shows_historically_valid_slot` — 11:00 в клиентской
   клавиатуре, дата в available_dates, перенос успешен, end_at=12:00,
   снимки сохранены; старая сетка скрывала слот.
2. `test_grid_90_to_60_hides_historically_invalid_slot` — 11:00 скрыто,
   forged reschedule_booking → SlotUnavailable, старая запись не изменилась;
   старая сетка предлагала слот.
3. `test_same_day_excludes_only_rescheduled_booking` — same-day: исключается
   только переносимая запись, чужая блокирует.
4. `test_available_dates_historical_duration_keeps_single_slot_day` — день с
   единственным историческим окном не скрывается.
5. `test_new_booking_grid_uses_current_duration` — новая запись и reinvite:
   сетка по актуальной длительности (next_slots тоже).
6. `test_client_reschedule_flow_60_to_90` — полный клиентский путь через
   dispatcher: reschedule → date → time (кнопка 11:00) → подтверждение →
   перенос, end_at=12:00, снимки сохранены.
7. `test_client_reschedule_flow_90_to_60_forged_is_safe` — клиент: кнопки
   11:00 нет; forged time → подтверждение → SLOT_TAKEN без traceback, запись
   active и неизменна, экран дат показан заново.
8. `test_admin_reschedule_flow_60_to_90` — мастерский путь через dispatcher,
   кнопка 11:00 видна, перенос успешен.
9. `test_admin_reschedule_flow_90_to_60_forged_is_safe` — мастер: кнопки
   11:00 нет; forged admin_reschedule_time → SLOT_TAKEN, запись не изменилась,
   дубликатов нет.

Все прежние проверки миграции SB-11, снимков, SB-01, Mini App,
backup/restore (включая fail-closed restore со stale sidecar) и hygiene
продолжают проходить — полный прогон 436 тестов.

## CI

GitHub Actions, итоговый `main`:
https://github.com/POKAPOJILOY/salon-booking-bot/actions/runs/50555625374
— все четыре pytest-шага (default TZ, UTC, Asia/Tokyo, America/New_York) и
hygiene: success.

## Архив

`salon-booking-bot-stage7-1.zip` — чистое дерево итогового `main` без `.git`,
`.venv`, `.env`, токенов, баз, backups, WAL/SHM, кэшей, логов, ZIP и
демо-артефактов.

SHA-256 сборки того же дерева до вписывания самой строки хэша:
`0d54e9e359d6588a3d61678b4e8f5cbcfb126102e2934b17945ba2bc39005e59`
(sha256 архива не может содержать собственное значение; авторитетный итоговый
хэш переданного архива — в финальном сообщении).

## Ограничения и что не проверено

- Живой прогон в Telegram не выполнялся (боевой polling локально не
  запускался); проверка — тестами (включая dispatcher/UI) и демо на
  синтетических данных.
- Переноса в Mini App нет (там только новая запись и reinvite) — Mini App
  не менялся.
- Amvera и production не затронуты: деплой — после независимой приёмки архива.
