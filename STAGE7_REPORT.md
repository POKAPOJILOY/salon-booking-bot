# Stage 7 / SB-11 — снимки услуги на момент записи

Основа: GitHub `main` после Stage 6.1 (`34b7813`).
Итоговый код Stage 7: коммит `3d642f2` + этот отчёт отдельным коммитом.

## Цель и результат

У каждой записи (bookings) теперь хранятся название, цена и длительность
услуги на момент создания записи. Последующее редактирование услуги в прайсе
не меняет исторические и уже существующие записи; новая запись создаётся уже
с актуальными параметрами.

Пример из приёмочного демо (синтетические данные):

```
создана запись: Маникюр, 2000 ₽, 60 мин, 21.12 10:00–11:00
прайс обновлён (Маникюр PRO, 2500 ₽, 90 мин); старая запись: Маникюр, 2000 ₽, 60 мин
перенос на 11:00 прошёл (слот-чек по историческим 60 мин); старая строка: cancelled,
  снимок 'Маникюр'/2000/60
новая строка: Маникюр, 2000 ₽, 60 мин, 11:00–12:00
новая запись после правки прайса: Маникюр PRO, 2500 ₽, 90 мин, 16:00–17:30
```

## 1. Миграция

- `bookings` дополнена тремя колонками: `service_name_snapshot TEXT NOT NULL
  DEFAULT ''`, `service_price_snapshot INTEGER NOT NULL DEFAULT 0`,
  `service_duration_min_snapshot INTEGER NOT NULL DEFAULT 0`.
- Новая БД: колонки сразу в `CREATE TABLE bookings`.
- Существующая БД: `_migrate_booking_snapshots()` читает фактические колонки
  через `PRAGMA table_info(bookings)`, в одной транзакции добавляет недостающие
  `ALTER TABLE ADD COLUMN` и один раз заполняет legacy-строки из связанной
  услуги (`WHERE service_name_snapshot = ''`).
- Идемпотентность: повторный запуск ничего не дублирует и не перезаписывает
  уже заполненные снимки (признак незаполненности — только пустое имя снимка;
  цена 0 ₽ — валидное значение и не используется как признак).
- Таблицы не удаляются и не пересоздаются; foreign keys, индексы, статусы,
  источники и поля напоминаний сохранены. После миграции `PRAGMA
  integrity_check` = ok и `PRAGMA foreign_key_check` пуст (проверено тестом
  на синтетической копии БД со схемой Stage 6.1).
- Ограничение backfill: для legacy-записей прежние (на момент записи) значения
  неизвестны и восстановить их невозможно — они один раз заполнены текущими
  значениями связанных услуг, это лучшие доступные данные.

Результат миграции legacy-копии (демо-прогон, синтетическая БД):

```
snapshot-колонки после миграции: ['service_name_snapshot', 'service_price_snapshot', 'service_duration_min_snapshot']
  запись service_id=1: 'Маникюр', 2000 ₽, 60 мин
  запись service_id=2: 'Демо-услуга', 0 ₽, 45 мин
integrity_check: ok
foreign_key_check: []
```

## 2. Новые записи

Все способы создания записи пишут снимок из `services` в той же транзакции
(`BEGIN IMMEDIATE`), где проверяется услуга и слот: `create_booking`,
`create_client_with_booking` (общий `_insert_booking`) — это покрывает
клиентский Telegram-сценарий, Mini App, ручную запись мастером, reinvite и
демо. `end_at` вычисляется от `service_duration_min_snapshot`.
Устаревших чтений «услуга вне транзакции → INSERT» нет.

## 3. Перенос и reinvite

- `reschedule_booking` — перенос времени существующего визита: копирует все
  три snapshot-поля из старой записи без изменений; старая отменённая строка
  сохраняет свои снимки; `end_at` и проверка доступности нового слота
  используют историческую длительность (проверено: перенос на слот, где 60
  минут помещаются, а изменённые 90 — нет, проходит). Защита владельца,
  статуса active, занятого слота и атомарность сохранены; правило
  недоступной/отключённой услуги не изменялось.
- Экран SB-01 «Было / Станет» (`texts.reschedule_confirm_card`) показывает
  исторические название и длительность записи; меняются только дата и время.
- Reinvite — новая запись: снимок берётся из актуальной услуги на момент
  создания; историческая запись, из которой возникло приглашение, не меняется
  (тест `test_reinvite_uses_current_service_snapshot`).

## 4. Чтение и отображение

Модульная константа `BOOKING_SERVICE_SELECT` (`database.py`) алиасит в
booking-выборках: `service_name → service_name_snapshot`,
`price → service_price_snapshot`, `duration_min →
service_duration_min_snapshot`. Применена централизованно во всех выборках в
контексте записи: `get_booking`, `schedule_conflicts`, `due_reminders`,
`reinvites_due` (JOIN services сохранён ради `is_active`), `upcoming_bookings`,
`statistics` (выручка — по снимкам), `views.bookings_for_day` (день мастера,
Mini App `/api/day*`), клиентские «Мои записи» (`client.my_bookings`),
`local_demo/render_screens.py`. Выборки каталога `services` возвращают
актуальные параметры услуги. Через `get_booking`/`bookings_for_day` снимки
автоматически получают: клиентские и мастерские карточки, подтверждения,
отмены и уведомления, напоминания за 24 ч и 1 ч, повторные приглашения,
виджеты. Технические имена полей снимков пользователю не показываются.
Экраны выбора услуги для НОВОЙ записи показывают актуальный прайс.

