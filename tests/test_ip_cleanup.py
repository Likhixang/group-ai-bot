import asyncio
import importlib
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("AI_API_KEY", "test-key")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
bot = importlib.import_module("bot")


def _private_update():
    msg = SimpleNamespace(message_id=100, chat_id=200, from_user=SimpleNamespace(id=bot.SUPER_ADMIN_ID))
    chat = SimpleNamespace(type=bot.ChatType.PRIVATE, id=200)
    return SimpleNamespace(effective_message=msg, effective_chat=chat)


@pytest.mark.parametrize("args,expected", [
    ([], "/ip 8.8.8.8"),
    (["invalid"], "请输入一个有效的 IPv4 或 IPv6 地址"),
    (["8.8.8.8", "1.1.1.1"], "请输入一个有效的 IPv4 或 IPv6 地址"),
])
def test_ip_usage_errors_are_cleaned_up_without_request(monkeypatch, args, expected):
    reply = AsyncMock()
    lookup = AsyncMock()
    monkeypatch.setattr(bot, "_reply_and_cleanup", reply)
    monkeypatch.setattr(bot, "lookup_ip", lookup)
    asyncio.run(bot.ip_cmd(_private_update(), SimpleNamespace(args=args)))
    lookup.assert_not_awaited()
    reply.assert_awaited_once()
    assert reply.await_args is not None
    assert expected in reply.await_args.args[2]
    assert reply.await_args.args[3] == 30


@pytest.mark.parametrize("allow_chat,allow_topic", [(False, True), (True, False)])
def test_ip_cmd_authorization_rejects_before_query(monkeypatch, allow_chat, allow_topic):
    reject = AsyncMock()
    lookup = AsyncMock()
    monkeypatch.setattr(bot, "_is_private_super_admin", lambda chat, uid: False)
    monkeypatch.setattr(bot, "_is_allowed_chat", lambda chat: allow_chat)
    monkeypatch.setattr(bot, "_is_allowed_topic", lambda msg: allow_topic)
    monkeypatch.setattr(bot, "_reply_not_allowed_and_cleanup", reject)
    monkeypatch.setattr(bot, "lookup_ip", lookup)
    update = _private_update()
    context = SimpleNamespace(args=["8.8.8.8"])
    asyncio.run(bot.ip_cmd(update, context))
    reject.assert_awaited_once_with(update.effective_message, context)
    lookup.assert_not_awaited()


@pytest.mark.parametrize("response,expected", [
    (({"country": "加拿大"}, {"asn": "AS13335"}, (63, "C")), "纯净度：<b>63/100</b> · C 级"),
    (({}, {}, None), "ipqry.com 暂时无法查询"),
])
def test_ip_cmd_replies_with_report_or_unavailable_and_cleans_up(monkeypatch, response, expected):
    lookup = AsyncMock(return_value=response)
    reply = AsyncMock()
    monkeypatch.setattr(bot, "lookup_ip", lookup)
    monkeypatch.setattr(bot, "_reply_and_cleanup", reply)
    asyncio.run(bot.ip_cmd(_private_update(), SimpleNamespace(args=["[2606:4700:4700:0:0:0:0:1111]"])))
    lookup.assert_awaited_once_with("2606:4700:4700::1111")
    reply.assert_awaited_once()
    assert reply.await_args is not None
    _, _, text, ttl = reply.await_args.args
    assert expected in text and ttl == 30
    if any(response):
        assert 'ipqry.com</a>' in text
        assert reply.await_args.kwargs["parse_mode"] == bot.ParseMode.HTML
