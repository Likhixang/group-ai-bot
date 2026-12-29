"""Tests for the Codex Reset API monitor and /reset formatting."""
import importlib.util
import os
import sys
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SPEC = importlib.util.spec_from_file_location(
    "bot_codex_reset_test",
    os.path.join(os.path.dirname(__file__), "..", "bot.py"),
)
assert SPEC is not None and SPEC.loader is not None
bot = importlib.util.module_from_spec(SPEC)
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "12345:TEST")
os.environ.setdefault("AI_API_KEY", "test")
os.environ.setdefault("MEMORY_DB_PATH", ":memory:")
SPEC.loader.exec_module(bot)


@pytest.fixture()
def reset_db(tmp_path, monkeypatch):
    db_path = tmp_path / "memory.db"
    monkeypatch.setattr(bot, "MEMORY_DB_PATH", str(db_path))
    bot._init_memory_db()
    return db_path


def api_reset(reset_id="1234567890", announced_at="2026-09-22T04:00:00Z"):
    return bot._api_reset_to_item(
        {
            "id": reset_id,
            "reset_type": "regular",
            "announced_at": announced_at,
            "text": "Reset all propagated.",
            "source": {
                "type": "x_post",
                "url": f"https://x.com/thsottiaux/status/{reset_id}",
            },
        }
    )


def test_api_reset_item_uses_canonical_x_id():
    item = api_reset()
    assert item["source"] == "api"
    assert item["source_event_id"] == "1234567890"
    assert item["event_key"] == "tweet:1234567890"
    assert item["link"].endswith("/1234567890")


def test_first_api_poll_baselines_without_alert(reset_db):
    item = api_reset()
    assert bot._record_codex_observation(item, 100, baseline=True) is False
    assert bot._load_codex_state("api_only_initialized") is None


@pytest.mark.asyncio
async def test_status_query_does_not_hide_new_reset_from_scheduler(reset_db, monkeypatch):
    tag = bot.CODEX_RESET_API_ETAG_STATE_KEY
    bot._save_codex_state(tag, '"previous"')
    requests = []
    status = {"data": {"latest_reset": {"id": "1234567890"}}}

    def handler(request):
        requests.append(request.headers.get("If-None-Match"))
        if requests[-1] == '"latest"':
            return httpx.Response(304)
        return httpx.Response(200, headers={"ETag": '"latest"'}, json=status)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(bot.httpx, "AsyncClient", lambda **kwargs: real_client(
        **kwargs, transport=httpx.MockTransport(handler)
    ))
    assert await bot._fetch_codex_reset_api(use_etag=False) == status
    assert await bot._fetch_codex_reset_api() == status
    assert bot._load_codex_state(tag) == '"latest"'
    assert requests == [None, '"previous"']


def test_new_api_reset_is_returned_once(reset_db):
    item = api_reset()
    assert bot._record_codex_observation(item, 100, baseline=False) is True
    bot._mark_codex_event_notified(item["event_key"], 123, now=101)
    assert bot._record_codex_observation(item, 200, baseline=False) is False


def test_alert_record_prevents_repeat_after_observation_write_issue(reset_db):
    item = api_reset()
    bot._save_codex_reset_alert(item["event_key"], 123, 999, None)
    assert bot._record_codex_observation(item, 100, baseline=False) is False


def test_new_api_reset_id_is_not_suppressed_by_previous_event(reset_db):
    first = api_reset("1234567890", "2026-09-22T04:00:00Z")
    second = api_reset("9876543210", "2026-09-23T04:00:00Z")
    assert bot._record_codex_observation(first, 100, baseline=False) is True
    bot._mark_codex_event_notified(first["event_key"], 123, now=101)
    assert bot._record_codex_observation(second, 200, baseline=False) is True


def test_reset_command_uses_api_schedule_and_twitter_link(reset_db):
    status = {
        "data": {
            "latest_reset": {
                "id": "1234567890",
                "reset_type": "regular",
                "announced_at": "2026-09-12T08:09:17Z",
                "text": "Reset all propagated.",
                "source": {
                    "type": "x_post",
                    "url": "https://x.com/thsottiaux/status/1234567890",
                },
            },
            "scheduled_reset": {
                "id": "2222222222",
                "status": "scheduled",
                "reset_type": "regular",
                "announced_at": "2026-09-22T04:31:32Z",
                "scheduled_for": "2026-09-23T07:00:00Z",
                "text": "I promised a reset for Tuesday.",
                "source": {
                    "type": "x_post",
                    "url": "https://x.com/thsottiaux/status/2222222222",
                },
            },
        }
    }
    text = bot._format_reset_command(status)
    assert "上次重置：2026-09-12 16:09 (regular)" in text
    assert "下次预计重置：2026-09-23 15:00 (regular)" in text
    assert "https://x.com/thsottiaux/status/2222222222" in text