## Изменённые файлы

Код: `database.py` (схема, миграция, `BOOKING_SERVICE_SELECT`, алиасы
чтения, `_insert_booking`, `reschedule_booking`, `_slot_available(duration)`),
`views.py`, `client.py` (my_bookings, show_reschedule_confirmation),
`texts.py` (`reschedule_confirm_card` без параметра service),
`demo.py`, `local_demo/run_demo.py`, `local_demo/render_screens.py`,
`AGENTS.md`.

Тесты: новый `tests/test_stage7.py` (13 тестов); прямые INSERT INTO bookings
дополнены snapshot-значениями в `tests/test_admin.py`, `test_backup.py`,
`test_day_widget_limits.py`, `test_day_widget_refresh.py`,
`test_invite_timing.py`, `test_quiet_hours.py`,
`test_reinvite_widget_message.py`, `test_scheduler.py`, `test_single_entry.py`,
`test_stage4.py`, `test_webapp.py`, `test_widget.py`, `test_widget_ux.py`.
Перегенерированы PNG-превью `local_demo/preview/**` тем же рендером.

## Тесты

- До: 414 тестов (Stage 6.1). После: **427 тестов** (414 + 13 новых).
- Локально зелёные во всех четырёх окружениях: обычное (Europe/Moscow),
  TZ=UTC, TZ=Asia/Tokyo, TZ=America/New_York — 427 passed в каждом.
- `scripts/check_hygiene.py` — OK (exit 0), tracked-файлы чистые.

Добавленные тесты `tests/test_stage7.py`:

1. `test_new_db_has_snapshot_columns` — новая БД содержит три snapshot-колонки.
2. `test_legacy_db_migration_fills_snapshots` — миграция синтетической БД со
   схемой Stage 6.1: записи не потеряны, legacy заполнены текущими значениями
   услуг, включая услугу с ценой 0 ₽; integrity_check/foreign_key_check чистые.
3. `test_migration_is_idempotent` — повторный запуск не меняет и не дублирует.
4. `test_new_booking_saves_snapshot_and_end` — снимки и end_at = start + 60 мин.
5. `test_create_client_with_booking_saves_snapshot`.
6. `test_old_booking_keeps_snapshot_after_service_edit` — после правки прайса
   старая запись и карточка клиента показывают старые значения.
7. `test_new_booking_uses_updated_service_params` — новая запись по новому прайсу.
8. `test_disabled_service_keeps_history_visible` — отключённая услуга не ломает
   отображение исторических записей.
9. `test_reschedule_keeps_historical_snapshots_and_duration` — перенос после
   правки прайса: обе строки со старыми снимками, слот-чек и end_at по
   исторической длительности, карточка «было/станет» историческая.
10. `test_reinvite_uses_current_service_snapshot` — reinvite по актуальному прайсу.
11. `test_master_day_payload_uses_snapshots` — API дня мастера.
12. `test_revenue_uses_historical_price` — выручка не меняется после правки цены.
13. `test_backup_restore_preserves_snapshots` — backup/restore мигрированной БД
    (механизм Stage 6.1) сохраняет снимки.

Все старые проверки SB-01, атомарности, слотов, Mini App и Stage 6.1
(fail-closed restore со stale sidecar, полное hygiene-сканирование) продолжают
проходить — полный прогон 427 тестов.

## CI

GitHub Actions, итоговый `main`:
https://github.com/POKAPOJILOY/salon-booking-bot/actions/runs/50546449581
— все четыре pytest-шага (default TZ, UTC, Asia/Tokyo, America/New_York) и
hygiene: success.

## Архив

`salon-booking-bot-stage7.zip` — чистое дерево итогового `main` без `.git`,
`.venv`, `.env`, токенов, баз, backups, WAL/SHM, кэшей, логов, ZIP и
демо-артефактов (`cloudflared.exe`, `urls.txt`).

SHA-256 сборки того же дерева до вписывания самой строки хэша:
`14dabc5755281fba43d1f6e00c58db6708898e8cb5e42801cd74fa2b9f232aba`
(sha256 архива не может содержать собственное значение; авторитетный итоговый
хэш переданного архива — в финальном сообщении).

## Ограничения и что не проверено

- Backfill legacy-записей: прежние значения на момент записи неизвестны —
  заполнены текущими значениями связанных услуг (лучшие доступные данные).
- В боте нет UI редактирования услуги; сценарий «мастер изменил прайс»
  проверен прямым UPDATE services — эффект на записи идентичен любому
  изменению каталога.
- Сетка слотов при переносе (`available_slots`) считается по текущей
  длительности услуги; историческая длительность применяется при финальной
  проверке слота и вычислении end_at, как требует спецификация.
- Живой прогон в Telegram не выполнялся (боевой polling локально не
  запускался); проверка — тестами и демо на синтетических данных.
- Amvera и production не затронуты: деплой — после независимой приёмки архива.
