"""Price lookup, command registration, and global command/reply cleanup."""
import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from telegram.ext import Application, CommandHandler

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "12345:TEST")
os.environ.setdefault("AI_API_KEY", "test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
bot = importlib.import_module("bot")


@pytest.fixture
def catalog():
    path = Path(__file__).parent / "fixtures/models_dev/prices.json"
    return json.loads(path.read_text())


@pytest.mark.parametrize("query,provider,model_id", [
    ("gpt-4.1", "openai", "gpt-4.1"),
    ("openai/gpt-4.1", "openai", "gpt-4.1"),
    ("openrouter/openai/gpt-4.1", "openrouter", "openai/gpt-4.1"),
])
def test_exact_lookup_prefers_native_or_explicit_provider(catalog, query, provider, model_id):
    matches = bot._find_model_prices(catalog, query)
    assert [(p, m) for p, m, _ in matches] == [(provider, model_id)]


def test_short_reseller_id_is_not_mistaken_for_native(catalog):
    matches = bot._find_model_prices(catalog, "claude-sonnet-4-5")
    assert {p for p, _, _ in matches} == {"openrouter", "azure"}


def test_unknown_and_partial_ids_do_not_acquire_unrelated_prices(catalog):
    assert bot._find_model_prices(catalog, "gpt-4") == []
    assert bot._find_model_prices(catalog, "unknown-model") == []


def test_format_real_prices_and_correct_context_threshold(catalog):
    model = catalog["openai"]["models"]["gpt-6.1-sol"]
    text = bot._format_model_price("openai", "gpt-6.1-sol", model)
    assert "USD / 百万 tokens" in text
    assert "输入：<code>$2</code>" in text
    assert "输出：<code>$10</code>" in text
    assert "缓存读取：<code>$0.1</code>" in text
    assert "缓存写入：<code>$2.5</code>" in text
    assert "上下文超过 272000 tokens" in text
    assert "上下文超过 200000 tokens" not in text
    assert "输入：<code>$4</code>" in text


def test_missing_cost_is_not_free_and_free_is_preserved(catalog):
    missing = bot._format_model_price("openai", "gpt-image-2", catalog["openai"]["models"]["gpt-image-2"])
    assert "暂未收录" in missing
    assert "$0" not in missing
    free = bot._format_model_price("openrouter", "openrouter/free", catalog["openrouter"]["models"]["openrouter/free"])
    assert "输入：<code>$0</code>" in free
    assert "输出：<code>$0</code>" in free


def test_html_identifiers_are_escaped():
    text = bot._format_model_price("<provider>", "model<&>", {})
    assert "&lt;provider&gt;" in text
    assert "model&lt;&amp;&gt;" in text


@pytest.mark.asyncio
async def test_fetch_caches_real_fixture_and_uses_price_endpoint(monkeypatch, catalog):
    requests = []

    def respond(request):
        requests.append(request)
        assert str(request.url) == bot.MODELS_DEV_PRICES_URL
        return httpx.Response(200, json=catalog)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(bot.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs))
    monkeypatch.setattr(bot, "_MODELS_DEV_PRICE_CACHE", None)
    monkeypatch.setattr(bot, "MODELS_DEV_CACHE_TTL", 3600)
    assert await bot._fetch_models_dev_prices() == catalog
    assert await bot._fetch_models_dev_prices() == catalog
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_fetch_rejects_bad_catalog_without_caching(monkeypatch):
    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"bad": {}}))
    monkeypatch.setattr(bot.httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport, **kwargs))
    monkeypatch.setattr(bot, "_MODELS_DEV_PRICE_CACHE", None)
    with pytest.raises(RuntimeError, match="invalid pricing catalog"):
        await bot._fetch_models_dev_prices()
    assert bot._MODELS_DEV_PRICE_CACHE is None


def private_update():
    msg = SimpleNamespace(message_id=100, chat_id=200, from_user=SimpleNamespace(id=bot.SUPER_ADMIN_ID))
    return SimpleNamespace(effective_message=msg, effective_chat=SimpleNamespace(id=200, type=bot.ChatType.PRIVATE))


