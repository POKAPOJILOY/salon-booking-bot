# Salon Booking Bot

Telegram-бот записи к мастеру маникюра (aiogram 3 + SQLite). Деплой: Amvera (amvera.yml), БД в `/data/salon.db` (путь из env `DB_PATH`).

## Структура
- `bot.py` — точка входа, запуск polling.
- `config.py` — env: BOT_TOKEN, MASTER_ID, TZ, DB_PATH, DEMO; необязательные MASTER_DISPLAY_NAME, MASTER_TAGLINE, MASTER_PHOTO_URL (шапка Mini App).
- `database.py` — SQLite: схема, записи, блоки, реинвайты (INVITE_AFTER_DAYS=21).
- `client.py` — сценарии клиента (запись, «Мои записи» кнопками + карточка, перенос, отмена, реинвайт, редактирование имени/телефона на подтверждении).
- `admin.py` — панель мастера (расписание: неделя с датами и отметкой «сегодня», карточка дня с кнопками «Часы»/«Перерыв»; блоки, отмены/переносы, статистика).
- `webapp.py` — Telegram Mini App: aiohttp-сервер (порт WEBAPP_PORT), страница APP_HTML (рендерится через render_page_html с подстановкой MASTER_*), JSON API с проверкой initData; invite API отдаёт готовые окна `windows` и `active_booking`, booking принимает ISO `start` либо `date`+`time`; master API `/api/day*` (только MASTER_ID): просмотр дня, отмена, ручная запись (source=manual), блокировки add/delete; запускается из bot.py, только если задан WEBAPP_PUBLIC_URL.
- `widget.py` — виджет записи/reinvite (Bot API 10.4 Widgets, по умолчанию выключен: WIDGETS_ENABLED=false).
- `day_widget.py` — виджет «расписание дня» (компактный payload v3, лимит 1000 символов, кап 9 строк).
- `keyboards.py`, `views.py`, `texts.py` — клавиатуры, тексты, рендер.
- `scheduler.py`, `notifications.py` — напоминания и уведомления мастеру; повторные приглашения — только 10:00–20:00 по LOCAL_TZ (тихие часы), демо-приглашения вне окна. TelegramBadRequest «chat not found» = постоянная недоставляемость: уведомление помечается обработанным один раз (WARNING, без ретраев), opt_out не выставляется; TelegramForbiddenError по-прежнему ставит opt_out.
- `assets/telegram-banner.png` — баннер панели мастера: фото Unsplash (Kelly Sikkema, unsplash.com/photos/sggvubXCOQ0, Unsplash License), кадрируется `local_demo/prepare_banner.py`.
- `local_demo/` — локальный демо-запуск Mini App без поллинга: своя `demo.db`, StubBot, ссылки с подписанным initData; `render_screens.py` — PNG-preview Telegram-экранов мастера. Не используется в проде.
- `demo.py` — демо-режимы; `cleanup_demo_data` трогает только данные с меткой «(демо)».
- `tests/` — pytest.

## Запуск и тесты
- Установка: `pip install -r requirements.txt`, конфиг — скопировать `.env.example` в `.env`.
- Запуск: `python bot.py`.
- Тесты: `pytest` (все должны быть зелёными перед коммитом).

## Ограничения виджетов Telegram
Нельзя: `querySelectorAll`, `Intl`, `Array.find`, `hover:`-стили, именованные шрифты, внутренний `overflow:auto`. Высота виджета — авто по контенту с капом строк. Не менять `.env`, `amvera.yml` и схему существующих таблиц без явного запроса.
