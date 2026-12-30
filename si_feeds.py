"""Public SI announcements: feed parsing, display and a durable pin queue."""

import asyncio
import csv
import io
import json
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape, unescape
from html.parser import HTMLParser
from unicodedata import normalize
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

import httpx

RESET_CSV = "https://si-resets.com/data/all-resets.csv"
LAUNCH_JSON = "https://si-launches.com/api/v1/launches.json"
RESET_RSS = "https://si-resets.com/rss.xml"
RESET_TRACKER_HOSTS = {
    "claude": "claude-reset.com", "gemini": "gemini-resets.com", "codex": "gpt-resets.com",
    "kimi": "kimi-resets.com", "qwen": "qwen-resets.com", "glm": "glm-resets.com",
    "musecode": "musecode-resets.com", "grok": "grok.si-resets.com",
}
RESET_QUERY = ("codex", "claude", "gemini")
RESET_NAMES = {
    "codex": "Codex", "claude": "Claude", "gemini": "Gemini / Antigravity",
    "kimi": "Kimi", "qwen": "Qwen", "glm": "GLM", "musecode": "Muse Code", "grok": "Grok",
}
RESET_TYPES = {
    "full": "Regular", "partial": "Partial", "banked": "Banked",
}


def _vendor_key(value):
    return "".join(char for char in normalize("NFKC", value).casefold() if char.isalnum())


# SI Launches lab ID, corresponding SI Resets tracker, then common names.
VENDOR_GROUPS = {
    "openai": ("codex", "ChatGPT", "GPT", "Sora", "DALL-E"),
    "anthropic": ("claude", "Claude Code"),
    "google": ("gemini", "Antigravity", "Google DeepMind", "DeepMind", "谷歌", "Gemma", "Veo", "Imagen"),
    "moonshotai": ("kimi", "Moonshot", "月之暗面"),
    "alibaba": ("qwen", "Aliyun", "Alibaba Cloud", "阿里", "阿里巴巴", "阿里云", "千问", "通义", "通义千问"),
    "zhipuai": ("glm", "Z.ai", "Zhipu", "ZCode", "智谱", "智谱AI", "智谱清言"),
    "meta": ("musecode", "Muse", "Muse Code", "Llama"),
    "xai": ("grok", "SpaceX", "SpaceXSI"),
    "deepseek": (None, "深度求索"),
}
VENDOR_ALIASES = {
    _vendor_key(alias): lab
    for lab, names in VENDOR_GROUPS.items()
    for alias in (lab, *names)
    if alias
}
MODEL_FAMILIES = (
    (r"(?:chatgpt|gpt|codex|sora|dalle)\d|o[1-9](?:mini|pro|preview)?$", "openai"),
    (r"claude(?:opus|sonnet|haiku|fable|\d)", "anthropic"),
    (r"(?:gemini|gemma|veo|imagen)\d", "google"),
    (r"kimi(?:k)?\d", "moonshotai"),
    (r"qwen\d", "alibaba"),
    (r"glm\d", "zhipuai"),
    (r"llama\d|muse(?:code|glimmer|spark)", "meta"),
    (r"grok\d", "xai"),
    (r"deepseek[vr]?\d", "deepseek"),
)


def _vendor_group(key):
    if key in VENDOR_ALIASES:
        return VENDOR_ALIASES[key]
    return next((lab for pattern, lab in MODEL_FAMILIES if re.match(pattern, key)), key)


def _timestamp(value, day_precision=False):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None and day_precision and len(value) == 10:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() if dt.tzinfo is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


_FEED_URL = re.compile(
    r"(?<![\w.-])(?:https?://)?(?:[a-z0-9-]+\.)*si-(?:resets|launches)\.com"
    r"(?![\w-]|\.[a-z0-9])[A-Za-z0-9\-._~:/?#\[\]@!$&'*+,;=%]*", re.IGNORECASE,
)


