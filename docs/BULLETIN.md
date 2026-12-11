# 馆外查数公告与刊印约定

本功能在既有 SQLite 服务上增加两条共享同一份底数的链路：

1. 馆员完成一次全馆点数后，巡查只提交重新数过的缸；未提交的缸沿用最近一次数，显式 `0` 才记零。
2. 一个期号列出全部候选底单。两家展厅分别提交自己的缸组和两端最大差，服务为每张底单计算一对整数范围，并保证试印任一张底单时，这对范围仍能兼容至少两种保留池尾数。

所有状态都在同一个 SQLite 数据库中；使用既有 `snapshot` 命令复制数据库后，在另一台机器上用同一套服务打开快照即可继续查底数和办刊。

## 馆员点数

### 先点全馆

动作：`start-aquarium-full-count`（别名 `begin-aquarium-full-count`、`count-aquarium-full-hall`）

```json
{
  "session_id": "round-2026-W50",
  "tanks": ["east", "west", "reserve"],
  "counts": {"east": 2, "west": 5, "reserve": 1},
  "counted_at": 1796958000
}
```

`tanks` 必须与 `counts` 的键完全覆盖。计数必须是普通非负整数；JSON 的 `true`/`false` 不会被当作 `1`/`0`。

同一 `session_id` 用相同全馆底数重试时返回已有会话，不覆盖不同底数。未提供 `session_id` 时使用默认会话。

### 巡查只报重新数过的缸

动作：`report-aquarium-tank-counts`（别名 `record-aquarium-patrol-counts`、`report-aquarium-tank-counts`、`submit-aquarium-tank-counts`）

```json
{
  "session_id": "round-2026-W50",
  "counts": {"west": 6}
}
```

合并规则固定为：

```text
merged = last_known_counts; merged.update(reported_counts)
```

因此：

- 东缸曾为 `2`，随后三次只报其他缸，东缸仍为 `2`；
- 报告 `{"east": 0}` 才把东缸记为零；
- 未知缸、负数、布尔值和非法 revision 都会使整个动作回滚，不修改底数。

也接受单数形式 `{"tank": "east", "count": 0}` 和 `counts` 行列表。

查询当前底数：

- 动作：`get-aquarium-count-baseline` / `inspect-aquarium-count-baseline`
- HTTP：`GET /v1/count-sessions/{session_id}`
- 列表：`list-aquarium-count-sessions` 或 `GET /v1/count-sessions?limit=25`

返回的 `counts` 是完整合并底数，`retained_tanks` 列出本次没有重新报告的缸，`zero_reported_tanks` 列出本次显式报零的缸。

## 期号与底单

创建并首印一期使用 `publish-aquarium-count-bulletin`（也可用 `prepare-bulletin-issue`、`create-bulletin-issue`、`publish-bulletin-convention`、`publish-bulletin-first-print` 等别名）。

```json
{
  "issue_id": "2026-W50",
  "session_id": "round-2026-W50",
  "tanks": ["east", "west", "reserve"],
  "reserve_tank": "reserve",
  "sheets": [
    {"sheet_id": "s1", "counts": {"east": 2, "west": 5, "reserve": 1}},
    {"sheet_id": "s2", "counts": {"east": 2, "west": 6, "reserve": 2}},
    {"sheet_id": "s3", "counts": {"east": 3, "west": 5, "reserve": 2}},
    {"sheet_id": "s4", "counts": {"east": 3, "west": 6, "reserve": 1}}
  ],
  "halls": [
    {"hall_id": "east-hall", "tanks": ["east"], "max_gap": 1},
    {"hall_id": "west-hall", "tanks": ["west"], "max_gap": 1}
  ]
}
```

字段含义：

- `issue_id` / `period_id` / `period`：全期共用期号；首印和增刊都挂在同一期号下。
- `sheets`：全部可能底单，每张必须写全所有缸的尾数；`sheet_id` 唯一。
- `halls`：必须恰好两家展厅；每家给出 `tanks` 缸组和 `max_gap`，即公告区间两端最大差 `high-low`。也接受 `max_difference`、`tolerance`、`allowance`、`max_span` 等别名。
- `reserve_tank` / `reserve_tanks`：保留池，不允许出现在任何展厅缸组中。未显式指定时，服务识别 ID 中含 `reserve`、`保留` 等字样的缸，或取未被展厅组覆盖的缸。
- `session_id`：可选。给出时，当前点数必须与某一张底单完全一致；该底单被冻结为本期实际点数，但公开公告响应不返回 `sheet_id` 或保留池尾数。也可用 `actual_sheet_id` 直接指定，或之后调用 `reveal-bulletin-actual`。

## 刊印约定与选择规则

