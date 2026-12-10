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
- `qimg your prompt` or `/qimg your prompt` — generate an image with `qwen-image` (auto-deleted after 30 seconds)
- Reply to a bot-generated text message to continue the text context (no prefix needed)
- Reply to a bot-generated image with edit instructions to modify that image
- `edit your instructions` or `/edit your instructions` — edit the replied image; also works when uploading a photo with the edit instruction as caption
- `/av <code>` (for example, `/av ABP-001`) — retrieve the jacket from R18.dev; after the global cleanup TTL, the command and cover result are deleted
- Reply to an image with `/av`, or send an image with `/av` as its caption — search AVScan for matching codes; after the global cleanup TTL, the source image, command, and result are all deleted
- `/ip <IP>` — query ipbot.net and [IPOK (ipok.io)](https://ipok.io) concurrently, displayed in that order as a two-source report. IPOK uses `GET https://ipok.io/api/ip?ip=<IP>`; its risk (higher is worse) is converted to purity with `100 - risk` only when `riskAssessment.scoreAvailable` is strictly `true` and risk is a finite number within 0–100. Only available numeric scores contribute to the reference average; missing/unavailable scores are not replaced with 0 or 100, and a failed source does not hide the other. Reports link to IPOK; service hints are not live unlock tests. Scores use different methodologies and are for reference only
- `/price <model ID>` (e.g. `/price gpt-4.1` or `/price openai/gpt-4.1`) — query models.dev pricing in USD per million tokens, including recorded cache and context-tier prices. Prefer native-provider pricing; specify a provider/model ID if ambiguous. Uses `MODELS_DEV_CACHE_TTL` (default 3600 seconds); command and reply follow the global cleanup TTL. Missing prices are not treated as zero. The obsolete `/status` command has been removed.
- `/new` — clear your personal chat context
- `/new_group` — clear the group chat memory (super-admin only)
- `/pin content` — update the daily pinned message in the target topic (super-admin only)
- Reply to a message with native formatting (bold/italic/link/code…) and send `/pin` to pin it with formatting preserved; bare `/pin` re-posts the stored content (formatting included)
- Configure per-topic strategies (e.g. topic `1`: safe-for-work, topic `45807`: default style)
- Configure a topic to auto-enable/disable on a schedule (e.g. Beijing time 23:00–05:00 open, closed otherwise)
- Configure a target topic for automated daily pinned messages (default: Beijing time 00:01)
- Monitor the official Codex Resets API and announce each newly reported reset with `Regular` vs `Banked` distinguished in the alert title; the first successful poll creates a historical baseline without replaying old events
- The `/reset` command shows the latest confirmed reset and the next scheduled reset (labeled `regular` or `banked`) with source links; command and reply are deleted after 30 seconds
- Validate and fetch the full source X post (including long posts) before translation; keep only the footer source link. Retry source failures 3 times, then defer to the next poll instead of publishing incomplete API text
- Translate reset alerts into simplified Chinese with `LUNA_MODEL` (default: `gpt-6-luna`, shared with `/ln` and `ln`); retry failures or empty responses up to 3 total attempts, waiting 2 and 4 seconds before falling back to the complete original text
- Do not silently truncate alerts at 1200 characters; reject messages exceeding Telegram's 4096-unit limit before changing pins or sending
- Temporarily pin each confirmed reset alert for 30 minutes; the first poll creates a historical baseline without replaying old events
- Group chat memory records recent conversation (default 50 items, oldest evicted automatically)

## 4. Persistent Memory

- Uses SQLite by default: `/data/memory.db`
- `docker compose` mounts a persistent volume; memory survives container restarts

## 5. Security

- Do not commit `.env` to git.