def _original_url(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return ""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").lower()
        if (parsed.scheme == "https" and host and not parsed.username
                and not _FEED_URL.match(f"https://{host}/") and host not in RESET_TRACKER_HOSTS.values()):
            return value
    except ValueError:
        pass
    return ""


_RELEASE_PAGE_BY_DOCUMENT = {
    ("docs.modelstudio.console.alibabacloud.com", "/en/model-studio/newly-released-models.md"):
        "https://docs.modelstudio.console.alibabacloud.com/en/model-studio/newly-released-models",
    ("docs.bigmodel.cn", "/cn/update/new-releases.md"):
        "https://docs.bigmodel.cn/cn/update/new-releases",
}
_LOCALE_PAGE_HOSTS = {
    "docs.modelstudio.console.alibabacloud.com", "docs.bigmodel.cn", "api-docs.deepseek.com", "openai.com",
    "www.kimi.com", "blog.google", "www.anthropic.com", "qwenlm.github.io", "z.ai",
}


def _release_page_url(value):
    url = _original_url(value)
    if not url:
        return ""
    parsed = urlsplit(url)
    host = parsed.hostname.rstrip(".")
    path = unquote(parsed.path).rstrip("/")
    if page := _RELEASE_PAGE_BY_DOCUMENT.get((host, path)):
        return page
    if host == "raw.githubusercontent.com" or path.lower().endswith((".md", ".mdx", ".txt", ".json", ".xml", ".csv", ".yaml", ".yml")):
        return ""
    return url


def _without_feed_urls(text):
    return _FEED_URL.sub("", text).strip()


def strip_feed_links(body, *, launch=False):
    """Keep only displayable links, including in notifications already queued."""
    def replace(match):
        prefix, url, label = match.groups()
        decoded = unescape(url)
        display_url = _release_page_url(decoded) if launch else _original_url(decoded)
        if label == "查看公告":
            return _announcement_footer(display_url)
        if display_url:
            return match[0] if display_url == decoded else (prefix or "") + _link(unescape(label), display_url)
        return (prefix or "") + label

    return re.sub(r'( · |\n\n)?<a href="([^"]+)">([^<]*)</a>', replace, body)


def _link(label, url):
    text = escape(label)
    return f'<a href="{escape(url, quote=True)}">{text}</a>' if url else text


def _headline(icon, label):
    return f"{icon} <b>{escape(label)}</b>"


def _announcement_footer(url):
    return f"\n\n{_link('查看公告', url)}" if url else ""


_ANNOUNCEMENT_LINK = re.compile(r'(?: · |\n\n)(<a href="([^"]+)">查看公告</a>)\Z')
_LAUNCH_SUMMARY = "<b>发布摘要</b>\n"


class _AnnouncementLanguages(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.language = ""
        self.alternates = {}
        self.head_complete = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.language = (attrs.get("lang") or "").lower()
        if tag == "link" and attrs.get("rel") == "alternate":
            lang = (attrs.get("hreflang") or "").lower()
            url = _release_page_url(attrs.get("href"))
            if url and urlsplit(url).netloc == urlsplit(self.url).netloc:
                self.alternates.setdefault(lang, url)

    def handle_endtag(self, tag):
        if tag == "head":
            self.head_complete = True

    def urls(self):
        def get(*languages):
            return next((self.alternates[lang] for lang in languages if lang in self.alternates), "")

        zh = self.url if self.language.startswith("zh") else get("zh-hans-cn", "zh-cn", "zh-hans", "zh", "zh-hant", "zh-tw")
        en = self.url if self.language.startswith("en") else get("en", "en-us", "en-gb")
        return zh, en


async def _announcement_languages(url):
    if urlsplit(url).netloc not in _LOCALE_PAGE_HOSTS:
        return "", ""
    parser = _AnnouncementLanguages(url)
    try:
        async with asyncio.timeout(5), httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers={"Accept": "text/html"}) as response:
                if response.status_code != 200 or not response.headers.get("content-type", "").startswith("text/html"):
                    return "", ""
                size = 0
                async for chunk in response.aiter_text(chunk_size=4096):
                    parser.feed(chunk)
                    size += len(chunk)
                    if parser.head_complete or size >= 65536:
                        break
    except (httpx.HTTPError, TimeoutError, ValueError, AssertionError):
        return "", ""
    return parser.urls()


async def enrich_launch_notice(body, translate):
    body = strip_feed_links(body, launch=True)
    announcement = _ANNOUNCEMENT_LINK.search(body)
    footer = ""
    url = ""
    if announcement:
        url = unescape(announcement[2])
        footer = body[announcement.start():]
        body = body[:announcement.start()]
    before_summary, separator, summary = body.partition(f"\n\n{_LAUNCH_SUMMARY}")

    async def chinese_summary():
        if not separator or re.search(r"[\u3400-\u9fff]", unescape(summary)):
            return ""
        return _without_feed_urls(await translate(unescape(summary)))

    (zh, en), translated = await asyncio.gather(_announcement_languages(url), chinese_summary())
    if translated and translated != unescape(summary):
        body = f"{before_summary}\n\n<b>中文摘要</b>\n{escape(translated)}\n\n<b>摘要原文</b>\n{summary}"
    if zh or en:
        links = [_link(label, page) for label, page in (("查看中文公告", zh), ("查看英文公告", en)) if page]
        footer = "\n\n" + "\n".join(links)
    return body + footer


def _datetime(at, tz):
    local = datetime.fromtimestamp(at, ZoneInfo(tz))
    offset = local.strftime("%z")
    hours, minutes = int(offset[1:3]), offset[3:5]
    suffix = f"{offset[0]}{hours}" if hours or minutes != "00" else ""
    if minutes != "00":
        suffix += f":{minutes}"
    return f"{local:%Y-%m-%d %H:%M}（UTC{suffix}）"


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
    lab: str = ""
    summary: str = ""


@dataclass(frozen=True)
class Event:
    id: str
    at: float
    body: str
    day_precision: bool = False


@dataclass(frozen=True)
class ResetPost:
    text: str
    excerpt: bool


def parse_reset_posts(content):
    data = json.loads(content)
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("invalid SI tracker history")
    posts = {}
    for row in rows:
        text = (row.get("text") or "").strip()
        if row.get("announced") is True and row.get("kind") == "reset" and row.get("id") and text:
            source = row.get("source") or {}
            posts[str(row["id"])] = ResetPost(text, source.get("type") != "x_post")
    return posts


def parse_reset_descriptions(content):
    posts = {}
    for item in ElementTree.fromstring(content).findall("./channel/item"):
        key = item.findtext("guid")
        text = re.sub(r"\n\nData from [^\n]+ \(https://[^\n]+\)\s*$", "", item.findtext("description") or "").strip()
        if key and text:
            posts[key] = ResetPost(text, True)
    return posts


def parse_resets(content):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    if not {"tracker", "id", "date", "type"}.issubset(reader.fieldnames or ()):
        raise ValueError("invalid SI Resets CSV header")
    rows = []
    for row in reader:
        tracker, event_id = row["tracker"], row["id"]
        day_precision = len(row["date"] or "") == 10
        at = _timestamp(row["date"], day_precision)
        if tracker and event_id and at is not None and row["type"] in RESET_TYPES:
            rows.append(Reset(tracker, event_id, at, row["type"], _original_url(row.get("source_url")), day_precision))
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
        lab = str(row.get("lab") or "")
        vendor = row.get("lab_name") or lab
        summary = row.get("summary")
        models[event_id] = Model(event_id, announcement if isinstance(announcement, str) and announcement else event_id,
                                 name[:200], str(vendor)[:150], at, row.get("precision") or "minute",
                                 _release_page_url(row.get("announcement_url")) or _release_page_url(row.get("url")), lab,
                                 _without_feed_urls(summary) if isinstance(summary, str) else "")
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
reset_descriptions = Feed(RESET_RSS, "application/rss+xml", parse_reset_descriptions)
reset_histories = {
    tracker: Feed(f"https://{host}/api/v1/resets?limit=200", "application/json", parse_reset_posts)
    for tracker, host in RESET_TRACKER_HOSTS.items()
}


async def get_reset_post(event_id):
    """Enrich a queued CSV event only; bodies never trigger notifications."""
    tracker, _, reset_id = event_id.partition(":")
    feed = reset_histories.get(tracker)
    if feed:
        try:
            post = (await feed.get()).get(reset_id)
        except (httpx.HTTPError, ValueError, RuntimeError):
            post = None
        if post:
            return post
    return (await reset_descriptions.get()).get(event_id)


def format_reset(rows, tz, query=""):
    heading = _headline("🔄", "最近额度重置")
    latest = {}
    for row in rows:
        latest.setdefault(row.tracker, _launch_date(row.at, "day" if row.day_precision else "minute", tz))
    keys = RESET_QUERY
    if query:
        key = _vendor_key(query)
        lab = _vendor_group(key)
        tracker = VENDOR_GROUPS[lab][0] if lab in VENDOR_GROUPS else next(
            (tracker for tracker in latest if _vendor_key(tracker) == key), None)
        if not tracker or tracker not in latest:
            return f"{heading}\n未找到「{escape(_without_feed_urls(query[:100]))}」的已公告重置记录。"
        keys = (tracker,)
    lines = [f"<b>{escape(RESET_NAMES.get(key, key))}</b>：{latest.get(key, '暂无记录')}" for key in keys]
    return "\n".join([heading, *lines])


def format_launch(models, tz, query=""):
    heading = _headline("🚀", "最近模型发布")
    limit = 3
    if query:
        key = _vendor_key(query)
        lab = _vendor_group(key)
        models = [model for model in models if key and (
            lab == _vendor_group(_vendor_key(model.lab or model.vendor)) or key == _vendor_key(model.vendor)
        )]
        limit = 1
    lines = []
    for index, group in enumerate(list(_launch_groups(models).values())[:limit], 1):
        latest = group[0]
        name = "、".join(model.name for model in group[:5])
        if len(group) > 5:
            name += f" 等 {len(group)} 个模型"
        vendor = f" · {escape(latest.vendor)}" if latest.vendor else ""
        number = f"{index}. " if not query else ""
        url = next((model.url for model in group if model.url), "")
        lines.append(f"{number}{_link(name, url)}{vendor} · {_launch_date(latest.at, latest.precision, tz)}")
    if not lines:
        lines.append(f"未找到「{escape(_without_feed_urls(query[:100]))}」的模型发布记录。" if query else "暂无记录")
    return "\n".join([heading, *lines])


def reset_events(rows, tz):
    for row in rows:
        name = RESET_NAMES.get(row.tracker, row.tracker)
        date = _launch_date(row.at, "day" if row.day_precision else "minute", tz)
        title = _headline("🚨", f"{name} {RESET_TYPES[row.kind]} 重置")
        body = f"{title}\n<b>公告时间</b>：{date}{_announcement_footer(row.url)}"
        yield Event(f"{row.tracker}:{row.id}", row.at, body, row.day_precision)


def reset_notice_messages(heading, post, translated):
    announcement = _ANNOUNCEMENT_LINK.search(heading)
    if announcement:
        heading = heading[:announcement.start()]
    original_label = "公告摘录" if post.excerpt else "公告原文"
    original_text = _without_feed_urls(post.text)
    translated = _without_feed_urls(translated)
    original = f"<b>{original_label}</b>\n{escape(original_text)}"
    if announcement:
        original += f"\n\n{announcement[1]}"
    chinese = f"<b>中文译文</b>\n{escape(translated)}" if translated and translated != original_text else ""

    def fits(message):
        visible = unescape(re.sub(r"<[^>]+>", "", message))
        return len(visible.encode("utf-16-le")) // 2 <= 4096

    full = "\n\n".join(part for part in (heading, chinese, original) if part)
    if fits(full):
        return full, None
    main = f"{heading}\n\n{chinese}"
    if chinese and fits(main) and fits(original):
        return main, original
    original_only = f"{heading}\n\n{original}"
    if fits(original_only):
        return original_only, None
    raise ValueError("SI reset announcement exceeds the Telegram message limit")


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
        url = next((model.url for model in group if model.url), "")
        title = f"模型发布 · {latest.vendor}" if latest.vendor else "模型发布"
        lines = [_headline("🚀", title)]
        lines.extend(f"• {escape(model.name)}" for model in group[:10])
        if len(group) > 10:
            suffix = "，见公告" if url else ""
            lines.append(f"另有 {len(group) - 10} 个型号{suffix}")
        lines.append(f"<b>发布时间</b>：{_launch_date(latest.at, latest.precision, tz)}")
        summary = "\n".join(dict.fromkeys(model.summary for model in group if model.summary))
        summary = (summary[:599].rstrip() + "…") if len(summary) > 600 else summary
        body = "\n".join(lines)
        if summary:
            body += f"\n\n{_LAUNCH_SUMMARY}{escape(summary)}"
        body += _announcement_footer(url)
        yield Event(key, latest.at, body, latest.precision == "day")


class AlertStore:
    def __init__(self, path):
        self.path = path

    @staticmethod
    def create_tables(conn):
        conn.execute("CREATE TABLE IF NOT EXISTS si_feed_baselines (source TEXT PRIMARY KEY, initialized_at REAL NOT NULL)")
        conn.execute("""CREATE TABLE IF NOT EXISTS si_alerts (
            source TEXT NOT NULL, event_id TEXT NOT NULL, event_at REAL NOT NULL, body TEXT,
            state TEXT NOT NULL, message_id INTEGER, expires_at REAL, previous_message_id INTEGER,
            reply_body TEXT,
            PRIMARY KEY(source, event_id)
        )""")
        if not any(row[1] == "reply_body" for row in conn.execute("PRAGMA table_info(si_alerts)")):
            conn.execute("ALTER TABLE si_alerts ADD COLUMN reply_body TEXT")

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

    def sent(self, alert, message_id, reply_body=None):
        self._update(alert, "message_id=?, reply_body=?", message_id, reply_body)

    def reply_sent(self, alert):
        self._update(alert, "reply_body=NULL")

    def pinned(self, alert, expires_at, previous_id):
        self._update(alert, "state='pinned', expires_at=?, previous_message_id=?", expires_at, previous_id)

    def expired(self, alert):
        self._update(alert, "state='done'")
