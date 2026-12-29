import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
MASTER_ID = int(os.getenv("MASTER_ID", "0"))
TZ = ZoneInfo(os.getenv("TZ", "Europe/Moscow"))
DB_PATH = Path(os.getenv("DB_PATH", "salon.db"))
WIDGETS_ENABLED = os.getenv("WIDGETS_ENABLED", "false").lower() == "true"
WEBAPP_PUBLIC_URL = os.getenv("WEBAPP_PUBLIC_URL", "").rstrip("/")
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "80"))
# Необязательное оформление шапки Mini App. Без них — нейтральный fallback.
MASTER_DISPLAY_NAME = os.getenv("MASTER_DISPLAY_NAME", "").strip()
MASTER_TAGLINE = os.getenv("MASTER_TAGLINE", "").strip()
MASTER_PHOTO_URL = os.getenv("MASTER_PHOTO_URL", "").strip()
if MASTER_PHOTO_URL and not MASTER_PHOTO_URL.startswith(("https://", "http://")):
    MASTER_PHOTO_URL = ""
# Необязательные контакты мастера: показываются клиенту на экране успеха,
# в подтверждении/напоминаниях и в политике конфиденциальности.
MASTER_ADDRESS = os.getenv("MASTER_ADDRESS", "").strip()
MASTER_MAP_URL = os.getenv("MASTER_MAP_URL", "").strip()
if MASTER_MAP_URL and not MASTER_MAP_URL.startswith(("https://", "http://")):
    MASTER_MAP_URL = ""
MASTER_CONTACT = os.getenv("MASTER_CONTACT", "").strip()
# Как добраться: показывается только в Mini App (не в Telegram и не в .ics).
MASTER_DIRECTIONS = os.getenv("MASTER_DIRECTIONS", "").strip()

# Только для отдельного демо-бота с собственной пустой базой, НЕ для production.
DEMO_ENABLED = os.getenv("DEMO_ENABLED", "false").lower() == "true"
