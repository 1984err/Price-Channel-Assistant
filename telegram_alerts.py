from __future__ import annotations

import os
from pathlib import Path
import time

from dotenv import dotenv_values, set_key
import requests


ENV_PATH = Path(__file__).resolve().parent / ".env"


def credentials() -> tuple[str, str]:
    values = {**dotenv_values(ENV_PATH), **os.environ}
    return str(values.get("TELEGRAM_BOT_TOKEN") or ""), str(values.get("TELEGRAM_CHAT_ID") or "")


def save_credentials(token: str, chat_id: str) -> None:
    ENV_PATH.touch(exist_ok=True)
    set_key(str(ENV_PATH), "TELEGRAM_BOT_TOKEN", token.strip(), quote_mode="always")
    set_key(str(ENV_PATH), "TELEGRAM_CHAT_ID", chat_id.strip(), quote_mode="always")
    os.environ["TELEGRAM_BOT_TOKEN"] = token.strip()
    os.environ["TELEGRAM_CHAT_ID"] = chat_id.strip()


def send_message(text: str, token: str | None = None, chat_id: str | None = None) -> None:
    stored_token, stored_chat = credentials()
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token or stored_token}/sendMessage",
                json={"chat_id": chat_id or stored_chat, "text": text}, timeout=15,
            )
            response.raise_for_status()
            return
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.5 * (2 ** attempt))
    raise RuntimeError(f"Telegram delivery failed after three attempts: {last_error}")


def discover_chat_id(token: str) -> str:
    """Verify a BotFather token and return the most recent chat that contacted it."""
    base = f"https://api.telegram.org/bot{token.strip()}"
    identity = requests.get(f"{base}/getMe", timeout=15)
    if identity.status_code == 404:
        raise ValueError("Telegram rejected this bot token. In BotFather, open the bot and generate a fresh token with /token.")
    identity.raise_for_status()
    updates = requests.get(f"{base}/getUpdates", timeout=15)
    updates.raise_for_status()
    payload = updates.json()
    for update in reversed(payload.get("result", [])):
        message = update.get("message") or update.get("channel_post") or update.get("my_chat_member")
        chat = message.get("chat") if isinstance(message, dict) else None
        if chat and chat.get("id") is not None:
            return str(chat["id"])
    raise ValueError("No chat was found. Open the bot in Telegram, press Start, send it a message, then try again.")
