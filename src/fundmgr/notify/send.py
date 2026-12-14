"""Minimal fire-and-forget Telegram sender, reusable outside the bot process."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

# Telegram refuses a message over 4096 characters.
MAX_MESSAGE_CHARS = 4000


def split_message(text: str, max_len: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Split a long message into parts Telegram will accept.

    Breaks between paragraphs where it can and between lines otherwise, so a
    part never ends inside an HTML tag pair that sits on one line. A single line
    longer than the limit is cut hard — nothing is ever dropped. A 9-holding
    monitoring plan was once cut off mid-sentence at the fifth holding because
    the sender truncated instead.
    """
    if len(text) <= max_len:
        return [text]
    parts: list[str] = []
    current = ""
    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= max_len:
            current = candidate
            continue
        if current:
            parts.append(current)
            current = ""
        for line in para.split("\n"):
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) <= max_len:
                current = candidate
                continue
            if current:
                parts.append(current)
            while len(line) > max_len:
                parts.append(line[:max_len])
                line = line[max_len:]
            current = line
    if current:
        parts.append(current)
    return parts


def send_telegram(text: str, parse_mode: str = "HTML",
                  buttons: list[list[tuple[str, str]]] | None = None) -> bool:
    """Send a Telegram message to TELEGRAM_CHAT_ID. Returns True on success.

    No-ops (returns False) if the token/chat env vars are unset, and never
    raises — notification failures must not break the run pipeline.
    """
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    if not token or not chat_id:
        return False
    parts = split_message(text)
    ok = True
    for i, part in enumerate(parts):
        # Buttons belong under the end of the message, so only the last part
        # carries them.
        last = i == len(parts) - 1
        ok = _send_part(token, chat_id, part, parse_mode, buttons if last else None) and ok
    return ok


def _send_part(token: str, chat_id: str, text: str, parse_mode: str,
               buttons: list[list[tuple[str, str]]] | None) -> bool:
    # Try with the requested parse_mode; if it's rejected (e.g. HTTP 400 from an
    # unescaped character), retry once as plain text so the message still lands.
    for mode in (parse_mode, None):
        payload = {"chat_id": chat_id, "text": text}
        if buttons:
            # Rows of (label, data): an https data opens that page (a Montrose
            # ticket); anything else is callback_data for the bot's handlers.
            payload["reply_markup"] = json.dumps({"inline_keyboard": [
                [{"text": label, ("url" if data.startswith("https://") else "callback_data"): data}
                 for label, data in row] for row in buttons]})
        if mode:
            payload["parse_mode"] = mode
        try:
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage",
                urllib.parse.urlencode(payload).encode(), timeout=10,
            )
            return True
        except Exception:
            continue
    return False