def test_reset_command_distinguishes_banked_and_regular(reset_db):
    status = {
        "data": {
            "latest_reset": {
                "id": "2116692529970311254",
                "reset_type": "banked",
                "announced_at": "2026-11-01T00:43:20Z",
                "text": "Banked 1/2",
                "source": {
                    "type": "x_post",
                    "url": "https://x.com/thsottiaux/status/2116692529970311254",
                },
            },
            "scheduled_reset": {
                "id": "3333333333",
                "status": "scheduled",
                "reset_type": "regular",
                "announced_at": "2026-11-01T01:00:00Z",
                "scheduled_for": "2026-11-02T07:00:00Z",
                "text": "Regular reset tomorrow.",
                "source": {
                    "type": "x_post",
                    "url": "https://x.com/thsottiaux/status/3333333333",
                },
            },
        }
    }
    text = bot._format_reset_command(status)
    assert "上次重置：2026-11-01 08:43 (banked)" in text
    assert "下次预计重置：2026-11-02 15:00 (regular)" in text


def test_alert_formatting_distinguishes_regular_and_banked():
    regular = bot._format_codex_reset_alert(
        {
            "reset_type": "regular",
            "description": "重置已完成。",
            "link": "https://x.com/thsottiaux/status/1234567890",
        }
    )
    banked = bot._format_codex_reset_alert(
        {
            "reset_type": "banked",
            "description": "Banked 1/2",
            "link": "https://x.com/thsottiaux/status/2116692529970311254",
        }
    )
    assert regular.splitlines()[0] == "🚨 <b>Codex Regular 重置已确认</b>"
    assert "类型：" not in regular
    assert "Banked" not in regular
    assert banked.splitlines()[0] == "🚨 <b>Codex Banked 重置已发放</b>"
    assert "类型：" not in banked
    assert "Regular" not in banked


def test_observation_persists_reset_type(reset_db):
    item = bot._api_reset_to_item(
        {
            "id": "2116692529970311254",
            "reset_type": "banked",
            "announced_at": "2026-11-01T00:43:20Z",
            "text": "Banked 1/2",
            "source": {
                "type": "x_post",
                "url": "https://x.com/thsottiaux/status/2116692529970311254",
            },
        }
    )
    assert bot._record_codex_observation(item, 100, baseline=False) is True
    conn = bot.sqlite3.connect(str(reset_db))
    try:
        row = conn.execute(
            "SELECT reset_type, title FROM codex_reset_observations WHERE source_event_id=?",
            ("2116692529970311254",),
        ).fetchone()
    finally:
        conn.close()
    assert row == ("banked", "[RESET CONFIRMED:BANKED] Codex Resets API")


@pytest.mark.asyncio
async def test_codex_reset_translation_uses_index(monkeypatch):
    calls = {}

    async def fake_ask(messages, model_name, temperature=0.2, *, base_url, headers):
        calls["model"] = model_name
        calls["temperature"] = temperature
        calls["messages"] = messages
        calls["base_url"] = base_url
        calls["headers"] = headers
        return "GPT-6 Sol 和 Luna 已发布。"

    monkeypatch.setattr(bot, "_ask_ai_once", fake_ask)
    translated = await bot._translate_codex_reset_text(
        "GPT-6 Sol and Luna are out. https://t.co/example"
    )
    assert translated == "GPT-6 Sol 和 Luna 已发布。"
    assert calls["model"] == "Index-Translate-35B-A3B"
    assert calls["base_url"] == "https://index-translate.bilibili.com/v1"
    assert calls["headers"]["Authorization"] == "Bearer group-ai-bot"
    assert calls["temperature"] == 0.1
    assert calls["messages"][1]["content"].endswith("https://t.co/example")


@pytest.mark.parametrize("text", ["/ln", "ln", "/ln hello", "ln hello"])
def test_luna_command_and_prefix_use_gpt_6_luna(text):
    assert bot._select_text_model(text) == "gpt-6-luna"


@pytest.mark.asyncio
@pytest.mark.parametrize("first_result", ["error", "", "   "])
async def test_codex_reset_translation_retries_before_success(monkeypatch, first_result):
    calls = []
    delays = []

    async def flaky_ask(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            if first_result == "error":
                raise RuntimeError("temporary translation failure")
            return first_result
        return "重置已完成。"

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(bot, "_ask_ai_once", flaky_ask)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    assert await bot._translate_codex_reset_text("Reset all propagated.") == "重置已完成。"
    assert calls == ["Index-Translate-35B-A3B", "Index-Translate-35B-A3B"]
    assert delays == [2]


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_response", [False, True])
async def test_codex_reset_translation_falls_back_only_after_three_attempts(
    monkeypatch, empty_response
):
    calls = []
    delays = []

    async def failing_ask(*args, **kwargs):
        calls.append(args[1])
        if empty_response:
            return ""
        raise RuntimeError("translation unavailable")

    async def fake_sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(bot, "_ask_ai_once", failing_ask)
    monkeypatch.setattr(bot.asyncio, "sleep", fake_sleep)
    original = "Reset all propagated. https://x.com/example/status/123"
    assert await bot._translate_codex_reset_text(original) == original
    assert len(calls) == 3
    assert delays == [2, 4]


@pytest.mark.asyncio
async def test_codex_reset_translation_skips_empty_source(monkeypatch):
    async def unexpected_ask(*args, **kwargs):
        pytest.fail("empty source should not call AI")

    monkeypatch.setattr(bot, "_ask_ai_once", unexpected_ask)
    assert await bot._translate_codex_reset_text("   ") == ""