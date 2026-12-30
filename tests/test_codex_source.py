"""Regression coverage for the shared reset and launch announcement pin queue."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import bot
import si_feeds as si


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "MEMORY_DB_PATH", str(tmp_path / "memory.db"))
    monkeypatch.setattr(bot, "PIN_TARGET_CHAT_ID", -100123)
    monkeypatch.setattr(bot, "PIN_TARGET_TOPIC_ID", "10")
    monkeypatch.setattr(bot, "SI_PIN_SECONDS", 60)
    async def prepare(alert):
        return alert["body"], None
    monkeypatch.setattr(bot, "_prepare_si_reset_messages", prepare)
    bot._init_memory_db()
    now = [1000]
    monkeypatch.setattr(si.time, "time", lambda: now[0])
    return bot._si_store(), now


def baseline(store):
    store.stage("reset", [si.Event("codex:baseline", 900, "old reset")])
    store.stage("launch", [si.Event("vendor/baseline", 910, "old launch")])


def test_first_polls_and_historical_backfills_do_not_alert(queue):
    store, now = queue
    baseline(store)
    assert store.pending() is None
    now[0] = 1050
    store.stage("launch", [si.Event("vendor/archived", 995, "historical launch")])
    store.stage("reset", [si.Event("old-reset", 999, "historical reset")])
    assert store.pending() is None


def test_new_announcements_survive_restart_and_corrections_do_not_duplicate(queue):
    store, now = queue
    baseline(store)
    now[0] = 1100
    reset = si.Event("grok:same", 1001, "reset")
    launch = si.Event("vendor/joint", 1002, "both models")
    store.stage("reset", [reset])
    store.stage("launch", [launch])
    persisted = bot._si_store()
    first = persisted.pending()
    assert first["event_id"] == reset.id
    persisted.expired(first)
    persisted.stage("reset", [si.Event(reset.id, 1003, "corrected")])
    assert persisted.pending()["event_id"] == launch.id
    assert persisted.pending(("reset",)) is None
    persisted.stage("launch", [])
    assert persisted.pending() is None


@pytest.mark.asyncio
async def test_reset_and_launch_share_one_pin_and_restore_managed_message(queue):
    store, now = queue
    baseline(store)
    bot._save_managed_pin(bot.PIN_TARGET_CHAT_ID, bot.PIN_TARGET_TOPIC_ID, "managed", 40)
    now[0] = 1100
    store.stage("reset", [si.Event("glm:one", 1005, "reset")])
    store.stage("launch", [si.Event("vendor/joint", 1006, "launch")])
    tg = SimpleNamespace(send_message=AsyncMock(side_effect=[SimpleNamespace(message_id=50),
                                                             SimpleNamespace(message_id=60)]),
                         pin_chat_message=AsyncMock(), unpin_chat_message=AsyncMock())
    await bot._advance_si_alert(tg, store)
    assert store.active()["event_id"] == "glm:one"
    assert tg.send_message.await_args.kwargs["message_thread_id"] == 10
    await bot._advance_si_alert(tg, store)
    assert tg.send_message.await_count == 1
    now[0] = 1161
    await bot._advance_si_alert(tg, bot._si_store())
    assert store.active()["event_id"] == "vendor/joint"
    assert [call.kwargs["message_id"] for call in tg.pin_chat_message.await_args_list] == [50, 40, 60]
    assert [call.kwargs["message_id"] for call in tg.unpin_chat_message.await_args_list] == [40, 50, 40]
    now[0] = 1222
    await bot._advance_si_alert(tg, store)
    assert store.active() is None and store.pending() is None
    assert tg.pin_chat_message.await_args.kwargs["message_id"] == 40
    assert tg.unpin_chat_message.await_args.kwargs["message_id"] == 60


@pytest.mark.asyncio
async def test_retry_pin_reuses_message_after_bot_restart(queue):
    store, now = queue
    baseline(store)
    now[0] = 1100
    store.stage("reset", [si.Event("kimi:one", 1090, "reset")])
    tg = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=50)),
                         pin_chat_message=AsyncMock(side_effect=[bot.TimedOut(), None]))
    with pytest.raises(bot.TimedOut):
        await bot._advance_si_alert(tg, store)
    assert store.pending()["message_id"] == 50
    await bot._advance_si_alert(tg, bot._si_store())
    assert store.active()["message_id"] == 50
    tg.send_message.assert_awaited_once()
    assert tg.pin_chat_message.await_count == 2


@pytest.mark.asyncio
async def test_expiry_does_not_restore_a_manually_replaced_pin(queue):
    store, now = queue
    baseline(store)
    bot._save_managed_pin(bot.PIN_TARGET_CHAT_ID, bot.PIN_TARGET_TOPIC_ID, "old", 40)
    now[0] = 1100
    store.stage("reset", [si.Event("grok:one", 1090, "reset")])
    tg = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=50)),
                         pin_chat_message=AsyncMock(), unpin_chat_message=AsyncMock())
    await bot._advance_si_alert(tg, store)
    bot._save_managed_pin(bot.PIN_TARGET_CHAT_ID, bot.PIN_TARGET_TOPIC_ID, "replacement", 70)
    now[0] = 1161
    await bot._advance_si_alert(tg, store)
    tg.pin_chat_message.assert_awaited_once()
    assert tg.unpin_chat_message.await_args.kwargs["message_id"] == 50


@pytest.mark.asyncio
async def test_split_announcement_resumes_reply_without_resending_main(queue, monkeypatch):
    store, now = queue
    baseline(store)
    now[0] = 1100
    store.stage("reset", [si.Event("codex:one", 1090, "reset")])
    prepare = AsyncMock(return_value=("译文", "Original"))
    monkeypatch.setattr(bot, "_prepare_si_reset_messages", prepare)
    tg = SimpleNamespace(send_message=AsyncMock(side_effect=[SimpleNamespace(message_id=50), bot.TimedOut(),
                                                             SimpleNamespace(message_id=51)]),
                         pin_chat_message=AsyncMock(), unpin_chat_message=AsyncMock())
    with pytest.raises(bot.TimedOut):
        await bot._advance_si_alert(tg, store)
    assert store.pending()["reply_body"] == "Original"
    await bot._advance_si_alert(tg, bot._si_store())
    assert [call.kwargs["text"] for call in tg.send_message.await_args_list] == ["译文", "Original", "Original"]
    assert tg.send_message.await_args.kwargs["reply_parameters"].message_id == 50
    assert tg.pin_chat_message.await_args.kwargs["message_id"] == 50
    assert store.active()["reply_body"] is None
    prepare.assert_awaited_once()
