"""Локальный запуск бота с тестовым токеном.

- Провайдер блокирует TCP до части подсетей Telegram (149.154.166.0/24),
  поэтому api.telegram.org резолвим в рабочий IP 149.154.167.220
  (аналог curl --resolve; SNI и сертификат остаются настоящими).
- База: local_demo/bot_local.db (боевой salon.db не трогаем).
- Mini App: WEBAPP_PUBLIC_URL = адрес cloudflare-туннеля, WEBAPP_PORT=8081.

Запуск:  python local_demo/run_bot.py   (env: BOT_TOKEN, MASTER_ID, WEBAPP_PUBLIC_URL)
Стоп:    Ctrl+C
"""

import asyncio
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

TELEGRAM_IP = "149.154.167.220"  # рабочая подсеть, см. curl --resolve

_real_getaddrinfo = socket.getaddrinfo


def _patched_getaddrinfo(host, *args, **kwargs):
    if host == "api.telegram.org":
        host = TELEGRAM_IP
    return _real_getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _patched_getaddrinfo

import bot  # noqa: E402

if __name__ == "__main__":
    try:
        asyncio.run(bot.main())
    except KeyboardInterrupt:
        pass
