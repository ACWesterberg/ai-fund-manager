"""A long Telegram message arrives whole, in parts, instead of being cut off."""
from __future__ import annotations

import urllib.parse

import fundmgr.notify.send as send_mod
from fundmgr.notify.send import split_message


def test_short_message_is_one_part():
    assert split_message("hello") == ["hello"]


def test_long_message_breaks_between_paragraphs_and_loses_nothing():
    paras = [f"<b>T{i}</b>\n  " + "x" * 700 for i in range(12)]
    text = "\n\n".join(paras)
    parts = split_message(text)
    assert len(parts) > 1
    assert all(len(p) <= send_mod.MAX_MESSAGE_CHARS for p in parts)
    assert "\n\n".join(parts) == text
    assert all(p.startswith("<b>T") for p in parts)


def test_oversized_paragraph_breaks_between_lines_then_hard():
    text = "\n".join(["y" * 1500] * 4) + "\n" + "z" * 9000
    parts = split_message(text)
    assert all(len(p) <= send_mod.MAX_MESSAGE_CHARS for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_send_posts_every_part_and_buttons_only_on_the_last(monkeypatch):
    posted: list[dict] = []

    def fake_urlopen(url, data, timeout):
        posted.append(dict(urllib.parse.parse_qsl(data.decode())))

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(send_mod.urllib.request, "urlopen", fake_urlopen)
    text = "\n\n".join("p" * 1000 for _ in range(9))
    assert send_mod.send_telegram(text, buttons=[[("Open", "https://example.com")]])
    assert len(posted) == 3
    assert "\n\n".join(p["text"] for p in posted) == text
    assert ["reply_markup" in p for p in posted] == [False, False, True]
