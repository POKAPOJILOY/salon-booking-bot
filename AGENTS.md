# Salon Booking Bot

Telegram-бот записи к мастеру маникюра (aiogram 3 + SQLite). Деплой: Amvera (amvera.yml), БД в `/data/salon.db` (путь из env `DB_PATH`).

## Структура
- `bot.py` — точка входа, запуск polling.
- `config.py` — env: BOT_TOKEN, MASTER_ID, TZ, DB_PATH, DEMO; необязательные MASTER_DISPLAY_NAME, MASTER_TAGLINE, MASTER_PHOTO_URL (шапка Mini App).
- `database.py` — SQLite: схема, записи, блоки, реинвайты (INVITE_AFTER_DAYS=21). SB-11: снимки услуги на момент записи (`service_name/price/duration_min_snapshot` в bookings, аддитивная идемпотентная миграция, backfill legacy из services); booking-выборки алиасят service_name/price/duration_min на снимки (константа `BOOKING_SERVICE_SELECT`), перенос копирует снимки и считает end_at от исторической длительности; сетка `available_slots`/`available_dates` принимает `duration_min`/`exclude_booking_id` — при переносе (клиент и мастер) строится по исторической длительности записи с исключением самой записи, по умолчанию — по актуальному прайсу; перенос записи с мягко отключённой услугой разрешён (внутренний `allow_inactive_service`, только из сценариев переноса — новая запись на отключённую услугу невозможна); `add_block` проверяет конфликт и вставляет в одной транзакции. Stage 9.4: связи переносов в таблице `booking_reschedules` (old→new, в транзакции переноса); `statistics()` считает цепочку одним визитом — источник/created_at у корня, статус/цена у листа, промежуточные cancelled переносов не считаются; переносы до 9.4 (без связей) считаются по-старому.
- `client.py` — сценарии клиента (запись, «Мои записи» кнопками + карточка, перенос с подтверждением (SB-01: выбор слота → «Подтвердить перенос»/«Назад» → reschedule_booking), отмена, реинвайт, редактирование имени/телефона на подтверждении).
- `admin.py` — панель мастера (расписание: неделя с датами и отметкой «сегодня», карточка дня с кнопками «Часы»/«Перерыв»; блоки, отмены/переносы, статистика). Услуги: добавление, включение/отключение, удаление и редактирование названия/цены/длительности отдельными FSM (`service_edit:*`, сохранение через `SalonDB.update_service` — белый список полей; существующие записи не меняются, SB-11). Онбординг мастера (Stage 9.3): на /start вместо панели, если нет активных услуг или рабочего расписания; шаги «Услуги → Расписание → Готово» вычисляются из данных (без флагов в БД), кнопки ведут в существующие редакторы, `onboarding`/`onboarding:*` пересчитывают состояние.
- `backup.py` — резервные копии SQLite (Online Backup API, проверка integrity_check+таблиц, ротация 10 копий, backoff 15 мин) в `<каталог DB_PATH>/backups`; CLI `python -m backup create/list/verify/restore`; автокопии только для файловой БД. Порядок восстановления — `docs/BACKUP_RESTORE.md`.
- `webapp.py` — Telegram Mini App: aiohttp-сервер (порт WEBAPP_PORT), страница APP_HTML (рендерится через render_page_html с подстановкой MASTER_*), JSON API с проверкой initData; invite API отдаёт готовые окна `windows` и `active_booking`, booking принимает ISO `start` либо `date`+`time` и возвращает `duration_min` + `ics`-поля (UID/DTSTART/DTEND в UTC из снимков записи) — одиночный .ics собирается и скачивается на клиенте (folding строк ≤75 октетов UTF-8, RFC 5545), endpoint'а нет; `GET /healthz` — техническая проверка (200 {"status":"ok"} / 503 без внутренностей, вне auth_middleware); master API `/api/day*` (только MASTER_ID): просмотр дня, отмена, ручная запись (source=manual), блокировки add/delete; запускается из bot.py, только если задан WEBAPP_PUBLIC_URL.
- `widget.py` — виджет записи/reinvite (Bot API 10.4 Widgets, по умолчанию выключен: WIDGETS_ENABLED=false).
- `day_widget.py` — виджет «расписание дня» (компактный payload v3, лимит 1000 символов, кап 9 строк).
- `keyboards.py`, `views.py`, `texts.py` — клавиатуры, тексты, рендер.
- `scheduler.py`, `notifications.py` — напоминания и уведомления мастеру; REMINDER_24 не шлём для записи, созданной менее чем за 24 часа до визита (уже есть подтверждение + REMINDER_1), текст REMINDER_24 по локальной дате визита («завтра» только для завтрашнего), при переносе флаги reminder24_sent/reminder1_sent перемещаются в новую запись (на старой обнуляются — statistics не считает одно сообщение дважды); повторные приглашения — только 10:00–20:00 по LOCAL_TZ (тихие часы), демо-приглашения вне окна. TelegramBadRequest «chat not found» = постоянная недоставляемость: уведомление помечается обработанным один раз (WARNING, без ретраев), opt_out не выставляется; TelegramForbiddenError ставит opt_out, а для напоминаний дополнительно помечает конкретное напоминание обработанным (без бесконечных ретраев; фильтра opt_out в due_reminders нет — отказ от приглашений не отключает напоминания об активном визите).
- `assets/telegram-banner.png` — баннер панели мастера: фото Unsplash (Kelly Sikkema, unsplash.com/photos/sggvubXCOQ0, Unsplash License), кадрируется `local_demo/prepare_banner.py`.
- `local_demo/` — локальный демо-запуск Mini App без поллинга: своя `demo.db`, StubBot, ссылки с подписанным initData; `render_screens.py` — PNG-preview Telegram-экранов мастера. Не используется в проде.
- `demo.py` — демо-режимы; `cleanup_demo_data` трогает только данные с меткой «(демо)».
- `tests/` — pytest.
- `scripts/check_hygiene.py` — проверка чистоты tracked-файлов (без баз, секретов, кэшей, zip); запускается в CI.
- `.github/workflows/tests.yml` — CI: pytest ×4 часовых пояса + hygiene на Ubuntu, Python 3.11.

## Запуск и тесты
- Установка: `pip install -r requirements.txt`, конфиг — скопировать `.env.example` в `.env`.
- Запуск: `python bot.py`.
- Тесты: `pytest` (все должны быть зелёными перед коммитом).

## Ограничения виджетов Telegram
Нельзя: `querySelectorAll`, `Intl`, `Array.find`, `hover:`-стили, именованные шрифты, внутренний `overflow:auto`. Высота виджета — авто по контенту с капом строк. Не менять `.env`, `amvera.yml` и схему существующих таблиц без явного запроса.
