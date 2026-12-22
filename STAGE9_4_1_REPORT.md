# Stage 9.4.1 (hotfix) — совместимость verify/restore с legacy-копиями

База: Stage 9.4 (`1121e1a`). Итоговый кодовый коммит: `0268acf` (после него только этот отчёт).

## Причина регрессии

В Stage 9.4 `booking_reschedules` добавили в `MAIN_TABLES`, и `verify_backup()` стал требовать эту таблицу в любой копии — включая корректные резервные копии, созданные до Stage 9.4. `restore_backup()` вызывает `verify_backup()`, поэтому legacy-копии отклонялись до начала восстановления («нет основных таблиц: booking_reschedules»).

## Разделение обязательных и новых таблиц

- `BASE_TABLES` (masters, services, schedules, clients, bookings, blocks) — обязательны в любой копии; отсутствие любой — `BackupError`.
- `MAIN_TABLES` = `BASE_TABLES` + `booking_reschedules` — состав новых копий (проверка test_verify_main_tables сохранена).
- В `verify_backup()`: обязательность проверяется по `BASE_TABLES`; `SELECT COUNT(*)` выполняется для всех таблиц из `MAIN_TABLES`, **присутствующих** в копии. Так отсутствие `booking_reschedules` в legacy-копии не ошибка, а повреждённая/нечитаемая таблица (когда она есть) выявляется. `integrity_check` обязателен, проверка строго read-only — таблица в файл копии не добавляется, скрытой миграции нет.
- После восстановления legacy-копии таблицу создаёт штатная идемпотентная инициализация `SalonDB` (`_create_schema`) — уже при открытии базы приложением. Старые переносы не реконструируются, связи по догадкам не добавляются.

## Результаты legacy restore (временные базы)

Копия без `booking_reschedules` (DROP TABLE на временной копии Stage 9.4-формата): `verify_backup` — OK; `restore_backup` во временный target — OK; после открытия через `SalonDB` таблица создана инициализацией; bookings/clients/services и снимки SB-11 сохранены; `statistics()` совпадает со статистикой исходной базы (записи без связей — прежнее поведение). Fail-closed правила overwrite и sidecar (WAL/SHM/journal) не менялись — покрыты существующими тестами test_backup.py.

## Дополнительно: дефлак теста

`test_stage9_2.py::test_forbidden_one_client_does_not_stop_others` был чувствителен к времени суток запуска: «слот через час» после 17:30 попадал на следующий день и выходил из окна REMINDER_24. Тик перенесён на `later - 23h` — обе записи всегда в окне. Логика планировщика не менялась.

## Изменённые файлы

- `backup.py` — `BASE_TABLES` + проверка по присутствующим таблицам.
- `tests/test_stage9_4_1.py` — 6 regression-тестов.
- `tests/test_stage9_2.py` — дефлак (только тест).

## Тесты

- Было 521, стало **527** (+6).
- Локально: `TZ=Europe/Moscow`, `TZ=UTC`, `TZ=Asia/Tokyo`, `TZ=America/New_York` — **527 passed** в каждом; `scripts/check_hygiene.py` — OK.
- Все backup/restore-тесты (test_backup.py + test_stage9_4_1.py) — 38 passed.
- Статистика и напоминания Stage 9.4 (test_stage9_4.py) — 17 passed, без изменений поведения.
- CI: pytest ×4 + hygiene — зелёный (run 51091455912 для `0268acf`; для коммита отчёта — см. финальное сообщение).

Новые тесты: legacy-копия без booking_reschedules проходит verify; restore во временный target + штатное создание таблицы и неизменность данных/статистики; новая копия с таблицей и связями проходит проверку; отсутствие базовой таблицы — BackupError; нечитаемая booking_reschedules (повреждённая схема) — BackupError; усечённая копия — BackupError.

## Артефакты

- Архив: `salon-booking-bot-stage9-4-1.zip` — 196 файлов. SHA-256 финального архива (собран после коммита этого отчёта) — в финальном сообщении приёмки; архив до коммита отчёта имел SHA-256 `017c1e70bd4fed3dbb37350e9ef930fda5daa6a7ef62ec931c7016fde8a5c165` и отличается только этим файлом.
- Коммит кода: `0268acf0020535917786a59201d79b49089e8311`, CI run: 51091455912 (зелёный).

Amvera не трогал, дальше независимая приёмка.
