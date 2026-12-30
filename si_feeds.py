"""Public SI announcements: feed parsing, display and a durable pin queue."""

import asyncio
import csv
import io
import json
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

RESET_CSV = "https://si-resets.com/data/all-resets.csv"
LAUNCH_JSON = "https://si-launches.com/api/v1/launches.json"
RESET_CREDIT = '<a href="https://si-resets.com/">SI Resets</a>'
LAUNCH_CREDIT = '<a href="https://si-launches.com/">SI Launches</a>'
RESET_QUERY = ("codex", "claude", "gemini")
RESET_NAMES = {
    "codex": "Codex", "claude": "Claude Code", "gemini": "Gemini / Antigravity",
    "kimi": "Kimi", "qwen": "Qwen", "glm": "GLM", "musecode": "Muse Code", "grok": "Grok",
}
RESET_TYPES = {"full": "完整重置", "partial": "部分重置", "banked": "额度券（需手动领取）"}


def _timestamp(value, day_precision=False):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None and day_precision and len(value) == 10:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() if dt.tzinfo is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _url(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme == "https" and parsed.hostname and not parsed.username:
            return value
    except ValueError:
        pass
    return ""


def _link(label, url):
    text = escape(label)
    return f'<a href="{escape(url, quote=True)}">{text}</a>' if url else text


def _datetime(at, tz):
    return datetime.fromtimestamp(at, ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


def _launch_date(at, precision, tz):
    if precision == "day":
        return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d（UTC）")
    return _datetime(at, tz)


@dataclass(frozen=True)
class Reset:
    tracker: str
    id: str
    at: float
    kind: str
    scope: str
    url: str
    day_precision: bool = False


@dataclass(frozen=True)
class Model:
    id: str
    announcement: str
    name: str
    vendor: str
    at: float
    precision: str
    url: str


@dataclass(frozen=True)
class Event:
    id: str
    at: float
    body: str
    day_precision: bool = False


def parse_resets(content):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    if not {"tracker", "id", "date", "type", "scope", "source_url", "permalink"}.issubset(reader.fieldnames or ()):
        raise ValueError("invalid SI Resets CSV header")
    rows = []
    for row in reader:
        tracker, event_id = row["tracker"], row["id"]
        day_precision = len(row["date"] or "") == 10
        at = _timestamp(row["date"], day_precision)
        if tracker and event_id and at is not None and row["type"] in RESET_TYPES:
            rows.append(Reset(tracker, event_id, at, row["type"], (row["scope"] or "")[:500],
                              _url(row["source_url"]) or _url(row["permalink"]), day_precision))
    if not rows:
        raise ValueError("no announced resets in SI Resets CSV")
    return sorted(rows, key=lambda row: row.at, reverse=True)


def parse_launches(content):
    data = json.loads(content)
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("launches"), list):
        raise ValueError("invalid SI Launches response")
    models = {}
    for row in data["launches"]:
        if (not isinstance(row, dict) or row.get("kind") != "model" or row.get("status") != "live"
                or row.get("retracted") is not False):
            continue
        event_id, name, at = row.get("id"), row.get("name"), _timestamp(row.get("released_at"))
        if not isinstance(event_id, str) or not event_id or not isinstance(name, str) or not name or at is None:
            continue
        announcement = row.get("announcement_id")
        vendor = row.get("lab_name") or row.get("lab") or ""
        models[event_id] = Model(event_id, announcement if isinstance(announcement, str) and announcement else event_id,
                                 name[:200], str(vendor)[:150], at, row.get("precision") or "minute",
                                 _url(row.get("announcement_url")) or _url(row.get("url")))
    return sorted(models.values(), key=lambda row: row.at, reverse=True)


class Feed:
    """One refresh per minute shared by commands and the background monitor."""

    def __init__(self, url, accept, parse):
        self.url, self.accept, self.parse = url, accept, parse
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._rows = None
        self._etag = None
        self._error = None

    async def get(self):
        async with self._lock:
            if time.monotonic() < self._next_request:
                if self._error is not None:
                    raise RuntimeError("SI feed refresh failed") from self._error
                return self._rows
            self._next_request = time.monotonic() + 60
            headers = {"Accept": self.accept, "User-Agent": "group-ai-bot/si-feeds/1.0"}
            if self._etag:
                headers["If-None-Match"] = self._etag
            try:
                async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
                    response = await client.get(self.url, headers=headers)
                if response.status_code != 304 or self._rows is None:
                    response.raise_for_status()
                    self._rows = self.parse(response.content)
                    self._etag = response.headers.get("ETag")
            except Exception as exc:
                self._error = exc
                raise
            self._error = None
            return self._rows


reset_feed = Feed(RESET_CSV, "text/csv", parse_resets)
launch_feed = Feed(LAUNCH_JSON, "application/json", parse_launches)


def format_reset(rows, tz):
    latest = {}
    for row in rows:
        latest.setdefault(row.tracker, _launch_date(row.at, "day" if row.day_precision else "minute", tz))
    lines = [f"<b>{RESET_NAMES[key]}</b>：{latest.get(key, '暂无记录')}"
             for key in RESET_QUERY]
    return "\n".join(["🔄 <b>最近额度重置</b>", *lines, "", f"数据：{RESET_CREDIT}"])


def format_launch(models, tz):
    lines = []
    for index, group in enumerate(list(_launch_groups(models).values())[:3], 1):
        latest = group[0]
        name = "、".join(model.name for model in group[:5])
        if len(group) > 5:
            name += f" 等 {len(group)} 个模型"
        vendor = f" · {escape(latest.vendor)}" if latest.vendor else ""
        lines.append(f"{index}. {_link(name, latest.url)}{vendor} · {_launch_date(latest.at, latest.precision, tz)}")
    return "\n".join(["🚀 <b>最近模型发布</b>", *(lines or ["暂无记录"]), "", f"数据：{LAUNCH_CREDIT}"])


def reset_events(rows, tz):
    for row in rows:
        name = escape(RESET_NAMES.get(row.tracker, row.tracker))
        date = _launch_date(row.at, "day" if row.day_precision else "minute", tz)
        lines = [f"🔄 <b>{name} · {RESET_TYPES[row.kind]}</b>", f"公告时间：{date}"]
        if row.scope:
            lines.append(f"适用范围：{escape(row.scope)}")
        if row.url:
            lines.append(_link("查看公告", row.url))
        lines.append(f"数据：{RESET_CREDIT}")
        yield Event(f"{row.tracker}:{row.id}", row.at, "\n".join(lines), row.day_precision)


def _launch_groups(models):
    groups = defaultdict(list)
    now = time.time()
    for model in models:
        if model.at <= now:
            groups[model.announcement].append(model)
    return groups


def launch_events(models, tz):
    for key, group in _launch_groups(models).items():
        latest = group[0]
        lines = [f"🚀 <b>模型发布 · {escape(latest.vendor)}</b>" if latest.vendor else "🚀 <b>模型发布</b>"]
        lines.extend(f"• {escape(model.name)}" for model in group[:10])
        if len(group) > 10:
            lines.append(f"另有 {len(group) - 10} 个型号，见公告")
        lines.append(f"发布时间：{_launch_date(latest.at, latest.precision, tz)}")
        if latest.url:
            lines.append(_link("查看发布公告", latest.url))
        lines.append(f"数据：{LAUNCH_CREDIT}")
        yield Event(key, latest.at, "\n".join(lines), latest.precision == "day")


class AlertStore:
    def __init__(self, path):
        self.path = path

    @staticmethod
    def create_tables(conn):
        conn.execute("CREATE TABLE IF NOT EXISTS si_feed_baselines (source TEXT PRIMARY KEY, initialized_at REAL NOT NULL)")
        conn.execute("""CREATE TABLE IF NOT EXISTS si_alerts (
            source TEXT NOT NULL, event_id TEXT NOT NULL, event_at REAL NOT NULL, body TEXT,
            state TEXT NOT NULL, message_id INTEGER, expires_at REAL, previous_message_id INTEGER,
            PRIMARY KEY(source, event_id)
        )""")

    def stage(self, source, events):
        events = list(events)
        if not events and source != "launch":
            return
        with closing(sqlite3.connect(self.path)) as conn, conn:
            baseline = conn.execute("SELECT initialized_at FROM si_feed_baselines WHERE source=?", (source,)).fetchone()
            now = time.time()
            if not baseline and not events:
                return
            cutoff = baseline[0] if baseline else now
            if not baseline:
                conn.execute("INSERT INTO si_feed_baselines VALUES (?, ?)", (source, cutoff))
            if source == "launch":
                # A corrected/retracted model no longer present in this snapshot cannot be newly pinned.
                conn.execute("UPDATE si_alerts SET body=NULL WHERE source=? AND state='pending'", (source,))
            conn.executemany("""INSERT INTO si_alerts(source, event_id, event_at, body, state)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, event_id) DO UPDATE SET body=excluded.body, event_at=excluded.event_at
                WHERE si_alerts.state='pending'""",
                ((source, event.id, event.at, event.body,
                  "pending" if baseline and event.at + (86399 if event.day_precision else 0) >= cutoff else "seen")
                 for event in events if event.at <= now),
            )

    def _one(self, sql, params=()):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(sql, params).fetchone()

    def active(self):
        return self._one("SELECT * FROM si_alerts WHERE state='pinned' LIMIT 1")

    def pending(self, sources=("reset", "launch")):
        if not sources:
            return None
        placeholders = ",".join("?" for _ in sources)
        return self._one(f"""SELECT * FROM si_alerts WHERE state='pending' AND body IS NOT NULL
                            AND source IN ({placeholders}) ORDER BY event_at, source, event_id LIMIT 1""", sources)

    def _update(self, alert, sql, *params):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(f"UPDATE si_alerts SET {sql} WHERE source=? AND event_id=?",
                         (*params, alert["source"], alert["event_id"]))

    def sent(self, alert, message_id):
        self._update(alert, "message_id=?", message_id)

    def pinned(self, alert, expires_at, previous_id):
        self._update(alert, "state='pinned', expires_at=?, previous_message_id=?", expires_at, previous_id)

    def expired(self, alert):
        self._update(alert, "state='done'")
