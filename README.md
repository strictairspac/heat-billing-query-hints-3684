# 砂井供热·回单检索指引

楼栋供热账单坐席收到口语描述，常拿错时段或错要传感器日志。业务组用独立住户的已办结回单核对口语和所需凭据，再发布给坐席。

交接结果为带账期、所需原始日志和独立回单计数的当前检索提示。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
python3 -m app walkthrough
python3 -m unittest
```

逐步执行同一流程时，使用一个新的 SQLite 文件。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
```

正常样例首条结果为 `H-10`。异常样例结果为空或需澄清。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 夜班交班单

交班单按 `新版退回数/新版检索数 - 旧版退回数/旧版检索数` 签署唯一变化值，
用精确分数计算方向（不做固定小数位舍入）：上升查新版，持平或下降把唯一
复查名额留给旧版。签字单是不可变快照，同重试编号（Idempotency-Key）
重放读回签出时整张单；换号新单才纳入迟到/补回回执；退回回执按编号去重。

```sh
export CATALOG_DB=data/handover.sqlite3
python3 -m app handover-story          # 按 1601/1 对 1600/1 的时间线自检
python3 -m app handover-seed           # 只写入换版当天签字基线
python3 -m app handover-stats          # 查看当前变化值与方向
python3 -m app handover-receipts --version old
python3 -m app handover-sheet sheet.json --key shift-20261211-night
```

完整验收用例在 `tests/test_handover.py`（含四片区各六张并发开单的
p95 ≤ 60ms 校验）。HTTP 字段见 [HTTP 字段](docs/http.md)。

## 业务流程

- 按账期查现行坐席指引。
- 去除同户重复和未办结回单。
- 校对达到阈值的短语对应凭据。
- 审批有效账期短语，分歧短语继续留待人工。
- 坐席按发布版要求住户补充资料。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19919，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，同页列出上线与回滚规则。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  handover.py        夜班交班单：退回占比精确变化值、签出快照、回执去重与并发开单
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    hints.py         查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
examples/            正常查询、异常查询和上线操作 JSON
docs/                HTTP 合约和发布运行说明
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