服务对每张底单的每个展厅总和枚举有用整数区间：区间必须包含该底单的缸组总和，且 `high-low <= max_gap`。对某张底单试印时，把两张区间放到全部候选底单上过滤；若仍能解释出至少两个不同的保留池尾数，这对范围才合格。

每家展厅关注自己在整期所有底单中遇到的最宽区间：

```text
margin_h = max over sheets (high_{h,sheet} - low_{h,sheet})
```

服务在所有合格刊法中选择按展厅顺序字典序优先的 Pareto 最优方案：先最小化第一家展厅的最大跨度，再在该约束下最小化第二家。选中的方案不可能被另一种合格刊法在不增加任一家最大跨度的情况下让其中一家更小。响应的 `selection.priority_frontier` 同时给出交换两家优先级后的另一个 Pareto 角点，便于核查取舍。

上述四张底单、两家都允许差一尾时，默认按 `east-hall` 优先，得到：

| 底单 | 东厅范围 | 西厅范围 |
| --- | --- | --- |
| s1 `(2,5,1)` | `[2,2]` | `[5,6]` |
| s2 `(2,6,2)` | `[2,2]` | `[5,6]` |
| s3 `(3,5,2)` | `[3,3]` | `[5,6]` |
| s4 `(3,6,1)` | `[3,3]` | `[5,6]` |

若实际底数是 s1，则公告只登东厅 `[2,2]` 与西厅 `[5,6]`：东厅拿到确数时，西厅承担一尾排班余量；交换优先级时则可改为东厅 `[2,3]`、西厅确数。服务选择哪一种合格 Pareto 刊法都满足题目约束。

若任意一张底单找不到合格范围，整个期号返回 `422 bulletin_unprintable`，不写入期号或刊印记录。

### 查询约定和公告

- 整期约定（每张底单对应的两个范围）：
  - `POST /v1/actions/get-bulletin-convention`，体为 `{"issue_id": "2026-W50"}`
  - HTTP：`GET /v1/bulletins/2026-W50/convention`
- 公开公告（只含期号、版本和两个范围）：
  - `POST /v1/actions/query-bulletin-announcement`
  - HTTP：`GET /v1/bulletins/2026-W50`
  - 别名路径：`GET /v1/announcements/2026-W50`

公告响应形态严格为：

```json
{
  "issue_id": "2026-W50",
  "edition": 1,
  "ranges": [
    {"hall_id": "east-hall", "low": 2, "high": 2},
    {"hall_id": "west-hall", "low": 5, "high": 6}
  ]
}
```

未链接实际底单时查询公告返回 `409 bulletin_actual_not_revealed`；可先发布带 `session_id` 的首印，或调用 `reveal-bulletin-actual`。

## 晚到换组与增刊

首印后收到新的展厅缸组和宽限时，调用：

- 动作：`publish-bulletin-supplement`（别名 `publish-bulletin-addendum`、`issue-bulletin-supplement`）
- HTTP 约定：`GET /v1/bulletins/{issue_id}/supplement/convention?edition=2`
- HTTP 公告：`GET /v1/bulletins/{issue_id}?edition=2`

请求只需要 `issue_id` 和新的 `halls`；期号的缸列表、保留池和全套底单必须与首印完全相同。服务在新范围自身满足宽限和 Pareto 条件之外，还会用首印对应底单的旧两组范围共同过滤候选底单；首印与增刊四张范围放在一起时，每张底单都必须仍对应至少两种保留池尾数。

- 全套底单都可续刊：写入 `edition=2` 的增刊约定。
- 任一张底单无法满足联合隐私或 Pareto 条件：返回 `422 supplement_unprintable`，不写增刊；首印和原期号查询不受影响。
- 同一笔刊印用相同业务载荷或相同 `print_id` 重试，返回已有版本，不新增期次或版本。标准 `Idempotency-Key` 对这些写动作同样生效。
- 不带 `edition` 查询原期号时永远返回首印当时冻结的两个范围；查增刊必须显式 `edition=2` 或使用 `supplement=true`。

## 性能与持久化

三张缸、四张底单的示例在本机连续执行 100 次公告查询，应用分发路径的第 95 百分位约为数毫秒；直接 HTTP GET 的 P95 通常低于 2 毫秒，均显著低于 150 毫秒上限。刊印约定在发布时一次计算并序列化存储，查询只读取已提交版本。

新表为 `aquarium_count_sessions`、`aquarium_count_events`、`bulletin_issues`、`bulletin_prints`，均由 `service.domain.workflow.configure` 自动创建。备份和跨机器迁移仍使用：

```sh
python3 -m service --db state/aquarium.sqlite3 snapshot state/aquarium-archive.sqlite3
python3 -m service inspect-snapshot state/aquarium-archive.sqlite3
python3 -m service --db state/aquarium-archive.sqlite3 actions
```