@pytest.mark.asyncio
@pytest.mark.parametrize("args,failed,expected", [
    (["gpt-4.1"], False, "输入：<code>$2</code>"),
    ([], False, "用法：/price"),
    (["gpt-4.1", "extra"], False, "用法：/price"),
    (["unknown-model"], False, "没找到这个模型"),
    (["gpt-image-2"], False, "暂未收录"),
    (["claude-sonnet-4-5"], False, "匹配到 2 个渠道"),
    (["gpt-4.1"], True, "暂时不可用"),
])
async def test_every_reply_schedules_both_messages_with_global_ttl(monkeypatch, catalog, args, failed, expected):
    update = private_update()
    reply = AsyncMock(return_value=SimpleNamespace(message_id=101))
    cleanup = AsyncMock()
    tasks = []

    async def fetch():
        if failed:
            raise httpx.ConnectError("unavailable")
        return catalog

    monkeypatch.setattr(bot, "_fetch_models_dev_prices", fetch)
    monkeypatch.setattr(bot, "_reply_text_and_track", reply)
    monkeypatch.setattr(bot, "_delete_messages_later", cleanup)
    # Use a non-default TTL to prove the command follows the global value.
    monkeypatch.setattr(bot, "NOTICE_DELETE_TTL", 47)
    context = SimpleNamespace(args=args, application=SimpleNamespace(create_task=lambda coro: tasks.append(asyncio.create_task(coro))))
    await bot.price_cmd(update, context)
    await asyncio.gather(*tasks)
    assert expected in reply.await_args.args[1]
    cleanup.assert_awaited_once_with(context, 200, [100, 101], 47)


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed_chat,allowed_topic", [(False, True), (True, False)])
async def test_existing_chat_and_topic_permissions_apply(monkeypatch, allowed_chat, allowed_topic):
    update = private_update()
    update.effective_chat.type = bot.ChatType.SUPERGROUP
    fetch = AsyncMock()
    denied = AsyncMock()
    monkeypatch.setattr(bot, "_is_allowed_chat", lambda chat: allowed_chat)
    monkeypatch.setattr(bot, "_is_allowed_topic", lambda msg: allowed_topic)
    monkeypatch.setattr(bot, "_reply_not_allowed_and_cleanup", denied)
    monkeypatch.setattr(bot, "_fetch_models_dev_prices", fetch)
    context = SimpleNamespace(args=["gpt-4.1"])
    await bot.price_cmd(update, context)
    denied.assert_awaited_once_with(update.effective_message, context)
    fetch.assert_not_awaited()


def test_main_registers_supported_commands(monkeypatch):
    app = Application.builder().token("12345:TEST").build()
    builder = Application.builder()
    monkeypatch.setattr(type(builder), "build", lambda self: app)
    monkeypatch.setattr(Application, "run_polling", lambda self, **kwargs: None)
    monkeypatch.setattr(bot, "validate_env", lambda: None)
    monkeypatch.setattr(bot, "_init_memory_db", lambda: None)
    bot.main()
    commands = {command: handler.callback for handlers in app.handlers.values() for handler in handlers if isinstance(handler, CommandHandler) for command in handler.commands}
    assert commands["price"] is bot.price_cmd
    assert commands["img"] is commands["edit"] is bot.image_cmd
    assert "qimg" not in commands
    assert "status" not in commands
    assert not hasattr(bot, "status_cmd")
    assert not hasattr(bot, "STATUS_API_URL")


@pytest.mark.asyncio
async def test_all_menus_and_help_list_supported_commands(monkeypatch):
    menus = AsyncMock()
    tasks = []
    application = SimpleNamespace(
        bot=SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(username="Anyincubation_bot", id=999)), set_my_commands=menus),
        create_task=lambda coro: tasks.append(coro),
    )
    await bot.post_init(application)
    for coro in tasks:
        coro.close()
    assert menus.await_count == 3
    for call in menus.await_args_list:
        commands = {command.command: command.description for command in call.args[0]}
        assert {"price", "img", "edit"} <= commands.keys()
        assert {"status", "qimg"}.isdisjoint(commands)
        assert commands["ip"] == "查 IP 纯净度（ipqry.com）"
    reply = AsyncMock()
    cleanup = AsyncMock()
    monkeypatch.setattr(bot, "_reply_text_and_track", reply)
    monkeypatch.setattr(bot, "_auto_delete_after", cleanup)
    update = private_update()
    context = SimpleNamespace()
    await bot.help_cmd(update, context)
    await asyncio.sleep(0)
    assert reply.await_args is not None
    text = reply.await_args.args[1]
    assert "/price 模型ID" in text
    assert "/status" not in text
    assert "/img 提示词" in text and "/edit 修改要求" in text
    assert "qimg" not in text
    assert "/ip IP地址 — 查 IP 纯净度（ipqry.com）" in text
    cleanup.assert_awaited_once_with(
        update.effective_message, reply.return_value, context, delay=bot.NOTICE_DELETE_TTL,
    )


@pytest.mark.asyncio
async def test_start_points_to_supported_image_commands_and_help(monkeypatch):
    reply = AsyncMock()
    monkeypatch.setattr(bot, "_reply_text_and_track", reply)
    await bot.start(private_update(), SimpleNamespace())
    reply.assert_awaited_once()
    assert reply.await_args is not None
    text = reply.await_args.args[1]
    assert "/img 提示词" in text and "/edit 修改要求" in text
    assert "/help" in text and "qimg" not in text
