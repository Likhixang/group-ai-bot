# IPCheck 离线响应夹具

`ipbot.json`、`ipx.json` 原样来自此前 Egern IPCheck 对 `8.8.8.8` 的真实响应，原始只读采集目录为 `/home/li_khixang/.hermes/cache/scratch/ipcheck-live-2meyiguk/`。响应内记录的采集时间为 2026-12-10。

对应接口：

- ipbot.net: `https://api.ipbot.net/api/ip/health?ip=8.8.8.8`，`score=100`
- ipx.al: `https://ipx.al/8.8.8.8/json`，`health.score=55`

测试只回放这些文件，**不是当前联网验证**。两源有效评分为 100 和 55，四舍五入后的参考均分为 78。测试中按需构造的畸形数据及 HTTP 错误均为合成测试输入，不冒充真实响应。
