"""Stage 6: CI-конфигурация и проверка чистоты tracked-файлов."""

import subprocess
from pathlib import Path

import pytest

import scripts.check_hygiene as hygiene
from scripts.check_hygiene import classify_path, collect_problems, find_secret_reason

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"

# Собирается конкатенацией, чтобы сам исходник теста не срабатывал.
FAKE_TOKEN = "1234567890:" + "A" * 35
FAKE_KEY = "-----BEGIN " + "PRIVATE KEY-----"


def make_repo(tmp_path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, capture_output=True, check=True)
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, capture_output=True, check=True)
    return repo


def test_workflow_exists_and_runs_four_pytest_passes():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "python-version" in text and "3.11" in text
    assert text.count("python -m pytest -q -p no:cacheprovider") == 4
    for tz in ("UTC", "Asia/Tokyo", "America/New_York"):
        assert f"TZ: {tz}" in text
    assert "PYTHONDONTWRITEBYTECODE" in text
    assert "check_hygiene.py" in text
    assert "push:" in text and "pull_request:" in text


def test_workflow_has_no_secrets():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "BOT_TOKEN" not in text
    assert "secrets." not in text


@pytest.mark.parametrize(
    "path,reason",
    [
        (".env", "env-файл с возможными секретами"),
        ("deploy/prod.env", "env-файл с возможными секретами"),
        ("salon.db", "база/кэш/архив не хранится в репозитории"),
        ("data/backups/salon-x.db", "база/кэш/архив не хранится в репозитории"),
        ("x.db-wal", "база/кэш/архив не хранится в репозитории"),
        ("x.sqlite3", "база/кэш/архив не хранится в репозитории"),
        ("mod.pyc", "база/кэш/архив не хранится в репозитории"),
        ("run.log", "база/кэш/архив не хранится в репозитории"),
        ("stage.zip", "база/кэш/архив не хранится в репозитории"),
        ("local_demo/cloudflared.exe", "локальный артефакт демо-запуска"),
        ("local_demo/urls.txt", "локальный артефакт демо-запуска"),
        ("src/__pycache__/a.py", "запрещённый каталог __pycache__"),
        ("data/backups/note.txt", "запрещённый каталог backups"),
        (".venv/pyvenv.cfg", "запрещённый каталог .venv"),
    ],
)
def test_classify_forbidden(path, reason):
    assert classify_path(path) == reason


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "backup.py",
        "tests/test_backup.py",
        "docs/BACKUP_RESTORE.md",
        "local_demo/preview/06_week.png",
    ],
)
def test_classify_allowed(path):
    assert classify_path(path) is None


def test_secret_detection_without_value_leak(tmp_path):
    secret = tmp_path / "config.txt"
    secret.write_text(f"token = {FAKE_TOKEN}", encoding="utf-8")
    assert find_secret_reason(secret) == "похоже на токен Telegram-бота"
    key = tmp_path / "key.pem"
    key.write_text(f"{FAKE_KEY}\nfake\n-----END PRIVATE KEY-----", encoding="utf-8")
    assert find_secret_reason(key) == "похоже на приватный ключ"
    fake = tmp_path / "test_config.py"
    fake.write_text('BOT = "1:TEST"', encoding="utf-8")
    assert find_secret_reason(fake) is None, "тестовое значение не срабатывает"


@pytest.mark.parametrize(
    "name",
    [
        "docs/leak.md",
        "tests/test_leak.py",
        "local_demo/notes.txt",
        ".env.example",
    ],
)
def test_token_detected_in_every_area(tmp_path, name):
    """Широких исключений нет: секрет находится в любой tracked-директории."""
    repo = make_repo(tmp_path, {name: f"пример: {FAKE_TOKEN}", "main.py": "ok = True"})
    problems = dict(collect_problems(repo))
    assert problems == {name: "похоже на токен Telegram-бота"}


def test_hygiene_output_does_not_leak_value(tmp_path, capsys):
    repo = make_repo(tmp_path, {"docs/leak.md": f"токен: {FAKE_TOKEN}"})
    assert hygiene.main(repo) == 1
    captured = capsys.readouterr()
    assert "docs/leak.md" in captured.out
    assert "похоже на токен Telegram-бота" in captured.out
    assert FAKE_TOKEN not in captured.out + captured.err, "значение секрета не выводится"


def test_current_repo_is_clean():
    assert collect_problems() == []
