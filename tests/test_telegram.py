"""Offline Bot API contracts. No real Telegram credentials or network calls."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendRichMessage
from aiogram.types import Update

from app.bot import keyboards, main, rich
from app.services import provisioning, readiness


@pytest.mark.asyncio
async def test_rich_fallback_keeps_actions():
    bot = AsyncMock()
    markup = keyboards.render_terms(main.TEXTS)
    text = "قوانین\nمتن <آزمایشی> & توضیح"
    bot.send_rich_message.side_effect = TelegramBadRequest(
        method=SendRichMessage(chat_id=1, rich_message=rich.card(text)), message="Rich messages not supported"
    )
    await rich.deliver(bot, 1, text, markup)
    bot.send_message.assert_awaited_once_with(chat_id=1, text=text, reply_markup=markup)


@pytest.mark.asyncio
async def test_start_and_admin_callback(monkeypatch):
    outbound = []

    async def record(self, method, **kwargs):
        outbound.append(method)
        return True

    monkeypatch.setattr(Bot, "__call__", record)
    monkeypatch.setattr(main.S, "telegram_owner_ids", "8")
    monkeypatch.setattr(main, "BOT_USERNAME", "seller_bot")
    monkeypatch.setattr(main, "MINIAPP_URL", "https://shop.example.org")
    monkeypatch.setattr(main, "clear_state", AsyncMock())
    monkeypatch.setattr(main, "setup_hidden", AsyncMock(return_value=False))
    monkeypatch.setattr(
        main, "ensure_user", AsyncMock(return_value=SimpleNamespace(is_banned=False, terms_accepted_at=True))
    )
    monkeypatch.setattr(readiness, "inspect", AsyncMock(return_value=[]))
    owner = {"id": 8, "is_bot": False, "first_name": "Test"}
    msg = {
        "date": 1700000000,
        "message_id": 41,
        "from": owner,
        "text": "/start",
        "chat": {"id": 8, "type": "private"},
    }
    async with Bot("111111:test") as bot:
        await main.app.feed_update(bot, Update.model_validate({"update_id": 1, "message": msg}))
        assert [m.__api_method__ for m in outbound] == ["sendRichMessage", "sendRichMessage"]
        assert outbound[0].rich_message.is_rtl
        assert outbound[0].reply_markup is None
        rows = [b.buttons for b in outbound[0].rich_message.blocks if b.type == "buttons"]
        assert rows[-1][0].callback_data == "admin:stats"
        assert rows[-1][0].style == "danger"
        assert any(b.web_app and b.web_app.url == "https://shop.example.org" for row in rows for b in row)
        assert "https://shop.example.org" in outbound[1].rich_message.model_dump_json()
        callback = {
            "id": "test",
            "from": owner,
            "chat_instance": "chat",
            "data": "admin:webapp",
            "message": {**msg, "from": {"id": 111111, "first_name": "Seller", "is_bot": True}},
        }
        await main.app.feed_update(bot, Update.model_validate({"update_id": 2, "callback_query": callback}))
        assert outbound[-1].__api_method__ == "editMessageText"
        assert outbound[-1].message_id == 41
        blocks = outbound[-1].rich_message.model_dump(mode="json")["blocks"]
        assert blocks[-1]["type"] == "buttons"
        blocks = [b for b in blocks if b["type"] != "buttons"]
        assert blocks[-1]["type"] == "details"
        assert "BotFather" in blocks[-1]["summary"]
        assert blocks[-2]["text"]["type"] == "code"


@pytest.mark.asyncio
async def test_preflight_hides_secrets(monkeypatch):
    monkeypatch.setattr(readiness, "database", AsyncMock(side_effect=RuntimeError("postgres-secret")))
    monkeypatch.setattr(readiness, "redis", AsyncMock())
    monkeypatch.setattr(readiness, "public", AsyncMock(side_effect=ValueError("private-url")))
    monkeypatch.setattr(readiness.ProvisionerClient, "readiness", AsyncMock(return_value={"errors": ["image"]}))
    errors = await readiness.inspect()
    assert {"postgres", "image", "https"} <= set(errors)
    report = readiness.report(errors)
    assert "private-url" not in report and "postgres-secret" not in report
    assert "فاکسیما" in report


@pytest.mark.asyncio
async def test_failed_install_alert(monkeypatch):
    alert = AsyncMock()
    monkeypatch.setattr(readiness, "notify", alert)
    inst = SimpleNamespace(status="failed", id=45, user_id=7, bot_username="shop_bot", domain="u-1234")
    await provisioning.report_result(inst, {"failed_stage": "checking_webapp", "error": "secret"})
    text = alert.await_args.args[0]
    assert "#45" in text and "HTTPS" in text and "secret" not in text


@pytest.mark.asyncio
async def test_no_debit_when_install_unavailable(monkeypatch):
    monkeypatch.setattr(readiness, "can_sell", AsyncMock(return_value=False))
    purchase = AsyncMock()
    monkeypatch.setattr(main.inst_svc, "create_purchase", purchase)
    message = SimpleNamespace(chat=SimpleNamespace(id=1), message_id=2)
    client = AsyncMock()
    await main._confirm_and_provision(client, message, 1, {"mode": "buy"})
    purchase.assert_not_awaited()
    assert "کسر نشد" in client.edit_message_text.await_args.kwargs["rich_message"].model_dump_json()


def test_seller_and_product_urls_are_distinct():
    inst = SimpleNamespace(meta={"miniapp_url": "https://shop.example.org/u-1234/app/"}, bot_username="shop_bot")
    assert "/u-1234/app/" in readiness.instance_guide(inst)
    assert "@shop_bot" in readiness.instance_guide(inst)
    inst.meta = {"job_id": "job", "delivery_mode": "polling"}
    assert readiness.instance_guide(inst) == ""
    assert "BotFather" not in readiness.owner_report("seller_bot", "https://shop.example.org", ["https"])
    assert "https://shop.example.org" in readiness.owner_report("seller_bot", "https://shop.example.org", [])


def test_rich_table_keeps_price_and_farsi():
    data = rich.card("سفارش\nپلن: ساعتی\nمبلغ: ۳۰۰ تومان").model_dump(mode="json")
    assert data["is_rtl"] is True
    assert data["blocks"][1]["type"] == "table"
    assert data["blocks"][1]["cells"][1][1]["text"] == "۳۰۰ تومان"


@pytest.mark.parametrize("kind", ["photo", "document"])
def test_rich_receipt_contains_media_and_actions(kind):
    markup = keyboards.render_payment_admin(main.TEXTS, 25)
    card = rich.card("رسید", markup, media=(kind, "file-id"))
    assert getattr(card.blocks[1], kind).media == "file-id"
    assert [b.callback_data for b in card.blocks[2].buttons] == ["payment:approve:25", "payment:reject:25"]


@pytest.mark.asyncio
async def test_rich_receipt_fallback():
    bot = AsyncMock()
    markup = keyboards.render_payment_admin(main.TEXTS, 27)
    bot.send_rich_message.side_effect = TelegramBadRequest(
        method=SendRichMessage(chat_id=1, rich_message=rich.card("رسید")), message="unsupported"
    )
    await rich.deliver(bot, 1, "رسید", markup, media=("document", "id"))
    bot.send_document.assert_awaited_once_with(chat_id=1, document="id", caption="رسید", reply_markup=markup)


@pytest.mark.asyncio
async def test_optional_menu_warning(monkeypatch):
    alert = AsyncMock()
    monkeypatch.setattr(readiness, "notify", alert)
    inst = SimpleNamespace(status="running", id=3, user_id=42, bot_username="shop_bot",
                           meta={"miniapp_url": "https://shop.example.org/u-1234/app/"})
    await provisioning.report_result(inst, {"menu_warning": "Telegram setChatMenuButton http_400"}, chat=True)
    owner, buyer = alert.await_args_list
    assert "setChatMenuButton" in owner.args[0]
    assert buyer.kwargs["recipient"] == 42
    assert "/setmenubutton" in buyer.args[0] and inst.meta["miniapp_url"] in buyer.args[0]


def test_telegram_tips_hide_credentials():
    assert "DNS" not in provisioning.telegram_tip("Telegram setWebhook http_401")
    assert "AAAA" in provisioning.telegram_tip("Telegram setWebhook dns")
    assert "private-token" not in provisioning.telegram_tip("Telegram setWebhook private-token")


@pytest.mark.asyncio
async def test_premium_emoji_rejection_preserves_rich_buttons(monkeypatch):
    monkeypatch.setattr(rich, "_icons", {})
    bot = AsyncMock()
    bot.get_forum_topic_icon_stickers.return_value = [SimpleNamespace(emoji="🎁", custom_emoji_id="123")]
    await rich.load_icons(bot)
    text = "🎁 دعوت"
    bot.send_rich_message.side_effect = [
        TelegramBadRequest(method=SendRichMessage(chat_id=1, rich_message=rich.card(text)),
                           message="CUSTOM_EMOJI_INVALID"), True]
    await rich.deliver(bot, 1, text, keyboards.render_back_only(main.TEXTS))
    premium, plain = [c.kwargs["rich_message"].blocks for c in bot.send_rich_message.await_args_list]
    assert premium[0].text[0].custom_emoji_id == "123"
    assert plain[0].text == text and plain[1:] == premium[1:]
    bot.send_message.assert_not_called()
