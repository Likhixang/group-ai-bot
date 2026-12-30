[English](README.md) | [中文](README.zh-CN.md)

# Group AI Bot (Docker Compose)

A Telegram group/channel bot that connects to an OpenAI-compatible API.

## 1. Environment Variables

Copy the template:

```bash
cp .env.example .env
```

Edit `.env` and fill in:

- `TELEGRAM_BOT_TOKEN`
- `AI_BASE_URL`
- `AI_API_KEY`
- (optional) `AI_MODEL`
- (optional) `IMAGE_MODEL` — 图片生成模型名（默认 gpt-image-2）
- (optional) `IMAGE_EDIT_MODEL` — 图生图模型名（默认同 IMAGE_MODEL）

- (optional) `MEMORY_MAX_TURNS`

- (optional) `SUPER_ADMIN_ID`
- (optional) `MEMORY_DB_PATH`
- (optional) `ALLOWED_GROUP_IDS`
- (optional) `ALLOWED_CHAT_USERNAMES`
- (optional) `ALLOWED_TOPIC_IDS`

- (optional) `PIN_TARGET_CHAT_ID`
- (optional) `PIN_TARGET_TOPIC_ID`
- (optional) `PIN_TZ`
- (optional) `PIN_HOUR`
- (optional) `PIN_MINUTE`
- (optional) `DEFAULT_DAILY_PIN_TEXT`

## 2. Start

```bash
docker compose up -d --build
```

View logs:

```bash
docker compose logs -f group-ai-bot
```

## 3. Usage in Groups

- Send a standalone HEX color (`#RGB`, `#RRGGBB`, or `RRGGBB`, case-insensitive) to get a 52×52 color swatch generated as PNG, without calling AI. The input and swatch are deleted after the global cleanup TTL (currently 30 seconds). Existing chat/topic permissions apply; normal text and edited messages do not trigger it.
- `oai your question` or `/oai your question` (GPT model: `gpt-5.5`)
- `img your prompt` or `/img your prompt` — generate an image with `gpt-image-2`
- Reply to a bot-generated text message to continue the text context (no prefix needed)
- Reply to a bot-generated image with edit instructions to modify that image
- `edit your instructions` or `/edit your instructions` — edit the replied image; also works when uploading a photo with the edit instruction as caption
- `/av <code>` (for example, `/av ABP-001`) — retrieve the jacket from R18.dev; after the global cleanup TTL, the command and cover result are deleted
- Reply to an image with `/av`, or send an image with `/av` as its caption — search AVScan for matching codes; after the global cleanup TTL, the source image, command, and result are all deleted
- `/ip <IP>` — look up IPv4 or IPv6 with [IPQuery (ipqry.com)](https://ipqry.com). Shows the purity score (out of 100) and grade using IPQuery's web scoring rules, plus location, ASN, ISP, risk signals and DNS blocklist hits.
- `/price <model ID>` (e.g. `/price gpt-4.1` or `/price openai/gpt-4.1`) — query models.dev pricing in USD per million tokens, including recorded cache and context-tier prices. Prefer native-provider pricing; specify a provider/model ID if ambiguous. Uses `MODELS_DEV_CACHE_TTL` (default 3600 seconds); command and reply follow the global cleanup TTL. Missing prices are not treated as zero. The obsolete `/status` command has been removed.
- `/new` — clear your personal chat context
- `/new_group` — clear the group chat memory (super-admin only)
- `/pin content` — update the daily pinned message in the target topic (super-admin only)
- Reply to a message with native formatting (bold/italic/link/code…) and send `/pin` to pin it with formatting preserved; bare `/pin` re-posts the stored content (formatting included)
- Configure per-topic strategies (e.g. topic `1`: safe-for-work, topic `45807`: default style)
- Configure a topic to auto-enable/disable on a schedule (e.g. Beijing time 23:00–05:00 open, closed otherwise)
- Configure a target topic for automated daily pinned messages (default: Beijing time 00:01)
- `/reset [vendor]` shows a vendor's latest announced quota-reset time from [SI Resets](https://si-resets.com/). Without a vendor it shows Codex, Claude, and Gemini / Antigravity.
- `/launch [vendor]` shows a vendor's latest model announcement from [SI Launches](https://si-launches.com/). Without a vendor it shows the latest three announcements across vendors. Models in the same announcement count as one entry; agent launches and retracted models are excluded. Both commands accept common vendor and product aliases (for example, OpenAI, ChatGPT, GPT, or Codex).
- Both commands and their replies are deleted after 30 seconds. Notifications cover all SI Resets trackers' announced resets and new model announcements, independent of the command display limits. Reset alerts show Regular, Banked, or Partial and include the Chinese translation followed by the announcement text (or a labeled excerpt) and a link. Times display their UTC offset; dates with no known time display as UTC dates.
- Both feeds start with a historical baseline without replaying old events. New announcements enter a shared SQLite queue and are pinned one at a time in the target topic for 30 minutes by default, then the previous managed pin is restored if unchanged.
- `SI_RESET_ENABLED` and `SI_LAUNCH_ENABLED` control automatic notifications independently; both default to enabled. `SI_POLL_INTERVAL` defaults to 120 seconds, and `SI_PIN_SECONDS` defaults to 1800 seconds. The former `CODEX_RESET_*` settings are no longer read.
- Group chat memory records recent conversation (default 50 items, oldest evicted automatically)

## 4. Persistent Memory

- Uses SQLite by default: `/data/memory.db`
- `docker compose` mounts a persistent volume; memory survives container restarts

## 5. Security

- Do not commit `.env` to git.
