"""Regression coverage for SI Resets, SI Launches, and the command views."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

import bot
import si_feeds as si


CSV = b"""tracker,id,date,type,scope,source_url,permalink,verification
codex,old,2025-01-01T00:00:00Z,full,all,https://x.com/example/status/101,,curated
kimi,101,2025-02-02T00:00:00Z,partial,paid,https://x.com/example/status/101,,curated
qwen,day,2025-02-02,full,paid,https://www.alibabacloud.com/help/example,,curated
claude,101,2025-02-02T02:00:00Z,banked,paid,https://support.claude.com/en/articles/101,,curated
gemini,101,2025-02-02T04:00:00Z,full,all,https://x.com/example/status/101,,provisional
codex,101,2025-02-02T06:00:00Z,full,all,https://x.com/example/status/101,,curated
"""


def model(model_id, at, *, batch=None, name=None, vendor="Vendor A", **extras):
    return dict({"id": model_id, "announcement_id": batch or model_id,
                 "kind": "model", "status": "live", "retracted": False,
                 "name": name or model_id, "lab_name": vendor, "released_at": at,
                 "announcement_url": "https://example.com/announcement"}, **extras)


def launch_payload(*rows):
    return json.dumps({"schema": 1, "launches": rows}).encode()


def test_reset_command_is_three_provider_times_only():
    rows = si.parse_resets(CSV)
    text = si.format_reset(rows, "Asia/Shanghai")
    assert text.splitlines()[1:4] == [
        "<b>Codex</b>：2025-02-02 14:00",
        "<b>Claude Code</b>：2025-02-02 10:00",
        "<b>Gemini / Antigravity</b>：2025-02-02 12:00",
    ]
    assert "Kimi" not in text and "手动领取" not in text and "预告" not in text


def test_reset_alerts_cover_other_trackers_and_keep_non_x_sources():
    alerts = {event.id: event.body for event in si.reset_events(si.parse_resets(CSV), "UTC")}
    assert "kimi:101" in alerts and "部分重置" in alerts["kimi:101"]
    assert "额度券" in alerts["claude:101"] and "https://support.claude.com" in alerts["claude:101"]
    assert "gemini:101" in alerts and "codex:101" in alerts
    assert "2025-02-02（UTC）" in alerts["qwen:day"] and "00:00" not in alerts["qwen:day"]


def test_launch_command_counts_three_batches_not_individual_models_or_vendors():
    date = "2025-02-01T10:00:00Z"
    rows = si.parse_launches(launch_payload(
        model("Older same vendor", "2025-01-30T10:00:00Z"),
        model("Model A", date, batch="joint"),
        model("Another lab", "2025-01-31T00:00:00Z", vendor="Vendor B", precision="day"),
        model("Model B", date, batch="joint"),
        model("Unrelated older", "2025-01-29T10:00:00Z"),
        model("Withdrawn", "2025-02-03T10:00:00Z", retracted=True),
        model("Agent announcement", "2025-02-04T10:00:00Z", kind="agent"),
    ))
    text = si.format_launch(rows, "Asia/Shanghai")
    lines = text.splitlines()[1:4]
    assert "Model A、Model B" in lines[0] and "2025-02-01 18:00" in lines[0]
    assert "Another lab" in lines[1] and "2025-01-31（UTC）" in lines[1]
    assert "Older same vendor" in lines[2]
    assert not any(name in text for name in ("Withdrawn", "Agent announcement", "Unrelated older"))
    launch_alerts = {item.id: item.body for item in si.launch_events(rows, "UTC")}
    assert "Model A" in launch_alerts["joint"] and "Model B" in launch_alerts["joint"]
    assert len(launch_alerts) == 4


@pytest.mark.parametrize("content", [b"<html>Not an API</html>", b'{"launches": []}'])
def test_feed_rejects_invalid_launch_payload(content):
    with pytest.raises(ValueError):
        si.parse_launches(content)


@pytest.mark.asyncio
async def test_commands_and_monitor_can_share_a_conditional_feed(monkeypatch):
    requests = []
    def handler(request):
        requests.append(request.headers.get("If-None-Match"))
        if requests[-1] == '"stable"':
            return httpx.Response(304)
        return httpx.Response(200, headers={"ETag": '"stable"'}, content=CSV)

    client = httpx.AsyncClient
    monkeypatch.setattr(si.httpx, "AsyncClient", lambda **kwargs: client(
        **kwargs, transport=httpx.MockTransport(handler)))
    feed = si.Feed(si.RESET_CSV, "text/csv", si.parse_resets)
    command_snapshot = await feed.get()
    assert await feed.get() == command_snapshot
    feed._next_request = 0
    assert await feed.get() == command_snapshot
    assert requests == [None, '"stable"']


@pytest.mark.asyncio
@pytest.mark.parametrize("command,feed,rows,expected", [
    ("reset_cmd", "reset_feed", si.parse_resets(CSV), "Codex"),
    ("launch_cmd", "launch_feed", si.parse_launches(launch_payload(model("Model A", "2025-02-01T10:00:00Z"))), "Model A"),
])
async def test_command_replies_follow_existing_cleanup(monkeypatch, command, feed, rows, expected):
    monkeypatch.setattr(si, feed, SimpleNamespace(get=AsyncMock(return_value=rows)))
    reply = AsyncMock()
    monkeypatch.setattr(bot, "_reply_and_cleanup", reply)
    chat = SimpleNamespace(type=bot.ChatType.PRIVATE)
    message = SimpleNamespace(from_user=SimpleNamespace(id=bot.SUPER_ADMIN_ID))
    update = SimpleNamespace(effective_chat=chat, effective_message=message)
    await getattr(bot, command)(update, object())
    reply.assert_awaited_once()
    assert expected in reply.await_args.args[2]
    assert reply.await_args.args[3] == bot.NOTICE_DELETE_TTL


@pytest.mark.parametrize("text", ["/ln", "ln", "/ln hello", "ln hello"])
def test_luna_command_and_prefix_use_gpt_6_luna(text):
    assert bot._select_text_model(text) == "gpt-6-luna"
