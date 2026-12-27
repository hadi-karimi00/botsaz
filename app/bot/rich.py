"""Structured, RTL Telegram messages with a plain-text fallback."""

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramNotFound
from aiogram.types import InputRichMessage


def card(text: str, markup=None, media=None) -> InputRichMessage:
    title, _, body = text.strip().partition("\n")
    blocks = [{"type": "heading", "size": 2, "text": title}]
    rows = []

    def flush():
        if rows:
            blocks.append({"type": "table", "is_compact": True, "is_striped": True, "cells": rows.copy()})
            rows.clear()

    for line in body.splitlines():
        line = line.strip()
        key, sep, value = line.partition(": ")
        if sep and key and len(key) <= 23 and value and not line.startswith(("•", "https:", "⚠")):
            rows.append([{"text": cell, "align": "right", "valign": "middle"} for cell in (key, value)])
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


async def deliver(bot: Bot, chat_id: int, text: str, markup=None, message_id=None, *, media=None):
    options = {"chat_id": chat_id}
    if message_id is not None:
        options["message_id"] = message_id
    try:
        if message_id is None:
            return await bot.send_rich_message(rich_message=card(text, markup, media), **options)
        return await bot.edit_message_text(rich_message=card(text, markup, media), **options)
    except (TelegramBadRequest, TelegramNotFound) as exc:
        if "message is not modified" in exc.message.lower():
            return
        options["reply_markup"] = markup
        if media:
            kind, file_id = media
            send = bot.send_photo if kind == "photo" else bot.send_document
            return await send(caption=text, **{kind: file_id}, **options)
        if message_id is None:
            return await bot.send_message(text=text, **options)
        return await bot.edit_message_text(text=text, **options)
