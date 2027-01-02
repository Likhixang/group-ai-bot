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
- (optional) `DS_MODEL`, `GEMINI_MODEL`, `LUNA_MODEL` — text models for `/ds`, `/gm`, `/ln`. If `DS_MODEL` is unset, the bot still accepts the legacy `AI_MODEL` setting.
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
- `/ds`, `/gm`, or `/ln` followed by your question — choose a text model. The `/` is optional.
- `img your prompt` or `/img your prompt` — generate an image with `gpt-image-2`
- Reply to a bot-generated text message to continue the text context (no prefix needed)
- Reply to a bot-generated image with edit instructions to modify that image
- `edit your instructions` or `/edit your instructions` — edit the replied image; also works when uploading a photo with the edit instruction as caption
- `/av <code>` (for example, `/av ABP-001`) — retrieve the jacket from R18.dev; after the global cleanup TTL, the command and cover result are deleted
- Reply to an image with `/av`, or send an image with `/av` as its caption — search AVScan for matching codes; after the global cleanup TTL, the source image, command, and result are all deleted
- `/ip <IP>` — look up IPv4 or IPv6 with [IPQuery (ipqry.com)](https://ipqry.com). Shows the purity score (out of 100) and grade using IPQuery's web scoring rules, plus location, ASN, ISP, risk signals and DNS blocklist hits.
- `/price <model ID>` (e.g. `/price gpt-4.1` or `/price openai/gpt-4.1`) — query models.dev pricing in USD per million tokens, including recorded cache and context-tier prices. Prefer native-provider pricing; specify a provider/model ID if ambiguous. Uses `MODELS_DEV_CACHE_TTL` (default 3600 seconds); command and reply follow the global cleanup TTL. Missing prices are not treated as zero. The obsolete `/status` command has been removed.
- `/new` — clear your personal chat context
- `/force_new` — clear all AI conversation memory in the current group (super-admin only)
- `/pin content` — update the daily pinned message in the target topic (super-admin only)
- Reply to a message with native formatting (bold/italic/link/code…) and send `/pin` to pin it with formatting preserved; bare `/pin` re-posts the stored content (formatting included)
- Use `ALLOWED_TOPIC_IDS` to restrict the bot to specific forum topics.
- Configure a target topic for automated daily pinned messages (default: Beijing time 00:01)
- `/reset [vendor]` — latest quota reset; defaults to Codex, Claude, and Gemini / Antigravity.
- `/launch [vendor]` — latest model release; defaults to the three latest release batches.
- Group chat memory records recent conversation (default 50 items, oldest evicted automatically)

## 4. Persistent Memory

- Uses SQLite by default: `/data/memory.db`
- `docker compose` mounts a persistent volume; memory survives container restarts

## 5. Security

- Do not commit `.env` to git.
