# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |
| GET | /v1/bulletins/{issue_id} | 原期号首印的两个公告范围；`?edition=2` 查增刊 |
| GET | /v1/bulletins/{issue_id}/convention | 整期每张底单对应的两个范围；`?edition=` 选择版本 |
| GET | /v1/bulletins/{issue_id}/prints | 期号下的首印和增刊版本 |
| GET | /v1/count-sessions/{session_id} | 馆内共享的最近全缸底数 |

馆外查数公告的完整业务流程、字段和算法见 [馆外查数公告](BULLETIN.md)。计数与刊印也全部通过 `/v1/actions/{action}` 暴露，动作名包括
`start-aquarium-full-count`、`report-aquarium-tank-counts`、
`publish-aquarium-count-bulletin`、`get-bulletin-convention`、
`query-bulletin-announcement`、`reveal-bulletin-actual` 和
`publish-bulletin-supplement`，并提供若干语义别名。

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。
