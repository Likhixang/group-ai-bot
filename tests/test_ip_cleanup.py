import asyncio
import importlib
import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
os.environ.setdefault("AI_API_KEY", "test-key")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
bot = importlib.import_module("bot")


def _private_update(text=None):
    user = SimpleNamespace(id=bot.SUPER_ADMIN_ID)
    msg = SimpleNamespace(
        text=text,
        message_id=100,
        chat_id=200,
        from_user=user,
    )
    chat = SimpleNamespace(type=bot.ChatType.PRIVATE, id=200)
    return SimpleNamespace(effective_message=msg, effective_chat=chat)


def test_ip_cmd_schedules_command_and_reply_cleanup_for_all_outcomes(monkeypatch):
    calls = []

    async def fake_reply_and_cleanup(msg, context, text, delay_seconds, **kwargs):
        calls.append((text, delay_seconds, kwargs))

    monkeypatch.setattr(bot, "_reply_and_cleanup", fake_reply_and_cleanup)

    asyncio.run(bot.ip_cmd(_private_update("/ip"), SimpleNamespace(args=[])))
    asyncio.run(
        bot.ip_cmd(
            _private_update("/ip invalid"),
            SimpleNamespace(args=["invalid"]),
        )
    )

    monkeypatch.setattr(bot, "check_ips", lambda ip: {"ip": ip})
    monkeypatch.setattr(bot, "format_ip_report", lambda result: "report")
    asyncio.run(
        bot.ip_cmd(
            _private_update("/ip 8.8.8.8"),
            SimpleNamespace(args=["8.8.8.8"]),
        )
    )

    def raise_check_ip(ip):
        raise RuntimeError("test failure")

    monkeypatch.setattr(bot, "check_ips", raise_check_ip)
    asyncio.run(
        bot.ip_cmd(
            _private_update("/ip 1.1.1.1"),
            SimpleNamespace(args=["1.1.1.1"]),
        )
    )

    assert len(calls) == 4
    assert "双源查 IP 纯净度（ipbot.net + ipok.io）" in calls[0][0]
    assert all(delay_seconds == 30 for _, delay_seconds, _ in calls)
    assert calls[2][0] == "report"
    assert calls[2][2]["parse_mode"] == bot.ParseMode.HTML
    assert "检测异常" in calls[3][0]


@pytest.mark.parametrize("allow_chat,allow_topic", [(False, True), (True, False)])
def test_ip_cmd_authorization_rejects_before_query(monkeypatch, allow_chat, allow_topic):
    denied = []
    async def reject(msg, context):
        denied.append(msg.message_id)
    def unexpected_query(ip):
        pytest.fail("未授权请求不得查询任意数据源")
    monkeypatch.setattr(bot, "_is_private_super_admin", lambda chat, uid: False)
    monkeypatch.setattr(bot, "_is_allowed_chat", lambda chat: allow_chat)
    monkeypatch.setattr(bot, "_is_allowed_topic", lambda msg: allow_topic)
    monkeypatch.setattr(bot, "_reply_not_allowed_and_cleanup", reject)
    monkeypatch.setattr(bot, "check_ips", unexpected_query)
    asyncio.run(bot.ip_cmd(_private_update("/ip 8.8.8.8"), SimpleNamespace(args=["8.8.8.8"])))
    assert denied == [100]


def test_ip_cmd_calls_aggregate_and_delivers_html_with_cleanup(monkeypatch):
    calls = []
    targets = []
    def check(ip):
        targets.append(ip)
        return {"ip": ip, "overall": 78, "score_count": 2, "sources": [
            {"name": "ipbot.net", "ok": True, "score": 100, "rows": []},
            {"name": "ipok.io", "ok": True, "score": 55, "rows": []},
        ]}
    async def reply(msg, context, text, delay_seconds, **kwargs):
        calls.append((text, delay_seconds, kwargs))
    monkeypatch.setattr(bot, "check_ips", check)
    monkeypatch.setattr(bot, "_reply_and_cleanup", reply)
    asyncio.run(bot.ip_cmd(_private_update("/ip [2001:4860:4860::8888]"),
                           SimpleNamespace(args=["[2001:4860:4860::8888]"])))
    assert targets == ["2001:4860:4860::8888"]
    assert len(calls) == 1
    text, ttl, kwargs = calls[0]
    assert "参考均分: 78/100" in text
    assert "IP 纯净度检测（双源）" in text
    assert text.index("<b>ipbot.net</b>") < text.index('<b><a href="https://ipok.io">ipok.io</a></b>')
    assert ttl == 30 and kwargs["parse_mode"] == bot.ParseMode.HTML
