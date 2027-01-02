[English](README.md) | [中文](README.zh-CN.md)

# Group AI Bot (Docker Compose)

这是一个 Telegram 群组/频道机器人，支持接入 OpenAI 兼容 API。

## 1. 准备环境变量

复制模板：

```bash
cp .env.example .env
```

编辑 `.env` 并填写：

- `TELEGRAM_BOT_TOKEN`
- `AI_BASE_URL`
- `AI_API_KEY`
- （可选）`DS_MODEL`、`GEMINI_MODEL`、`LUNA_MODEL`：分别配置 `/ds`、`/gm`、`/ln` 使用的模型；未设置 `DS_MODEL` 时仍兼容旧的 `AI_MODEL`。
- （可选）`IMAGE_MODEL` — 图片生成模型名（默认 gpt-image-2）
- （可选）`IMAGE_EDIT_MODEL` — 图生图模型名（默认同 IMAGE_MODEL）

- （可选）`MEMORY_MAX_TURNS`

- （可选）`SUPER_ADMIN_ID`
- （可选）`MEMORY_DB_PATH`
- （可选）`ALLOWED_GROUP_IDS`
- （可选）`ALLOWED_CHAT_USERNAMES`
- （可选）`ALLOWED_TOPIC_IDS`

- （可选）`PIN_TARGET_CHAT_ID`
- （可选）`PIN_TARGET_TOPIC_ID`
- （可选）`PIN_TZ`
- （可选）`PIN_HOUR`
- （可选）`PIN_MINUTE`
- （可选）`DEFAULT_DAILY_PIN_TEXT`

## 2. 启动

```bash
docker compose up -d --build
```

查看日志：

```bash
docker compose logs -f group-ai-bot
```

## 3. 群里使用

- 单独发送 HEX 颜色代码（`#RGB`、`#RRGGBB` 或 `RRGGBB`，大小写均可），直接回复生成的 52×52 PNG 色块，不调用 AI；输入消息和色块回复按全局清理 TTL（当前 30 秒）一起删除。沿用现有群组/话题权限，普通文字和编辑消息不触发。
- `/ds`、`/gm` 或 `/ln` 后加问题，选择不同的对话模型；可省略 `/`。
- `img 你的描述词` 或 `/img 你的描述词`：用 `gpt-image-2` 生成图片
- 回复机器人文字消息可继续文本上下文（不用前缀）
- 回复机器人生成的图片并输入修改要求，会自动改图
- `edit 修改要求` 或 `/edit 修改要求`：修改被回复的图片；也支持上传图片并在 caption 写改图要求
- `/av 番号`（例如 `/av ABP-001`）：通过 R18.dev 查询封面；到全局清理 TTL 后删除命令与封面结果
- 回复一张图片后发送 `/av`，或发送图片时在 caption 写 `/av`：通过 AVScan 检索番号；到全局清理 TTL 后删除源图、命令与结果
- `/ip <IP>`：通过 [IPQuery（ipqry.com）](https://ipqry.com) 查询 IPv4 或 IPv6，按官网评分规则展示纯净度（满分 100）和等级，以及归属地、ASN、运营商、风险信号和 DNS 黑名单命中情况。
- `/price <模型ID>`（例如 `/price gpt-4.1` 或 `/price openai/gpt-4.1`）：通过 models.dev 查询美元／百万 tokens 价格，展示已收录的缓存价和上下文阶梯价；优先原厂渠道，歧义时提示指定渠道/模型ID。沿用 `MODELS_DEV_CACHE_TTL` 缓存（默认 3600 秒），命令和回复按全局 TTL 自动清理；缺失价格不补零。原 `/status` 命令已移除。
- `/new` 清空你在当前聊天的上下文记忆
- `/force_new` 清空本群所有 AI 对话记忆（仅超管）
- `/pin 内容` 更新目标话题的每日置顶内容并立即替换旧的受管置顶（仅超管）
- 回复一条带原生格式（粗体/斜体/链接/代码等）的消息再发 `/pin`，可保留该消息的 Telegram 格式并置顶；无参数 `/pin` 按已存储内容重发（含格式）
- 可用 `ALLOWED_TOPIC_IDS` 限制机器人可用的论坛话题。
- 可配置目标话题每日定时自动发送并置顶一条受管消息（默认北京时间 `00:01`）
- `/reset [厂商]` — 查最近一次额度重置；默认显示 Codex、Claude、Gemini / Antigravity。
- `/launch [厂商]` — 查最近一次模型发布；默认显示最近三批发布。
- 群聊记忆会记录本群最近聊天（默认 50 条，超出自动删旧留新）

## 4. 记忆持久化

- 默认使用 SQLite：`/data/memory.db`
- `docker compose` 已挂载持久卷，容器重启后记忆不丢

## 5. 安全建议

- 不要把 `.env` 提交到 git。
