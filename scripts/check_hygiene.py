"""Проверка чистоты tracked-файлов репозитория (CI и локальный запуск).

Ищет запрещённые файлы (базы, WAL/SHM, кэши, .env, токены, ZIP, бинарники
демо) и похожие на секреты значения. Найденное значение в лог не выводится —
только путь и причина срабатывания. Код выхода 1 при любой находке.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ALLOWED_ENV = {".env.example"}
FORBIDDEN_NAMES = {"cloudflared.exe", "urls.txt"}
FORBIDDEN_SUFFIXES = (
    ".db", ".db-shm", ".db-wal", ".db-journal",
    ".sqlite", ".sqlite3", ".pyc", ".log", ".zip",
)
FORBIDDEN_PARTS = {".git", ".venv", "__pycache__", ".pytest_cache", "backups"}

SECRET_PATTERNS = {
    "похоже на токен Telegram-бота": re.compile(r"\b\d{8,12}:[0-9A-Za-z_-]{35}\b"),
    "похоже на приватный ключ": re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
}
# Тесты и пример конфигурации содержат заведомо фейковые значения.
SECRET_SCAN_SKIP_PREFIXES = ("tests/", "local_demo/", "docs/")
SECRET_SCAN_SKIP_NAMES = ALLOWED_ENV
SCAN_MAX_BYTES = 1_000_000


def classify_path(path_posix: str) -> str | None:
    """Причина запрета tracked-файла или None."""
    base = path_posix.rsplit("/", 1)[-1]
    lower = base.lower()
    if lower.endswith(".env") and base not in ALLOWED_ENV:
        return "env-файл с возможными секретами"
    if base in FORBIDDEN_NAMES:
        return "локальный артефакт демо-запуска"
    if lower.endswith(FORBIDDEN_SUFFIXES):
        return "база/кэш/архив не хранится в репозитории"
    parts = set(path_posix.split("/"))
    bad = parts & FORBIDDEN_PARTS
    if bad:
        return f"запрещённый каталог {sorted(bad)[0]}"
    return None


def find_secret_reason(path: Path) -> str | None:
    """Причина срабатывания по содержимому; само значение не возвращается."""
    try:
        if path.stat().st_size > SCAN_MAX_BYTES:
            return None
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    for reason, pattern in SECRET_PATTERNS.items():
        if pattern.search(text):
            return reason
    return None


def collect_problems(root: Path = ROOT) -> list[tuple[str, str]]:
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    problems: list[tuple[str, str]] = []
    for name in tracked:
        path_posix = name.replace("\\", "/")
        reason = classify_path(path_posix)
        if reason:
            problems.append((path_posix, reason))
            continue
        base = path_posix.rsplit("/", 1)[-1]
        if (
            path_posix.startswith(SECRET_SCAN_SKIP_PREFIXES)
            or base in SECRET_SCAN_SKIP_NAMES
        ):
            continue
        reason = find_secret_reason(root / path_posix)
        if reason:
            problems.append((path_posix, reason))
    return problems


def main() -> int:
    problems = collect_problems()
    for path, reason in problems:
        print(f"{path} — {reason}")
    if problems:
        print(f"Найдено проблем: {len(problems)}", file=sys.stderr)
        return 1
    print("OK: tracked-файлы чистые")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
