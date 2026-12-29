import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from config import DB_PATH, MASTER_ID, TZ

LOCAL_TZ = TZ
UTC = timezone.utc
INVITE_AFTER_DAYS = 21
CLIENT_BOOKING_DAYS = 21


class SlotUnavailable(ValueError):
    pass


class QuoteChanged(ValueError):
    pass


def service_quote(service) -> list:
    """Точные условия новой записи, не снимок старого визита."""
    return [service["name"], service["price"], service["duration_min"]]


# Единые границы параметров услуги: используются Telegram-меню, Mini App и БД.
SERVICE_NAME_MAX = 100
PRICE_MIN = 0
PRICE_MAX = 1_000_000
DURATION_MIN = 5
DURATION_MAX = 720


def validate_service_params(name: str, price: int, duration_min: int) -> None:
    if not name.strip() or len(name.strip()) > SERVICE_NAME_MAX:
        raise ValueError(f"Название услуги: 1–{SERVICE_NAME_MAX} символов")
    if not PRICE_MIN <= price <= PRICE_MAX:
        raise ValueError(f"Цена должна быть от {PRICE_MIN} до {PRICE_MAX} ₽")
    if not DURATION_MIN <= duration_min <= DURATION_MAX:
        raise ValueError(f"Длительность должна быть от {DURATION_MIN} до {DURATION_MAX} минут")


def utc_now() -> datetime:
    return datetime.now(UTC)


def client_day_allowed(day: date) -> bool:
    today = utc_now().astimezone(LOCAL_TZ).date()
    return today <= day < today + timedelta(days=CLIENT_BOOKING_DAYS)


def to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Дата и время должны содержать часовой пояс")
    return value.astimezone(UTC)


def db_time(value: datetime) -> str:
    return to_utc(value).isoformat(timespec="seconds")


def from_db_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def local_time(value: str) -> datetime:
    return from_db_time(value).astimezone(LOCAL_TZ)


# Единые алиасы выборок записей (SB-11): в контексте booking привычные поля
# — снимки услуги на момент записи, а не текущие значения прайса.
BOOKING_SERVICE_SELECT = (
    "b.service_name_snapshot AS service_name, "
    "b.service_price_snapshot AS price, "
    "b.service_duration_min_snapshot AS duration_min"
)


