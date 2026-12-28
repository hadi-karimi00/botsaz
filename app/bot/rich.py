"""Structured, RTL Telegram messages with a plain-text fallback."""

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNotFound
from aiogram.types import InputRichMessage

# Telegram returns the custom IDs available for its topic icons. No third-party pack.
_icons: dict[str, str] = {}


async def load_icons(bot: Bot):
    try:
        async with asyncio.timeout(3):
            stickers = await bot.get_forum_topic_icon_stickers()
    except (TimeoutError, TelegramAPIError):
        logging.getLogger(__name__).info("Telegram icons unavailable, using Unicode")
        return
    _icons.update(
        {
            s.emoji.rstrip("️"): s.custom_emoji_id
            for s in stickers
            if s.emoji and s.custom_emoji_id
        }
    )


_related = {
    "🎁": ("🏆", "🎉", "⭐", "💎"),
    "🤖": ("🚀", "⚡", "💻"),
    "👋": ("😊", "😎", "⭐"),
    "🛠": ("⚙", "🔧", "💻"),
    "📊": ("📈", "📋", "📌"),
    "💰": ("💵", "💎", "🏆"),
}


def heading(title):
    symbol, _, rest = title.partition(" ")
    icon = symbol.rstrip("️")
    if icon not in _icons:
        icon = next((item for item in _related.get(icon, ()) if item in _icons), None)
    if icon:
        return [
            {
                "type": "custom_emoji",
                "custom_emoji_id": _icons[icon],
                "alternative_text": icon,
            },
            " " + rest,
        ]
    return title


def card(text: str, markup=None, media=None, *, premium=False) -> InputRichMessage:
    title, _, body = text.strip().partition("\n")
    blocks = [
        {"type": "heading", "size": 2, "text": heading(title) if premium else title}
    ]
    rows = []

    def flush():
        if rows:
            blocks.append(
                {
                    "type": "table",
                    "is_compact": True,
                    "is_striped": True,
                    "cells": rows.copy(),
                }
            )
            rows.clear()

    for line in body.splitlines():
        line = line.strip()
        key, sep, value = line.partition(": ")
        if (
            sep
            and key
            and len(key) <= 23
            and value
            and not line.startswith(("•", "https:", "⚠"))
        ):
            rows.append(
                [
                    {"text": cell, "align": "right", "valign": "middle"}
                    for cell in (key, value)
                ]
            )
            continue
        flush()
        if line.startswith("https://"):
            blocks.append({"type": "paragraph", "text": {"type": "code", "text": line}})
        elif line.startswith("راهنمای BotFather"):
            blocks.append(
                {
                    "type": "details",
                    "summary": line,
                    "blocks": [
                        {"type": "paragraph", "text": step}
                        for step in body.partition(line)[2].strip().splitlines()
                        if step
                    ],
                }
            )
            break
        elif line:
            blocks.append({"type": "paragraph", "text": line})
    flush()
    if media:
        kind, file_id = media
        blocks.append({"type": kind, kind: {"type": kind, "media": file_id}})
    if markup:
        for row in markup.inline_keyboard:
            buttons = [button.model_dump(exclude_none=True) for button in row]
            blocks.append({"type": "buttons", "buttons": buttons})
    return InputRichMessage(blocks=blocks, is_rtl=True)


async def deliver(
    bot: Bot, chat_id: int, text: str, markup=None, message_id=None, *, media=None
):
    options = {"chat_id": chat_id}
    if message_id is not None:
        options["message_id"] = message_id
    send = bot.send_rich_message if message_id is None else bot.edit_message_text
    premium = bool(_icons) and isinstance(
        heading(text.strip().partition("\n")[0]), list
    )
    for use_icons in [True, False] if premium else [False]:
        try:
            return await send(
                rich_message=card(text, markup, media, premium=use_icons), **options
            )
        except (TelegramBadRequest, TelegramNotFound) as exc:
            if "message is not modified" in exc.message.lower():
                return
            if use_icons and isinstance(exc, TelegramBadRequest):
                if "emoji" in exc.message.lower():
                    _icons.clear()
                continue
            break
    options["reply_markup"] = markup
    if media:
        kind, file_id = media
        send = bot.send_photo if kind == "photo" else bot.send_document
        return await send(caption=text, **{kind: file_id}, **options)
    if message_id is None:
        return await bot.send_message(text=text, **options)
    return await bot.edit_message_text(text=text, **options)
