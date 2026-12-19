# Stage 5 — клиентский Telegram-интерфейс и редактирование контактов

База: salon-booking-bot-stage4-3.zip (309 тестов, 4 часовых пояса).
Цель: компактный клиентский UI рядом с Mini App, полный текстовый fallback,
SB-12 (изменение имени/телефона на подтверждении). Mini App, его API,
схема БД, .env, amvera.yml и production-конфигурация не изменялись.

## Что сделано

1. **Компактные карточки.** Новые `texts.client_card` (услуга, дата · интервал,
   цена) и `texts.confirm_card` (то же + имя и телефон). Все динамические
   значения — через `esc_short` (экранирование с ограничением длины результата,
   без разрыва сущностей). Готовый HTML нигде не обрезается.

2. **«Мои записи».** Один экран: сводка `N записей` + записи кнопками,
   отсортированы по ближайшей дате (SQL ORDER BY start_at), кнопка «Записаться».
   Пустое состояние с кнопкой «Записаться» сохранено (CLIENT_NO_BOOKINGS).
   Запись открывается кнопкой `cbooking:{id}` в отдельную карточку с
   «Перенести», «Отменить», «Назад к записям».

3. **Перенос.** Владелец проверяется через общий `owned_booking`
   (запись active + tg_id), выбор новой даты/времени, занятый слот →
   alert SLOT_TAKEN + экран дат, после успеха — обновлённая карточка
   с действиями, уведомление мастера и refresh_master_day сохранены.

4. **Отмена двухшаговая.** `cancel:{id}` → «Да, отменить» / «Нет, назад»
   (texts.CANCEL_NO). «Нет, назад» возвращает карточку без изменений.
   Повторные/устаревшие нажатия (чужие, уже отменённые) → BOOKING_NOT_FOUND,
   без побочных эффектов.

5. **Fallback.** Сценарий услуга → дата → время → имя → телефон →
   подтверждение работает при пустом WEBAPP_PUBLIC_URL; при заданном URL
   /start и «Записаться» ведут только в Mini App (без дублирования).
   Значение читается динамически в `start_webapp_keyboard`/`open_booking` —
   после обнуления URL в рантайме (SB-04) новые экраны строятся fallback.

6. **SB-12.** На подтверждении кнопки «Изменить имя» и «Изменить телефон».
   Редактирование ставит флаг editing и возвращается на актуальное
   подтверждение; «Назад» (`confirm_back`) — без изменений. Некорректный
   ввод повторно спрашивает, данные не портятся. `update_data` точечно:
   service_id, start_at, второе поле, source, reinvited_from_id, client_id
   и прочие FSM-данные сохраняются. Запись создаётся только по «Подтвердить»;
   повторное нажатие — STALE_SCREEN без дубликата (проверено тестом).

## Сохранено

create_client_with_booking (атомарно), reschedule_booking, проверки владельца,
reinvite (source/reinvited_from_id), переиспользование имени/телефона,
уведомления мастера, refresh_master_day, scheduler и напоминания,
обработка отключённых услуг, NO_SERVICES, админ-UI Stage 4.2–4.3,
pending_schedule, SB-03/04/05/07. Обратная совместимость callback_data
старых сообщений (reschedule:/cancel:/cancel_yes:/cancel_no:) сохранена.

## Изменённые файлы

- `client.py` — экраны, карточки, owned_booking, edit_name/edit_phone/confirm_back,
  editing в save_name/save_phone, parse_mode=HTML в answer_or_edit.
- `keyboards.py` — client_bookings_keyboard, booking_card_actions,
  confirm_keyboard, back_to_confirm_keyboard.
- `texts.py` — client_card, confirm_card, client_bookings_summary,
  CLIENT_BOOKINGS_TITLE, CONFIRM_BOOKING, EDIT_NAME, EDIT_PHONE, CANCEL_NO.
- `local_demo/render_screens.py` — клиентские превью 29–33 (390 и 320 px).
- `tests/test_client_ux.py` — обновлён под новый список «Мои записей»
  (требование задания: записи кнопками + отдельная карточка; покрытие
  активной записи и действий сохранено).
- `tests/test_stage5.py` — новый, 21 тест.

## Тесты

- До: 309 passed (×4 окружения). После: **330 passed (×4)**.
- Прогоны: обычное окружение, TZ=UTC, TZ=Asia/Tokyo, TZ=America/New_York —
  везде 0 failed.

Новые проверки (tests/test_stage5.py): полный fallback через dispatcher;
единый вход при URL и после runtime-сброса (SB-04); пустые и множественные
«Мои записи» с сортировкой; чужие и устаревшие callback; перенос и занятый
слот; двухшаговая отмена и возврат; редактирование имени/телефона (в т.ч.
через Telegram-контакт); некорректный ввод и возврат без изменений;
сохранение reinvite/служебных FSM-данных; двойное подтверждение без
дубликата; HTML-экранирование и длинные значения; день без свободного времени.

## Превью

Локальные рендеры из реальных функций проекта (не скриншоты живого Telegram):
`local_demo/preview/29_client_bookings.png`, `30_client_card.png`,
`31_client_confirm.png`, `32_client_cancel.png`, `33_client_empty.png`
(+ версии 320 px в `local_demo/preview/mobile/`, contact sheets обновлены).
Проверка button overflow на 320/390 px — без нарушений.

## Проверено вручную/скриптами

- render_screens.py: лимиты caption и overflow на 320/390 px — зелёные.
- Mini App не трогали; его критический сценарий покрыт существующими
  тестами test_webapp.py — все зелёные.

## Архив

- `salon-booking-bot-stage5.zip` — полный исходник и тесты, без .env,
  токенов, .git, .venv, баз, WAL/SHM, __pycache__, .pyc, .pytest_cache,
  cloudflared.exe, urls.txt и zip-артефактов.
- SHA-256: см. финальное сообщение/коммит.

## Известные ограничения

- Живой Telegram прогон не выполнялся (production polling не запускался);
  клиентский контур проверен dispatcher-harness и прямыми вызовами.
- SB-01, SB-11, backups/restore, CI — вне объёма (следующие этапы).
- Деплой на Amvera не выполнялся.
