# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| GET | /v1/handover/stats | 两版检索数、退回数与精确变化值 |
| GET | /v1/handover/receipts | version（old/new 或 旧版/新版）、limit；单查某版退回回执 |
| GET | /v1/handover/sheets | sheet_id 或 key（重试编号），缺省列出本账号交班单 |
| POST | /v1/handover/retrievals | `{"events":[{"id","version","district"?}]}` 批量登记检索指引 |
| POST | /v1/handover/receipts | `{"receipt_id","version","search_id"?,"district"?,"note"?}` 退回回执，按编号去重 |
| POST | /v1/handover/sheets | `{"district"?}` 或显式 `{"versions":{"old":{searches,returns},"new":{...}}}`，需 Idempotency-Key |
| POST | /v1/handover | 与 `/v1/handover/sheets` 等价的通用变更命令，走同一套重试编号 |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 夜班交班单

交班单比较新旧两版检索指引的退回占比，只签一个变化值：

```text
change = new.returns / new.searches - old.returns / old.searches
```

计算使用精确有理数（`fractions.Fraction`）后再输出浮点，不做固定小数位舍入，
因此 `1/1600 - 1/1601 = 1/2561600 ≈ 3.9038101186758275e-07` 不会被
六位小数舍入成“两版持平”。响应同时给出 `change_exact`（分子/分母）和
`change`（浮点，非零差值相对误差远小于百万分之一；确实持平时为整数 `0`）。
`direction` 为 `up`/`down`/`flat`：上升时 `decision=review_new`（复查新版）；
持平或下降时 `decision=review_old`（唯一复查名额留给旧版）。

每张交班单是签出时刻的不可变快照，完整保存在 `handover_sheets.snapshot`
与幂等请求响应中。回传断线后用**同一 Idempotency-Key、同一请求体**重试，
读回签出时的整张单（含当时两版计数与变化值），即使此后又有迟到回执；
换一个新键开单才按最新的检索与退回记录重新计算。退回回执按
`receipt_id` 主键去重，同一张回执重送只计一次（再次提交返回
`recorded=false`）。四个片区并发各开六张时，开单为短小的 SQLite
聚合加快照写入，第 95 百分位用时远低于 60 毫秒。

本地可用 `python3 -m app --db data/handover.sqlite3 handover-story`
在一个新库上按题面时间线演练并自检（签字单 1601/1 对 1600/1、
旧版补回、同号重试快照、新版迟到与回执重送），输出 `passed` 与逐项检查。


## 变更发布

导入采用按记录单调递增的序列号。同序列重放只允许内容完全相同。撤回使用 withdrawn=true。
把一页的 ceiling 和返回的 after 带到下一页，可以稳定遍历一次相同的草稿输入区间。

线上返回 generation、revision 和 snapshot，可复核实际使用的发布、策略和文档快照。
预览在同一事务上读取草稿输入和策略。发布可以比较 expected_high_water、expected_checksum 或 expected_preview_checksum。
同时指定 examples 和 require_match=true 时，发布要求每条业务样例命中预期首条结果。
发生写竞争时，先读当前发布，再由操作人决定是否重新提交。

回滚使用目标历史版本的成员范围，在里面使用现行记录和现行策略。已撤回的数据继续保持撤回。

可观察查询把命中结果挂到当时的 generation。回执只接受实际曝光的条目及同一身份，重复事件计一次。

如果导入草稿或回滚后的在线成员范围与输入不一致，业务操作返回版本冲突。发布员明确发布后，业务操作才会继续。
