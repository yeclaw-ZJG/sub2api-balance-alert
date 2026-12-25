**源头中转 [yeclaw.cc](https://www.yeclaw.cc/?aff=NQ7VQ4Q8)**

# 上游余额监控与预警系统

**v0.2.32**　[下载独立 ZIP](https://github.com/yeclaw-ZJG/sub2api-balance-alert/releases/download/v0.2.32/sub2api-balance-alert-v0.2.32.zip) · [SHA-256](https://github.com/yeclaw-ZJG/sub2api-balance-alert/releases/download/v0.2.32/sub2api-balance-alert-v0.2.32.zip.sha256) · [发布记录](https://github.com/yeclaw-ZJG/sub2api-balance-alert/releases/tag/v0.2.32)

下载 ZIP 和同名校验文件，在两份文件所在的目录执行以下命令。后面的示例均从解压后的项目目录运行。

```sh
set -eu
sha256sum -c sub2api-balance-alert-v0.2.32.zip.sha256
unzip sub2api-balance-alert-v0.2.32.zip
cd sub2api-balance-alert-v0.2.32
sha256sum -c SHA256SUMS
```

核对官方 `GET /v1/usage` 的钱包、密钥额度和订阅响应。仅有速率窗口、无限订阅、过期密钥及缺少额度均不会误报为低余额。继续使用原状态文件和站点 ID，保留各通知渠道独立的提醒状态。

一个 Python 脚本监控多个 Sub2API 上游。按站点分别设置普通线和紧急线，支持邮件和钉钉机器人。恢复后重新布防，进程重启后仍记得已发过的提醒。

**只需 Python 3.10+ 标准库**，无需数据库账号，不修改 Sub2API。以 v0.2.32 的 `GET /v1/usage` 为对照。支持钱包余额、单个密钥额度和有明确余额的订阅，单位 USD。

## 先离线试跑

下载 [独立 ZIP 和校验值](https://github.com/yeclaw-ZJG/sub2api-balance-alert/releases)，解压进入目录。

```sh
sha256sum -c SHA256SUMS
python3 -m unittest -v
python3 balance.py config.example.json --demo
```

演示不联网、不发通知、不创建状态文件。样例中，第一个上游显示普通预警，第二个上游显示紧急预警。

## 接入自己的上游

复制 `config.example.json` 到仓库外的私有目录，改为自己的站点和通知配置。只需一个上游或一个渠道时可删除多余条目。文件只填写环境变量**名称**，值由运行环境或服务管理器注入。

| 字段 | 设置方法 |
| --- | --- |
| `id` | 稳定且唯一的英文编号。更换编号会建立独立通知状态 |
| `url` | 上游 HTTPS 站点根地址、带前缀的接口根目录、以 `/v1` 或 `/v1/usage` 结尾的完整路径。脚本禁止跳转 |
| `key_env` | 有权限查看该站点用量的 API Key 所在环境变量名。仅使用获授权的上游地址 |
| `source` | `wallet` 读取钱包，`quota` 读取密钥剩余额度，`subscription` 读取订阅剩余额度。来源改变会报告未知 |
| `warning` 和 `critical` | 以 USD 设置，普通线高于紧急线，两者都包含等号 |
| `demo_balance` | 只在离线演示时读取，正式检查忽略 |
| `interval_seconds` | 循环间隔，默认 300 秒，各站点逐个检查。可选范围 30 至 86400 秒 |

**通知渠道**可先留空数组 `[]`。钉钉使用自定义机器人文本消息，完整机器人地址存入 `url_env` 指定的变量。本版支持普通或关键词校验的机器人，关键词应出现在通知标题或正文，例如站点名称。需要额外加签的机器人请改用邮件或自有受信转发服务。邮件默认使用 SMTP 隐式 TLS，端口 465。使用 STARTTLS 时设置 `starttls` 为 `true`，通常配合端口 587。`to_env` 可对应逗号分隔的收件人列表。示例环境变量名见配置文件。

```sh
# 先只查询余额，不发送、不写状态
python3 balance.py ../private/balance.json

# 确认结果和接收方后启用正式通知
python3 balance.py ../private/balance.json --notify --state ../private/balances.sqlite3 --loop
```

省略 `--loop` 可单次执行，适合已有的任务调度。每个配置只运行一个实例，保留同一状态文件。请限制私有目录权限，标准输出包含站点代号、余额、状态和通知结果，不宜发布到公开页面。单次模式下退出码 0 表示检查和已启用的通知均成功，非 0 表示配置、查询或通知失败。

## 提醒规则

- 余额首次小于或等于普通线时提醒一次，继续下降到紧急线时再提醒。一次跌破两条线只发紧急通知。
- 从紧急回升到普通区间时静默，再次跌至紧急线会重新提醒。超过普通线后发恢复通知，下一次下降可重新触发。
- API 失效、币种不符、网络错误、无有限额度或来源变化都记为未知。不会把错误当成零余额或恢复。
- 每个站点、来源和接收渠道独立记账。发送失败的渠道会在下一次检查时按当前余额重试。发送成功到本地落盘之间若进程被终止，可能重复收到一次。

## 验证与停用

21 项离线测试覆盖响应解析、边界、跨级、恢复、重启、渠道失败重试、SMTP 和机器人回执。另以官方 v0.2.32 的用量处理函数生成 9 种合成响应，并通过本地 HTTPS 校验余额读取。测试使用模拟发送器，未访问真实上游或给真实收件人发信。接入后可先用私有测试渠道确认收到提醒。停止进程即可停用，保留状态文件可避免下次重复告警。详见 [来源和许可](NOTICE.md)。