class SalonDB:
    def __init__(self, path: str | Path = DB_PATH, master_id: int = MASTER_ID):
        self.path = str(path)
        self.master_id = master_id
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, timeout=5, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self._create_schema()

    def _create_schema(self) -> None:
        self.conn.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS masters (
                tg_id INTEGER PRIMARY KEY,
                username TEXT,
                reinvite_days INTEGER NOT NULL DEFAULT {INVITE_AFTER_DAYS},
                min_notice_hours INTEGER NOT NULL DEFAULT 2,
                slot_step_min INTEGER NOT NULL DEFAULT 30,
                demo_mode INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS services (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                name TEXT NOT NULL,
                price INTEGER NOT NULL,
                duration_min INTEGER NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS schedules (
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6),
                is_working INTEGER NOT NULL,
                work_start TEXT NOT NULL,
                work_end TEXT NOT NULL,
                break_start TEXT,
                break_end TEXT,
                PRIMARY KEY(master_id, weekday)
            );
            CREATE TABLE IF NOT EXISTS clients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                tg_id INTEGER,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                reinvite_opt_out INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                client_id INTEGER NOT NULL REFERENCES clients(id),
                service_id INTEGER NOT NULL REFERENCES services(id),
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active', 'cancelled', 'done')),
                source TEXT NOT NULL CHECK(source IN ('link', 'manual', 'reinvite')),
                reinvited_from_id INTEGER REFERENCES bookings(id),
                created_at TEXT NOT NULL,
                reminder24_sent INTEGER NOT NULL DEFAULT 0,
                reminder1_sent INTEGER NOT NULL DEFAULT 0,
                reinvite_sent INTEGER NOT NULL DEFAULT 0,
                service_name_snapshot TEXT NOT NULL DEFAULT '',
                service_price_snapshot INTEGER NOT NULL DEFAULT 0,
                service_duration_min_snapshot INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_bookings_master_status_time
                ON bookings(master_id, status, start_at, end_at);
            CREATE INDEX IF NOT EXISTS idx_bookings_client_status
                ON bookings(client_id, status);
            CREATE TABLE IF NOT EXISTS blocks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                reason TEXT
            );
            -- Stage 9.4: явные связи переносов. Цепочка old→new считается одним
            -- логическим визитом в statistics(); reinvited_from_id не перегружаем.
            CREATE TABLE IF NOT EXISTS booking_reschedules (
                old_booking_id INTEGER NOT NULL REFERENCES bookings(id),
                new_booking_id INTEGER NOT NULL REFERENCES bookings(id),
                rescheduled_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_reschedules_new
                ON booking_reschedules(new_booking_id);
            -- Метки создаются только вместе с явными демо-данными.
            CREATE TABLE IF NOT EXISTS demo_entities (
                master_id INTEGER NOT NULL REFERENCES masters(tg_id),
                kind TEXT NOT NULL CHECK(kind IN ('client', 'service', 'block')),
                entity_id INTEGER NOT NULL,
                PRIMARY KEY(master_id, kind, entity_id)
            );
            """
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO masters(tg_id, created_at) VALUES (?, ?)",
            (self.master_id, db_time(utc_now())),
        )
        self._migrate_booking_snapshots()

    # Аддитивная миграция SB-11: снимки услуги на момент записи.
    SNAPSHOT_COLUMNS = {
        "service_name_snapshot": "TEXT NOT NULL DEFAULT ''",
        "service_price_snapshot": "INTEGER NOT NULL DEFAULT 0",
        "service_duration_min_snapshot": "INTEGER NOT NULL DEFAULT 0",
    }

    def _migrate_booking_snapshots(self) -> None:
        """Транзакционная идемпотентная миграция: колонки добавляются при
        отсутствии (по PRAGMA table_info), legacy-строки заполняются один раз
        из связанной услуги — это лучшие доступные данные, прежние значения
        до миграции восстановить невозможно. Цена 0 ₽ — валидное значение,
        признаком незаполненности служит только пустое имя снимка."""
        columns = {row[1] for row in self.conn.execute("PRAGMA table_info(bookings)")}
        with self.transaction() as conn:
            for name, ddl in self.SNAPSHOT_COLUMNS.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE bookings ADD COLUMN {name} {ddl}")
            conn.execute(
                """
                UPDATE bookings SET
                    service_name_snapshot = (
                        SELECT name FROM services WHERE id = bookings.service_id
                    ),
                    service_price_snapshot = (
                        SELECT price FROM services WHERE id = bookings.service_id
                    ),
                    service_duration_min_snapshot = (
                        SELECT duration_min FROM services WHERE id = bookings.service_id
                    )
                WHERE service_name_snapshot = ''
                """
            )

    @contextmanager
    def transaction(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def close(self) -> None:
        self.conn.close()

    def get_master(self) -> sqlite3.Row:
        return self.conn.execute("SELECT * FROM masters WHERE tg_id = ?", (self.master_id,)).fetchone()

    def update_master(self, **values) -> None:
        allowed = {"username", "reinvite_days", "min_notice_hours", "slot_step_min", "demo_mode"}
        if not values or not set(values) <= allowed:
            raise ValueError("Неизвестные настройки мастера")
        fields = ", ".join(f"{key} = ?" for key in values)
        with self.transaction() as conn:
            conn.execute(
                f"UPDATE masters SET {fields} WHERE tg_id = ?",
                (*values.values(), self.master_id),
            )

    def _mark_demo(self, conn, kind: str, entity_id: int) -> None:
        conn.execute(
            "INSERT INTO demo_entities(master_id, kind, entity_id) VALUES (?, ?, ?)",
            (self.master_id, kind, entity_id),
        )

    def demo_has_real_clients(self) -> bool:
        return bool(self.conn.execute(
            """SELECT 1 FROM clients c WHERE c.master_id = ? AND NOT EXISTS (
                 SELECT 1 FROM demo_entities d WHERE d.master_id = c.master_id
                 AND d.kind = 'client' AND d.entity_id = c.id) LIMIT 1""",
            (self.master_id,),
        ).fetchone())

    def add_service(self, name: str, price: int, duration_min: int, *, demo: bool = False) -> int:
        validate_service_params(name, price, duration_min)
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO services(master_id, name, price, duration_min) VALUES (?, ?, ?, ?)",
                (self.master_id, name.strip(), price, duration_min),
            )
            if demo:
                self._mark_demo(conn, "service", cursor.lastrowid)
            return cursor.lastrowid

    def get_service(self, service_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM services WHERE id = ? AND master_id = ?",
            (service_id, self.master_id),
        ).fetchone()

    def list_services(self, include_inactive: bool = False) -> list[sqlite3.Row]:
        condition = "" if include_inactive else "AND is_active = 1"
        return self.conn.execute(
            f"SELECT * FROM services WHERE master_id = ? {condition} ORDER BY id",
            (self.master_id,),
        ).fetchall()

    def set_schedule(
        self,
        weekday: int,
        is_working: bool,
        work_start: str = "10:00",
        work_end: str = "19:00",
        break_start: str | None = None,
        break_end: str | None = None,
    ) -> None:
        if weekday not in range(7):
            raise ValueError("День недели должен быть от 0 до 6")
        if bool(break_start) != bool(break_end):
            raise ValueError("Нужны обе границы перерыва")
        if is_working:
            if time.fromisoformat(work_start) >= time.fromisoformat(work_end):
                raise ValueError("Начало рабочего дня должно быть раньше конца")
            if break_start and break_end:
                pause_start = time.fromisoformat(break_start)
                pause_end = time.fromisoformat(break_end)
                if pause_start >= pause_end:
                    raise ValueError("Начало перерыва должно быть раньше конца")
                if pause_start < time.fromisoformat(work_start) or pause_end > time.fromisoformat(work_end):
                    raise ValueError("Перерыв должен быть внутри рабочего дня")
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO schedules(master_id, weekday, is_working, work_start, work_end, break_start, break_end)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(master_id, weekday) DO UPDATE SET
                    is_working = excluded.is_working,
                    work_start = excluded.work_start,
                    work_end = excluded.work_end,
                    break_start = excluded.break_start,
                    break_end = excluded.break_end
                """,
                (
                    self.master_id,
                    weekday,
                    int(is_working),
                    work_start,
                    work_end,
                    break_start,
                    break_end,
                ),
            )

    def get_schedules(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM schedules WHERE master_id = ? ORDER BY weekday",
            (self.master_id,),
        ).fetchall()

    def schedule_conflicts(
        self,
        weekday: int,
        is_working: bool,
        work_start: str,
        work_end: str,
        break_start: str | None = None,
        break_end: str | None = None,
        now: datetime | None = None,
    ) -> list[sqlite3.Row]:
        """Будущие активные записи, которые станут недействительными при новом
        расписании дня недели. Прошедшие, завершённые и отменённые не считаются."""
        now = now or utc_now()
        rows = self.conn.execute(
            f"""
            SELECT b.*, {BOOKING_SERVICE_SELECT},
                   c.tg_id, c.name AS client_name, c.phone
            FROM bookings b
            JOIN clients c ON c.id = b.client_id
            WHERE b.master_id = ? AND b.status = 'active' AND b.start_at >= ?
            ORDER BY b.start_at
            """,
            (self.master_id, db_time(to_utc(now))),
        ).fetchall()
        conflicts = []
        for row in rows:
            start_local = local_time(row["start_at"])
            if start_local.weekday() != weekday:
                continue
            end_local = local_time(row["end_at"])
            day = start_local.date()
            conflict = not is_working
            if not conflict:
                day_start = datetime.combine(day, time.fromisoformat(work_start), LOCAL_TZ)
                day_end = datetime.combine(day, time.fromisoformat(work_end), LOCAL_TZ)
                conflict = start_local < day_start or end_local > day_end
            if not conflict and break_start and break_end:
                pause_start = datetime.combine(day, time.fromisoformat(break_start), LOCAL_TZ)
                pause_end = datetime.combine(day, time.fromisoformat(break_end), LOCAL_TZ)
                conflict = start_local < pause_end and pause_start < end_local
            if conflict:
                conflicts.append(row)
        return conflicts

    def add_block(self, day: date, start_time: str, end_time: str, reason: str | None = None, *, demo: bool = False) -> int:
        start = time.fromisoformat(start_time)
        end = time.fromisoformat(end_time)
        if start >= end:
            raise ValueError("Конец блокировки должен быть позже начала")
        block_start = datetime.combine(day, start, LOCAL_TZ)
        block_end = datetime.combine(day, end, LOCAL_TZ)
        # Проверка конфликта и INSERT — в одной транзакции (BEGIN IMMEDIATE):
        # параллельная запись не может проскочить между SELECT и INSERT.
        with self.transaction() as conn:
            conflict = conn.execute(
                """
                SELECT b.start_at, b.end_at, c.name AS client_name
                FROM bookings b JOIN clients c ON c.id = b.client_id
                WHERE b.master_id = ? AND b.status = 'active'
                  AND b.start_at < ? AND b.end_at > ?
                ORDER BY b.start_at LIMIT 1
                """,
                (self.master_id, db_time(block_end), db_time(block_start)),
            ).fetchone()
            if conflict:
                local_start = local_time(conflict["start_at"])
                local_end = local_time(conflict["end_at"])
                raise ValueError(
                    "На это время есть запись: "
                    f"{conflict['client_name']}, {local_start:%d.%m %H:%M}–{local_end:%H:%M}. "
                    "Сначала перенесите или отмените её."
                )
            cursor = conn.execute(
                "INSERT INTO blocks(master_id, date, start_time, end_time, reason) VALUES (?, ?, ?, ?, ?)",
                (self.master_id, day.isoformat(), start_time, end_time, reason or None),
            )
            if demo:
                self._mark_demo(conn, "block", cursor.lastrowid)
            return cursor.lastrowid

    def get_block(self, block_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM blocks WHERE id = ? AND master_id = ?",
            (block_id, self.master_id),
        ).fetchone()

    def list_blocks(self, from_date: date | None = None) -> list[sqlite3.Row]:
        if from_date is None:
            return self.conn.execute(
                "SELECT * FROM blocks WHERE master_id = ? ORDER BY date, start_time",
                (self.master_id,),
            ).fetchall()
        return self.conn.execute(
            "SELECT * FROM blocks WHERE master_id = ? AND date >= ? ORDER BY date, start_time",
            (self.master_id, from_date.isoformat()),
        ).fetchall()

    def delete_block(self, block_id: int) -> sqlite3.Row:
        with self.transaction() as conn:
            block = self.get_block(block_id)
            if not block:
                raise ValueError("Блок не найден")
            conn.execute("DELETE FROM blocks WHERE id = ?", (block_id,))
            return block

    def upsert_client(self, tg_id: int, name: str, phone: str) -> int:
        if not name.strip() or not phone.strip():
            raise ValueError("Имя и телефон обязательны")
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM clients WHERE master_id = ? AND tg_id = ? ORDER BY id LIMIT 1",
                (self.master_id, tg_id),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE clients SET name = ?, phone = ? WHERE id = ?",
                    (name.strip(), phone.strip(), row["id"]),
                )
                return row["id"]
            cursor = conn.execute(
                "INSERT INTO clients(master_id, tg_id, name, phone, created_at) VALUES (?, ?, ?, ?, ?)",
                (self.master_id, tg_id, name.strip(), phone.strip(), db_time(utc_now())),
            )
            return cursor.lastrowid

    def create_client(self, tg_id: int | None, name: str, phone: str, *, demo: bool = False) -> int:
        if demo and tg_id != self.master_id:
            raise ValueError("Демо разрешено только для аккаунта мастера")
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO clients(master_id, tg_id, name, phone, created_at) VALUES (?, ?, ?, ?, ?)",
                (self.master_id, tg_id, name.strip(), phone.strip(), db_time(utc_now())),
            )
            if demo:
                self._mark_demo(conn, "client", cursor.lastrowid)
            return cursor.lastrowid

    def get_client(self, client_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM clients WHERE id = ? AND master_id = ?",
            (client_id, self.master_id),
        ).fetchone()

    def get_client_by_tg(self, tg_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM clients WHERE master_id = ? AND tg_id = ? ORDER BY id LIMIT 1",
            (self.master_id, tg_id),
        ).fetchone()

    def get_booking(self, booking_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            f"""
            SELECT b.*, {BOOKING_SERVICE_SELECT}, s.is_active,
                   c.tg_id, c.name AS client_name, c.phone, c.reinvite_opt_out,
                   m.reinvite_days,
                   CASE WHEN c.tg_id = m.tg_id AND EXISTS (
                       SELECT 1 FROM demo_entities d WHERE d.master_id = m.tg_id
                       AND d.kind = 'client' AND d.entity_id = c.id
                   ) THEN 1 ELSE 0 END AS demo_mode
            FROM bookings b
            JOIN services s ON s.id = b.service_id
            JOIN clients c ON c.id = b.client_id
            JOIN masters m ON m.tg_id = b.master_id
            WHERE b.id = ? AND b.master_id = ?
            """,
            (booking_id, self.master_id),
        ).fetchone()

    def active_booking_for_client(self, client_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM bookings WHERE client_id = ? AND status = 'active' ORDER BY start_at LIMIT 1",
            (client_id,),
        ).fetchone()

    def _slot_available(
        self,
        conn: sqlite3.Connection,
        duration_min: int,
        master: sqlite3.Row,
        start: datetime,
        now: datetime,
        exclude_booking_id: int | None = None,
    ) -> bool:
        start_utc = to_utc(start)
        end_utc = start_utc + timedelta(minutes=duration_min)
        if start_utc < to_utc(now) + timedelta(hours=master["min_notice_hours"]):
            return False
        start_local = start_utc.astimezone(LOCAL_TZ)
        end_local = end_utc.astimezone(LOCAL_TZ)
        if start_local.date() != end_local.date():
            return False
        schedule = conn.execute(
            "SELECT * FROM schedules WHERE master_id = ? AND weekday = ?",
            (self.master_id, start_local.weekday()),
        ).fetchone()
        if not schedule or not schedule["is_working"]:
            return False
        work_start = datetime.combine(start_local.date(), time.fromisoformat(schedule["work_start"]), LOCAL_TZ)
        work_end = datetime.combine(start_local.date(), time.fromisoformat(schedule["work_end"]), LOCAL_TZ)
        if start_local < work_start or end_local > work_end:
            return False
        # Слот обязан лежать на сетке available_slots: от work_start с шагом мастера.
        if (start_local - work_start) % timedelta(minutes=master["slot_step_min"]):
            return False
        if schedule["break_start"] and schedule["break_end"]:
            break_start = datetime.combine(start_local.date(), time.fromisoformat(schedule["break_start"]), LOCAL_TZ)
            break_end = datetime.combine(start_local.date(), time.fromisoformat(schedule["break_end"]), LOCAL_TZ)
            if start_local < break_end and break_start < end_local:
                return False
        exclusion = "AND id != ?" if exclude_booking_id is not None else ""
        params: list = [self.master_id, db_time(end_utc), db_time(start_utc)]
        if exclude_booking_id is not None:
            params.append(exclude_booking_id)
        conflict = conn.execute(
            f"""
            SELECT 1 FROM bookings
            WHERE master_id = ? AND status = 'active'
              AND start_at < ? AND end_at > ? {exclusion}
            LIMIT 1
            """,
            params,
        ).fetchone()
        if conflict:
            return False
        for block in conn.execute(
            "SELECT * FROM blocks WHERE master_id = ? AND date = ?",
            (self.master_id, start_local.date().isoformat()),
        ):
            block_start = datetime.combine(start_local.date(), time.fromisoformat(block["start_time"]), LOCAL_TZ)
            block_end = datetime.combine(start_local.date(), time.fromisoformat(block["end_time"]), LOCAL_TZ)
            if start_local < block_end and block_start < end_local:
                return False
        return True

    def available_slots(
        self,
        service_id: int,
        day: date,
        now: datetime | None = None,
        duration_min: int | None = None,
        exclude_booking_id: int | None = None,
        allow_inactive_service: bool = False,
    ) -> list[datetime]:
        service = self.get_service(service_id)
        master = self.get_master()
        # allow_inactive_service — только внутренний сценарий переноса записи,
        # чья услуга мягко отключена (снимки SB-11 уже сохранены); из публичного
        # API не пробрасывается, сетка новой записи не меняется.
        if not service or (not service["is_active"] and not allow_inactive_service):
            return []
        schedule = self.conn.execute(
            "SELECT * FROM schedules WHERE master_id = ? AND weekday = ?",
            (self.master_id, day.weekday()),
        ).fetchone()
        if not schedule or not schedule["is_working"]:
            return []
        now = now or utc_now()
        work_start = datetime.combine(day, time.fromisoformat(schedule["work_start"]), LOCAL_TZ)
        work_end = datetime.combine(day, time.fromisoformat(schedule["work_end"]), LOCAL_TZ)
        step = timedelta(minutes=master["slot_step_min"])
        # SB-11: по умолчанию — актуальная длительность услуги; при переносе
        # передают историческую длительность записи и id исключаемой записи.
        duration_value = duration_min if duration_min is not None else service["duration_min"]
        duration = timedelta(minutes=duration_value)
        result = []
        candidate = work_start
        while candidate + duration <= work_end:
            if self._slot_available(
                self.conn, duration_value, master, candidate, now,
                exclude_booking_id=exclude_booking_id,
            ):
                result.append(candidate.astimezone(UTC))
            candidate += step
        return result

    def available_dates(
        self,
        service_id: int,
        days: int = 21,
        now: datetime | None = None,
        duration_min: int | None = None,
        exclude_booking_id: int | None = None,
        allow_inactive_service: bool = False,
    ) -> list[date]:
        now = now or utc_now()
        first_day = now.astimezone(LOCAL_TZ).date()
        return [
            day
            for offset in range(days)
            if (day := first_day + timedelta(days=offset))
            and self.available_slots(
                service_id, day, now,
                duration_min=duration_min, exclude_booking_id=exclude_booking_id,
                allow_inactive_service=allow_inactive_service,
            )
        ]

    def next_slots(
        self,
        service_id: int,
        limit: int = 7,
        days: int = 14,
        now: datetime | None = None,
    ) -> list[datetime]:
        now = now or utc_now()
        first_day = now.astimezone(LOCAL_TZ).date()
        result = []
        for offset in range(days):
            result.extend(self.available_slots(service_id, first_day + timedelta(days=offset), now))
            if len(result) >= limit:
                return result[:limit]
        return result

    def _insert_booking(
        self,
        conn: sqlite3.Connection,
        client_id: int,
        service_id: int,
        start_at: datetime,
        source: str,
        reinvited_from_id: int | None,
        now: datetime | None,
        expected_quote: list | None = None,
    ) -> int:
        """Проверка слота и INSERT внутри уже открытой транзакции вызывающего."""
        client = conn.execute(
            "SELECT * FROM clients WHERE id = ? AND master_id = ?",
            (client_id, self.master_id),
        ).fetchone()
        service = conn.execute(
            "SELECT * FROM services WHERE id = ? AND master_id = ? AND is_active = 1",
            (service_id, self.master_id),
        ).fetchone()
        if not client or not service:
            raise ValueError("Клиент или услуга не найдены")
        if expected_quote is not None and service_quote(service) != expected_quote:
            raise QuoteChanged("Условия услуги изменились. Проверьте стоимость и длительность заново.")
        if not self._slot_available(
            conn, service["duration_min"], self.get_master(), start_at, now or utc_now()
        ):
            raise SlotUnavailable("Это время уже недоступно")
        start_utc = to_utc(start_at)
        end_utc = start_utc + timedelta(minutes=service["duration_min"])
        created = now or utc_now()
        # Снимок услуги из той же транзакции, что проверка и INSERT (SB-11).
        cursor = conn.execute(
            """
            INSERT INTO bookings(
                master_id, client_id, service_id, start_at, end_at, status,
                source, reinvited_from_id, created_at,
                service_name_snapshot, service_price_snapshot,
                service_duration_min_snapshot
            ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            """,
            (
                self.master_id,
                client_id,
                service_id,
                db_time(start_utc),
                db_time(end_utc),
                source,
                reinvited_from_id,
                db_time(created),
                service["name"],
                service["price"],
                service["duration_min"],
            ),
        )
        return cursor.lastrowid

    def create_booking(
        self,
        client_id: int,
        service_id: int,
        start_at: datetime,
        source: str = "link",
        reinvited_from_id: int | None = None,
        now: datetime | None = None,
        *, expected_quote: list | None = None,
    ) -> int:
        if source not in {"link", "manual", "reinvite"}:
            raise ValueError("Неизвестный источник записи")
        with self.transaction() as conn:
            return self._insert_booking(
                conn, client_id, service_id, start_at, source, reinvited_from_id, now, expected_quote
            )

    def create_client_with_booking(
        self,
        tg_id: int | None,
        name: str,
        phone: str,
        service_id: int,
        start_at: datetime,
        source: str = "link",
        reinvited_from_id: int | None = None,
        now: datetime | None = None,
        *, expected_quote: list | None = None, demo: bool = False,
    ) -> int:
        """Клиент (создать/обновить) и бронь — одна транзакция. При занятом слоте
        новый клиент не создаётся, а профиль существующего не изменяется."""
        if source not in {"link", "manual", "reinvite"}:
            raise ValueError("Неизвестный источник записи")
        if not name.strip() or not phone.strip():
            raise ValueError("Имя и телефон обязательны")
        if demo and tg_id != self.master_id:
            raise ValueError("Демо разрешено только для аккаунта мастера")
        with self.transaction() as conn:
            client_id = None
            if tg_id is not None:
                row = conn.execute(
                    "SELECT id FROM clients WHERE master_id = ? AND tg_id = ? ORDER BY id LIMIT 1",
                    (self.master_id, tg_id),
                ).fetchone()
                client_id = row["id"] if row else None
            if client_id is not None:
                if demo and not conn.execute("SELECT 1 FROM demo_entities WHERE master_id=? AND kind='client' AND entity_id=?", (self.master_id, client_id)).fetchone():
                    raise ValueError("Демо требует отдельной базы")
                conn.execute(
                    "UPDATE clients SET name = ?, phone = ? WHERE id = ?",
                    (name.strip(), phone.strip(), client_id),
                )
            else:
                cursor = conn.execute(
                    "INSERT INTO clients(master_id, tg_id, name, phone, created_at) VALUES (?, ?, ?, ?, ?)",
                    (self.master_id, tg_id, name.strip(), phone.strip(), db_time(utc_now())),
                )
                client_id = cursor.lastrowid
                if demo:
                    self._mark_demo(conn, "client", client_id)
            return self._insert_booking(
                conn, client_id, service_id, start_at, source, reinvited_from_id, now, expected_quote
            )

    def cancel_booking(self, booking_id: int) -> sqlite3.Row:
        with self.transaction() as conn:
            booking = self.get_booking(booking_id)
            if not booking or booking["status"] != "active":
                raise ValueError("Активная запись не найдена")
            conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
            return booking

    def reschedule_booking(
        self,
        booking_id: int,
        start_at: datetime,
        now: datetime | None = None,
    ) -> int:
        """Перенос времени существующего визита (SB-11): снимки услуги и
        историческая длительность копируются из старой записи без изменений —
        позднее редактирование прайса на перенос не влияет."""
        with self.transaction() as conn:
            old = self.get_booking(booking_id)
            if not old or old["status"] != "active":
                raise ValueError("Активная запись не найдена")
            # Перенос — изменение времени существующего визита: мягко отключённая
            # услуга допустима (снимки сохранены), отклоняется только физически
            # удалённая. Новая запись на отключённую услугу по-прежнему невозможна.
            service = self.get_service(old["service_id"])
            if not service:
                raise ValueError("Услуга больше недоступна")
            duration = old["service_duration_min_snapshot"]
            if not self._slot_available(
                conn,
                duration,
                self.get_master(),
                start_at,
                now or utc_now(),
                exclude_booking_id=booking_id,
            ):
                raise SlotUnavailable("Это время уже недоступно")
            start_utc = to_utc(start_at)
            end_utc = start_utc + timedelta(minutes=duration)
            cursor = conn.execute(
                """
                INSERT INTO bookings(
                    master_id, client_id, service_id, start_at, end_at, status,
                    source, reinvited_from_id, created_at,
                    service_name_snapshot, service_price_snapshot,
                    service_duration_min_snapshot,
                    reminder24_sent, reminder1_sent
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.master_id,
                    old["client_id"],
                    old["service_id"],
                    db_time(start_utc),
                    db_time(end_utc),
                    old["source"],
                    old["reinvited_from_id"],
                    db_time(utc_now()),
                    old["service_name_snapshot"],
                    old["service_price_snapshot"],
                    old["service_duration_min_snapshot"],
                    # Уже отправленные напоминания не повторяются после переноса.
                    old["reminder24_sent"],
                    old["reminder1_sent"],
                ),
            )
            new_id = cursor.lastrowid
            # Обе операции находятся в одной транзакции: при сбое старая запись не исчезнет.
            # Reminder-флаги перемещаются на новую запись, а на старой обнуляются:
            # повторной отправки нет (статус cancelled и так исключает её из
            # due_reminders), а statistics() не считает одно сообщение дважды.
            conn.execute(
                """
                UPDATE bookings
                SET status = 'cancelled', reminder24_sent = 0, reminder1_sent = 0
                WHERE id = ?
                """,
                (booking_id,),
            )
            # Явная связь переноса в той же транзакции: при сбое не остаётся
            # ни частичного переноса, ни частичной связи (Stage 9.4).
            conn.execute(
                "INSERT INTO booking_reschedules(old_booking_id, new_booking_id, rescheduled_at) VALUES (?, ?, ?)",
                (booking_id, new_id, db_time(now or utc_now())),
            )
            return new_id

    def reschedule_root_and_count(self, booking_id: int) -> tuple[int, int]:
        """(id первоначальной записи, число переносов) — для стабильного UID
        и растущего SEQUENCE календарного события при переносах (Stage 10)."""
        root, count, seen = booking_id, 0, {booking_id}
        while True:
            row = self.conn.execute(
                """
                SELECT old_booking_id FROM booking_reschedules
                WHERE new_booking_id = ?
                ORDER BY rescheduled_at DESC LIMIT 1
                """,
                (root,),
            ).fetchone()
            if not row or row["old_booking_id"] in seen:
                return root, count
            root = row["old_booking_id"]
            count += 1
            seen.add(root)

    def _client_profile_ids_for_tg(self, conn, tg_id: int) -> list[int]:
        """Только профили подтверждённого Telegram ID. Телефон не доказывает
        владение ручной записью: такие запросы проверяет сам мастер."""
        rows = conn.execute(
            "SELECT id FROM clients WHERE master_id = ? AND tg_id = ?",
            (self.master_id, tg_id),
        ).fetchall()
        return [row["id"] for row in rows]

    def active_bookings_for_deletion(self, tg_id: int) -> list[sqlite3.Row]:
        """Активные записи, которые будут удалены вместе с данными клиента:
        нужны обработчику, чтобы уведомить мастера и обновить виджет дня."""
        with self.lock:
            ids = self._client_profile_ids_for_tg(self.conn, tg_id)
            if not ids:
                return []
            placeholders = ",".join("?" for _ in ids)
            return self.conn.execute(
                f"""
                SELECT b.*, {BOOKING_SERVICE_SELECT},
                       c.tg_id, c.name AS client_name, c.phone, c.reinvite_opt_out
                FROM bookings b JOIN clients c ON c.id = b.client_id
                WHERE b.master_id = ? AND b.status = 'active'
                  AND b.client_id IN ({placeholders})
                ORDER BY b.start_at
                """,
                (self.master_id, *ids),
            ).fetchall()

    def delete_client_data(self, tg_id: int) -> int:
        """Удаляет данные клиента этого мастера только по tg_id:
        связи переносов, записи и профили.
        Возвращает число удалённых профилей (0 — данных нет)."""
        with self.transaction() as conn:
            ids = self._client_profile_ids_for_tg(conn, tg_id)
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            booking_rows = conn.execute(
                f"SELECT id FROM bookings WHERE master_id = ? AND client_id IN ({placeholders})",
                (self.master_id, *ids),
            ).fetchall()
            booking_ids = [row["id"] for row in booking_rows]
            if booking_ids:
                b_ph = ",".join("?" for _ in booking_ids)
                conn.execute(
                    f"DELETE FROM booking_reschedules WHERE old_booking_id IN ({b_ph}) OR new_booking_id IN ({b_ph})",
                    (*booking_ids, *booking_ids),
                )
                conn.execute(
                    f"UPDATE bookings SET reinvited_from_id = NULL WHERE master_id = ? AND reinvited_from_id IN ({b_ph})",
                    (self.master_id, *booking_ids),
                )
                conn.execute(
                    f"DELETE FROM bookings WHERE master_id = ? AND id IN ({b_ph})",
                    (self.master_id, *booking_ids),
                )
            conn.execute(
                f"DELETE FROM clients WHERE master_id = ? AND id IN ({placeholders})",
                (self.master_id, *ids),
            )
            conn.execute(
                f"DELETE FROM demo_entities WHERE master_id = ? AND kind = 'client' AND entity_id IN ({placeholders})",
                (self.master_id, *ids),
            )
            return len(ids)

    def due_reminders(self, kind: str, now: datetime) -> list[sqlite3.Row]:
        if kind not in {"reminder24_sent", "reminder1_sent"}:
            raise ValueError("Неизвестный тип напоминания")
        now = to_utc(now)
        if kind == "reminder24_sent":
            lower, upper = now + timedelta(hours=1), now + timedelta(hours=24)
            # Отдельное напоминание за 24 часа не шлём для записи, созданной
            # менее чем за сутки до визита: клиент уже получил подтверждение,
            # а за час придёт напоминание за 1 час.
            created_condition = "AND unixepoch(b.created_at) <= unixepoch(b.start_at) - 86400"
        else:
            lower, upper = now, now + timedelta(hours=1)
            created_condition = ""
        return self.conn.execute(
            f"""
            SELECT b.*, {BOOKING_SERVICE_SELECT},
                   c.tg_id, c.name AS client_name, c.phone, c.reinvite_opt_out
            FROM bookings b
            JOIN clients c ON c.id = b.client_id
            WHERE b.master_id = ? AND b.status = 'active' AND b.{kind} = 0
              AND c.tg_id IS NOT NULL AND b.start_at > ? AND b.start_at <= ?
              {created_condition}
            ORDER BY b.start_at
            """,
            (self.master_id, db_time(lower), db_time(upper)),
        ).fetchall()

    def mark_reminder_sent(self, booking_id: int, kind: str) -> None:
        if kind not in {"reminder24_sent", "reminder1_sent"}:
            raise ValueError("Неизвестный тип напоминания")
        with self.transaction() as conn:
            conn.execute(f"UPDATE bookings SET {kind} = 1 WHERE id = ?", (booking_id,))

    def complete_visits(self, now: datetime) -> int:
        with self.transaction() as conn:
            cursor = conn.execute(
                "UPDATE bookings SET status = 'done' WHERE master_id = ? AND status = 'active' AND end_at <= ?",
                (self.master_id, db_time(now)),
            )
            return cursor.rowcount

    def reinvites_due(self, now: datetime) -> list[sqlite3.Row]:
        now = to_utc(now)
        rows = self.conn.execute(
            f"""
            SELECT b.*, {BOOKING_SERVICE_SELECT}, s.is_active,
                   c.tg_id, c.name AS client_name, c.phone, c.reinvite_opt_out,
                   m.reinvite_days,
                   CASE WHEN c.tg_id = m.tg_id AND EXISTS (
                       SELECT 1 FROM demo_entities d WHERE d.master_id = m.tg_id
                       AND d.kind = 'client' AND d.entity_id = c.id
                   ) THEN 1 ELSE 0 END AS demo_mode
            FROM bookings b
            JOIN services s ON s.id = b.service_id
            JOIN clients c ON c.id = b.client_id
            JOIN masters m ON m.tg_id = b.master_id
            WHERE b.master_id = ? AND b.status = 'done'
              AND c.tg_id IS NOT NULL
            ORDER BY b.end_at DESC, b.id DESC
            """,
            (self.master_id,),
        ).fetchall()
        # Не отправляем старые приглашения даже после отправки последнего.
        latest = {}
        for row in rows:
            key = ("demo", row["client_id"]) if row["demo_mode"] else ("real", row["tg_id"])
            latest.setdefault(key, row)
        result = []
        for row in latest.values():
            if row["reinvite_sent"] or row["reinvite_opt_out"]:
                continue
            if row["demo_mode"]:
                active = self.active_booking_for_client(row["client_id"])
            else:
                active = self.conn.execute(
                    """SELECT 1 FROM bookings a JOIN clients ac ON ac.id = a.client_id
                       WHERE a.master_id = ? AND ac.tg_id = ? AND a.status = 'active'
                       LIMIT 1""",
                    (self.master_id, row["tg_id"]),
                ).fetchone()
                if self.conn.execute(
                    """SELECT 1 FROM clients WHERE master_id = ? AND tg_id = ?
                       AND reinvite_opt_out = 1 LIMIT 1""",
                    (self.master_id, row["tg_id"]),
                ).fetchone():
                    continue
            if active:
                continue
            interval = timedelta(seconds=60) if row["demo_mode"] else timedelta(days=row["reinvite_days"])
            if from_db_time(row["end_at"]) + interval <= now:
                result.append(row)
        return sorted(result, key=lambda row: (row["end_at"], row["id"]))

    def set_reinvite_opt_out(self, client_id: int, value: bool = True) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE clients SET reinvite_opt_out = ? WHERE id = ? AND master_id = ?",
                (int(value), client_id, self.master_id),
            )

    def set_reinvite_opt_out_by_tg(self, tg_id: int) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE clients SET reinvite_opt_out = 1 WHERE master_id = ? AND tg_id = ?",
                (self.master_id, tg_id),
            )

    def set_service_active(self, service_id: int, active: bool) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE services SET is_active = ? WHERE id = ? AND master_id = ?",
                (int(active), service_id, self.master_id),
            )

    def delete_service(self, service_id: int) -> None:
        # Мягкое удаление сохраняет название и цену в истории прошлых визитов.
        self.set_service_active(service_id, False)

    SERVICE_EDITABLE_FIELDS = frozenset({"name", "price", "duration_min"})

    def update_service(self, service_id: int, **fields) -> sqlite3.Row:
        """Точечное обновление услуги: только белый список полей
        name/price/duration_min. Существующие записи не меняются — их
        значения хранятся в snapshot-колонках (SB-11)."""
        unknown = set(fields) - self.SERVICE_EDITABLE_FIELDS
        if unknown:
            raise ValueError(f"Недопустимые поля услуги: {sorted(unknown)}")
        if not fields:
            raise ValueError("Нет полей для обновления")
        with self.transaction() as conn:
            service = conn.execute(
                "SELECT * FROM services WHERE id = ? AND master_id = ?",
                (service_id, self.master_id),
            ).fetchone()
            if not service:
                raise ValueError("Услуга не найдена")
            updated = dict(service)
            updated.update(fields)
            validate_service_params(
                updated["name"], updated["price"], updated["duration_min"]
            )
            assignments = ", ".join(f"{name} = ?" for name in fields)
            conn.execute(
                f"UPDATE services SET {assignments} WHERE id = ? AND master_id = ?",
                (*fields.values(), service_id, self.master_id),
            )
        return self.get_service(service_id)

    def upcoming_bookings(self, now: datetime, days: int = 2) -> list[sqlite3.Row]:
        first_day = now.astimezone(LOCAL_TZ).date()
        start = datetime.combine(first_day, time.min, LOCAL_TZ)
        end = start + timedelta(days=days)
        return self.conn.execute(
            f"""
            SELECT b.*, {BOOKING_SERVICE_SELECT},
                   c.tg_id, c.name AS client_name, c.phone, c.reinvite_opt_out
            FROM bookings b
            JOIN clients c ON c.id = b.client_id
            WHERE b.master_id = ? AND b.status = 'active'
              AND b.start_at >= ? AND b.start_at < ?
            ORDER BY b.start_at
            """,
            (self.master_id, db_time(start), db_time(end)),
        ).fetchall()

    def statistics(self, now: datetime | None = None) -> dict[str, dict[str, int]]:
        now = now or utc_now()

        def collect(since: datetime | None) -> dict[str, int]:
            rows = self.conn.execute(
                """
                SELECT b.id, b.status, b.source, b.created_at,
                       b.reminder24_sent, b.reminder1_sent,
                       b.service_price_snapshot AS price
                FROM bookings b
                WHERE b.master_id = ?
                """,
                (self.master_id,),
            ).fetchall()
            since_time = db_time(since) if since else None

            def fresh(row) -> bool:
                return since_time is None or row["created_at"] >= since_time

            # Напоминания — факт отправленных сообщений по строкам: перенос
            # перемещает флаги на новую запись и обнуляет старые (Stage 9.1),
            # поэтому одно сообщение не считается дважды.
            reminders = sum(
                row["reminder24_sent"] + row["reminder1_sent"] for row in rows if fresh(row)
            )
            # Цепочка переносов — один логический визит (Stage 9.4): источник и
            # created_at берём у первоначальной записи, статус и цену — у листа.
            # Переносы без связи (до Stage 9.4) считаются отдельными строками,
            # как раньше, — старые данные вручную не реконструируются.
            links = self.conn.execute(
                """
                SELECT r.old_booking_id AS old_id, r.new_booking_id AS new_id
                FROM booking_reschedules r
                JOIN bookings b ON b.id = r.old_booking_id
                WHERE b.master_id = ?
                """,
                (self.master_id,),
            ).fetchall()
            parent = {link["new_id"]: link["old_id"] for link in links}
            child = {link["old_id"]: link["new_id"] for link in links}
            by_id = {row["id"]: row for row in rows}

            def walk(booking_id: int, mapping: dict) -> int:
                while booking_id in mapping:
                    booking_id = mapping[booking_id]
                return booking_id

            chains: dict[int, tuple] = {}
            for row in rows:
                root_id = walk(row["id"], parent)
                if root_id in by_id:
                    chains[root_id] = (by_id[root_id], by_id[walk(root_id, child)])

            result = {
                "link": 0, "manual": 0, "reinvite": 0,
                "cancelled": 0, "reminders": reminders, "revenue": 0,
            }
            for root, leaf in chains.values():
                if not fresh(root):
                    continue
                if leaf["status"] == "cancelled":
                    result["cancelled"] += 1
                    continue
                result[root["source"]] += 1
                if leaf["status"] == "done":
                    result["revenue"] += leaf["price"]
            return result

        return {"all": collect(None), "last30": collect(now - timedelta(days=30))}
