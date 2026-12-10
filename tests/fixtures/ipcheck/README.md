# IPCheck 离线响应夹具

所有 JSON 夹具均为原样真实响应，不是合成数据：

- `ipbot.json`：此前 Egern IPCheck 对 `8.8.8.8` 的真实响应，原始只读采集目录为 `/home/li_khixang/.hermes/cache/scratch/ipcheck-live-2meyiguk/`，响应内采集日期为 2026-12-10。接口：`https://api.ipbot.net/api/ip/health?ip=8.8.8.8`，`score=100`。
- `ipok.json`：原样复制自 `/home/li_khixang/.hermes/cache/scratch/ipok-live-70e5buxs/ipok.json`。接口：`https://ipok.io/api/ip?ip=8.8.8.8`，`fetchedAt=2026-12-10T04:11:34.793Z`，`risk=11`，`riskAssessment.scoreAvailable=true`，纯净度转换为 `100 - 11 = 89`。
- `ipok-ipv6.json`：同目录 IPv6 真实抓包。接口：`https://ipok.io/api/ip?ip=2606%3A4700%3A4700%3A%3A1111`，`fetchedAt=2026-12-10T04:11:38.724Z`。虽然 `risk=10`，但 `riskAssessment.scoreAvailable=false`，因此无评分、不参与均分。

IPOK 官方开发文档：<https://ipok.io/developers>。报告按官方要求附 <https://ipok.io> 来源链接。

测试只离线回放这些文件，**不是当前联网验证**。IPv4 两源评分为 100 和 89，四舍五入后的参考均分为 95。IPOK 风险值越高越差，只有可用标记严格为 `true` 且风险值在 0–100 范围内有效时才转换评分；缺失或不可用不补分。响应中的服务/场景提示不作为实时解锁检测展示。

测试中对夹具的字段变更、边界/畸形数据及 HTTP 错误均为明确的合成契约输入，不冒充真实响应。
