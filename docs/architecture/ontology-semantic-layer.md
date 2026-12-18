# 业务本体语义层（事件响应环 + 经验传承环）

状态：已落地（2026-12-17）

## 唯一事实源边界

| 数据 | 唯一事实源 | 说明 |
|---|---|---|
| 业务运行事实（事件、任务、审批、证据、知识命中、经验、审计、调用记录） | PostgreSQL | 既有的单一事实源 |
| 运营口径 / 阈值（容量、振动阈值、紧急优先级） | `ontology/definitions.yaml` | 运行时 `_ZONES` 容量、`adapters` 信号 payload、告警规则、`is_critical` 都从它读取；代码里不再硬编码阈值字面量 |
| 概念 / 关系 / 枚举与版本 | `ontology/scenic.yaml` + `ontology/CHANGELOG.yaml` + `ontology/versions/scenic-*.yaml` | 版本号遵循语义化版本；模型变更必须 bump 版本并登记变更记录，基线快照用于兼容检查 |
| 对象→表映射声明 | `ontology/mapping.yaml` | 由 `mapping.py` 与本体的类/属性/槽校验，并在集成测试/CLI 中对照数据库 schema 做表列对账 |
| 派生投影（可全量重建，不是事实源） | — | Oxigraph RDF 图、事件关系子图、向量索引、SSE/页面投影 |
| 不变量审计规则 | `ontology/queries/invariants/*.rq` | 对派生图执行；SHACL 形状由 `scenic.yaml` 动态生成 |

## 定位

- **PostgreSQL 是唯一业务事实源。**
- `ontology/scenic.yaml`（LinkML 风格 YAML）是**概念模型**的唯一事实源：对象、关系、枚举、owner、源表。
- RDF 图（Oxigraph）是**派生只读投影**：可从 PostgreSQL 随时全量重建，就像向量索引一样。
- 本体层不写业务状态；所有写入仍走既有命令与门禁。

## 目录

| 路径 | 内容 |
|---|---|
| `ontology/scenic.yaml` | 业务本体（26 个类、49 个关系、16 个枚举）+ 版本号 |
| `ontology/CHANGELOG.yaml` | 本体版本变更记录 |
| `ontology/versions/scenic-<version>.yaml` | 已发布版本的基线快照（兼容性检查依据） |
| `ontology/mapping.yaml` | 对象到 PostgreSQL 表的声明式映射（可执行对账） |
| `ontology/actions.yaml` | 业务动作规格：目标类、允许角色、有序前置条件、效果 |
| `ontology/labels.yaml` | 业务展示词典：角色/规则/工具/区域/字段/动态的中文名称与枚举覆盖 |
| `ontology/queries/invariants/*.rq` | SPARQL 不变量审计查询（7 条） |
| `src/memory_palace/ontology/schema.py` | 本体加载 / 概念检索 / 版本元数据 / 结构校验 |
| `src/memory_palace/ontology/actions.py` | 动作规格加载 / 校验 / 声明式前置条件求值 |
| `src/memory_palace/ontology/presentation.py` | 展示层：内部代码 → 业务中文标签、字段值/时间格式化 |
| `src/memory_palace/ontology/query_ir.py` | 受本体约束的查询 IR：可查询目录、枚举/字段/算子校验 |
| `src/memory_palace/ontology/query_compiler.py` | IR → 白名单标识符 + 参数化只读 SQL（强制场地隔离、上限 50） |
| `src/memory_palace/ontology/nl_query.py` | 开放域问答：LLM 解析为 IR → 校验 → 确定性执行；拒绝 SQL 生成 |
| `src/memory_palace/ontology/exporter.py` | 运行事实 → Turtle 图（含实例键、版本元数据、结构化三元组） |
| `src/memory_palace/ontology/store.py` | Oxigraph HTTP store 与进程内 pyoxigraph store |
| `src/memory_palace/ontology/integrity.py` | 不变量审计执行与摘要（含 SHACL 段） |
| `src/memory_palace/ontology/shapes.py` | 从 `scenic.yaml` 生成 SHACL 形状（不手写第二份真相源） |
| `src/memory_palace/ontology/shacl.py` | pySHACL 校验导出图并输出结构化违规 |
| `src/memory_palace/ontology/mapping.py` | `mapping.yaml` 静态校验 + 数据库表列对账 |
| `src/memory_palace/ontology/governance.py` | 版本号/changelog/基线兼容检查 |
| `src/memory_palace/ontology/graph.py` | 事件证据链关系图（BFS 子图） |
| `src/memory_palace/ontology/mcp_server.py` | 只读 MCP server |
| `scripts/export_ontology.py` | CLI：导出 Turtle / 装载 Oxigraph / 审计 / 导出 SHACL 形状 |
| `scripts/ontology_mcp_server.py` | MCP server 启动入口 |

## 启动 Oxigraph（可选 profile）

```bash
docker compose -f deploy/docker-compose.yml --profile ontology up -d oxigraph
# 默认监听 127.0.0.1:7878（OXIGRAPH_PORT 可改）
# 在应用容器环境里配置 OXIGRAPH_URL=http://oxigraph:7878/store
```

## CLI

```bash
# 仅导出 + 进程内审计（SQLite 或 PostgreSQL 均可）
python scripts/export_ontology.py --sqlite data/memory_palace.db \
  --ttl-out artifacts/ontology/scenic.ttl \
  --report-out artifacts/ontology/audit-report.json \
  --shapes-out artifacts/ontology/shacl-shapes.ttl

# 导出并写入 Oxigraph，再在 Oxigraph 上跑 SPARQL 审计
python scripts/export_ontology.py --venue venue-hq \
  --oxigraph-url http://127.0.0.1:7878/store
```

## API（只读，需认证）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/ontology/meta` | 本体版本、更新时间、类/关系/枚举与口径数量 |
| GET | `/api/v1/ontology/concepts?q=` | 概念（类 / 枚举）列表或搜索（响应含 `ontology_version`） |
| GET | `/api/v1/ontology/concepts/{name}` | 概念详情：属性、出/入关系、owner、源表 |
| GET | `/api/v1/ontology/definitions?rule_code=&status=` | 运营口径 / 定义列表 |
| GET | `/api/v1/ontology/definitions/{id}` | 单条口径（含 owner/version/effective_from） |
| GET | `/api/v1/ontology/actions` | 动作规格列表（目标类、角色、前/后置数量） |
| GET | `/api/v1/ontology/actions/{id}` | 单个动作规格（角色、有序前置条件、效果） |
| GET | `/api/v1/ontology/incidents/{incident_id}/graph` | 事件证据链关系图（按当前场地隔离） |
| GET | `/api/v1/ontology/audit` | 当前场地的 SPARQL 不变量 + SHACL 审计报告（admin / manager） |
| POST | `/api/v1/ontology/ask` | 本体问答（概念/口径/当前状态，带 grounding） |

## SHACL 形式化约束

- 形状由 `ontology/scenic.yaml` **动态生成**（`shapes.py`）：每个类一个 `sh:NodeShape`；
  属性校验 datatype / 枚举闭集 `sh:in` / `key` 属性 `minCount 1`；关系校验目标类 `sh:class`。
- 同一份约束有两个执行引擎（`shacl.py`）：
  - `validate_store`（运行时默认）：将形状子集翻译为按类 SPARQL 查询，直接在已加载的
    SPARQL store 上执行；实测 venue-hq 约 3 万实例 / 35MB 图上审计由 ~38s 降到 ~3s，
    避免阻塞单 worker API。
  - `validate_turtle`（pySHACL 规范实现）：对导出 Turtle 做完整 SHACL 校验，用于离线校验与
    引擎一致性测试（`test_sparql_store_validation_matches_pyshacl` 断言两引擎违规集合一致）。
- 审计报告新增 `shacl` 段（`/api/v1/ontology/audit`、`audit_database`、`audit_oxigraph`、CLI、MCP `audit_ontology`）；
  SHACL 违例会令报告 `ok=false`，CLI `--fail-on-violations` 同时检查不变量与 SHACL。
- 实例导出自动写入 `key` 属性三元组（如 `mp:incident_id "inc-..."`）；知识命中仅当
  `source_type = SOP` 时才建立 `hitReferencesSOP` 关系；本体时间属性为 epoch `decimal`，
  PostgreSQL `TIMESTAMP`（如 `sop_documents.created_at`）在导出时归一为 epoch 秒 `decimal`。
- 依赖：`pyshacl==0.40.2`、`rdflib==7.6.0`（`requirements-ontology.txt` 固定版本，不改动 `requirements.lock`）。

## 映射对账

- `validate_mapping()`：每个本体类必须有映射；映射字段键必须是类属性；关系名必须是本体 slot，
  且箭头目标类存在。
- `validate_mapping_against_database()`：对表型 `source` 校验源表与字段列存在、关系描述中的
  `table.column` / 列引用存在（SQLite 用 `sqlite_master`/`PRAGMA`，PostgreSQL 用 `information_schema`）。
- 覆盖在 `tests/unit/test_ontology_mapping.py`、`tests/integration/test_ontology_mapping_db.py`。

## 本体版本治理

- `ontology/scenic.yaml` 声明 `version`（semver）与 `updated_at`；`ontology/CHANGELOG.yaml` 记录每个版本。
- `ontology/versions/scenic-<version>.yaml` 保存已发布版本基线。
- `governance.validate_governance()` 在测试中执行：
  - 新增类/属性/关系/枚举值 → 至少 MINOR；删除或 range/key/multivalued 变化 → MAJOR；
  - 同版本号下修改模型 → 报错（必须 bump 版本）；
  - 当前版本必须在 CHANGELOG 有条目，基线文件版本与文件名一致。
- 版本号暴露：导出图元数据、`/api/v1/ontology/meta`、`/concepts` 响应、审计报告、
  MCP `get_ontology_meta`、问答 `grounding.ontology_version`。

## 不变量审计（SPARQL）

| id | 检查 |
|---|---|
| `closed_without_resolution` | CLOSED 事件必须有 `resolved_at` |
| `resolved_with_unfinished_task` | RESOLVED / CLOSED 事件不允许存在非 DONE 任务 |
| `adopt_without_grounded` | ADOPT 决定必须绑定 GROUNDED 建议 |
| `grounded_without_citation` | GROUNDED 建议至少一条引用 |
| `triaged_without_evidence` | 越过 DETECTED 必须有现场证据 |
| `triaged_without_knowledge` | 越过 DETECTED 必须有知识命中 |
| `resolved_with_unexecuted_approval` | 解除/关闭时已批准审批必须 SUCCEEDED |

## MCP server（只读）

```bash
python scripts/ontology_mcp_server.py
```

环境变量：`OXIGRAPH_URL`（默认 `http://localhost:7878/store`）、`MEMORY_PALACE_BASE_URL`、
`MEMORY_PALACE_API_KEY`（可选，事件关系图接口的备用通道）。

工具：`search_concept`、`get_concept`、`get_neighbors`、`get_ontology_meta`、
`list_actions`、`get_action`、`list_definitions`、`get_definition`、`run_sparql`（只读校验）、
`get_incident_graph`（优先直接查 Oxigraph 子图，失败回退 API）、`audit_ontology`（不变量 + SHACL）。
MCP 不持有数据库凭据，不写业务状态。

### 接入 ZCode

在 `~/.zcode/cli/config.json` 的 `mcp.servers` 增加（用户级配置，已在 2026-12-17 配置）：

```json
"ontology": {
  "command": "D:\\Documents\\memory-palace-os\\.venv\\Scripts\\python.exe",
  "args": ["D:\\Documents\\memory-palace-os\\scripts\\ontology_mcp_server.py"],
  "env": {
    "OXIGRAPH_URL": "http://127.0.0.1:7878/store",
    "MEMORY_PALACE_BASE_URL": "http://127.0.0.1:8090",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1"
  }
}
```

配置后重启 ZCode（或重载 MCP），出现 `mcp__ontology__*` 工具即接入完成
（`search_concept` / `get_concept` / `get_neighbors` / `run_sparql` /
`get_incident_graph` / `audit_ontology`）。

### 本机已启动的 Oxigraph 容器

`mp-oxigraph`（`ghcr.io/oxigraph/oxigraph:latest`，`127.0.0.1:7878`，数据卷 `mp_oxigraph_data`，
已加入 `memory-palace-scenic_data-plane` 网络，`--restart unless-stopped`）。

Docker 重启后若容器不存在可重建：

```bash
docker run -d --name mp-oxigraph --restart unless-stopped \
  -p 127.0.0.1:7878:7878 -v mp_oxigraph_data:/data \
  ghcr.io/oxigraph/oxigraph:latest serve --location /data --bind 0.0.0.0:7878
docker network connect memory-palace-scenic_data-plane mp-oxigraph
```

刷新图数据：用带 `DATABASE_URL`/`PGPASSWORD` 环境的一次性容器运行
`python scripts/export_ontology.py --venue venue-hq --oxigraph-url http://mp-oxigraph:7878/store`
（见 CLI 用法；不要从宿主机直接暴露数据库端口）。

## 口径 / 定义注册表

- `ontology/definitions.yaml` 记录运营口径：编号、业务定义、当前值、单位、rule_code、owner、status（DRAFT/PUBLISHED/DEPRECATED）、version、effective_from、change_note。
- 当前 6 条：东门集散区 1200 人、观光车场站 180 人、山地游线 650 人、镜湖游览区 900 人、观光车振动阈值 6.0 mm/s、紧急处置优先级 P0,P1。
- 运行时只引用 PUBLISHED 定义：`EAST_GATE_CAPACITY` 判定读取 `DEF-ZONE-CAPACITY-EAST-GATE` 的 value；告警 `details_json` 记录 definition_id / definition_version / definition_name。
- 本体里新增 `Definition` 类与 `governedBy` 关系（SituationAlert → Definition）；API：`GET /api/v1/ontology/definitions?rule_code=&status=`、`GET /api/v1/ontology/definitions/{id}`；MCP：`list_definitions`、`get_definition`。
- 一致性校验：`tests/unit/test_ontology_definitions.py` 断言注册表数值与 `_ZONES` / `adapters` 常量一致，防止口径漂移。

## 确认时重核与 as_of

- 建议采纳（ADOPT）：`scenic/advice_freshness.py` 比较 advice run 的 `request_json` 快照与当前事实（优先级、现场证据集合、知识命中集合）；不一致时 ADOPT 被拒（需重新生成建议），IGNORE / PROCEED_WITHOUT_WAITING 仍允许。决定活动 payload 写入 `facts_as_of`（证据/命中最新时间）与 `facts_stale`。
- 审批批准：`core/approval_freshness.py` 在 `POST /admin/approvals/{id}/approve` 前重核 `evidence_snapshot.task` 与当前任务行（任务是否存在、event/venue 是否一致、状态是否变化）；不一致返回 409 `APPROVAL_SNAPSHOT_STALE`，要求重新发起审批。审批证据快照新增 `as_of` 字段。

## 本体问答（Ontology Q&A）

`src/memory_palace/ontology/qa.py` 提供带依据的问答：概念来自 `ontology/scenic.yaml`，口径来自
`ontology/definitions.yaml`，当前状态来自 PostgreSQL。返回结构包含 `answer`、`kind`、
`grounding`（concepts / definitions 版本 / tables / as_of）与 `data`。

支持的问题类型（示例）：

| 类型 | 示例 | 依据 |
|---|---|---|
| 概念 / 枚举 | 什么是态势告警？运营事件七态是什么？ | scenic.yaml 类/枚举定义 |
| 口径 / 阈值 | 东门容量阈值是多少？ | definitions.yaml 已发布定义 + 版本 |
| 事件列表 | 现在有哪些未关闭的事件？ | scenic_incidents（lifecycle != CLOSED） |
| 告警 / 审批 / 任务 / 缺口 / SOP | 有哪些待审批？还有哪些任务没完成？ | 对应事实表 |
| 事件进展 | 雨后观光车异常事件进展如何？ | 事件 + 证据/命中/任务/审批/最近活动 |
| 区域客流 | 东门现在多少人？是否超过阈值？ | 最新 CROWD 信号 × 容量定义 |
| 动作前置条件 | 关闭事件需要什么条件？ | `ontology/actions.yaml` 的角色/前置条件/效果 |
| 最紧要事项 | 现在最紧急要处理什么？ | 实时 PostgreSQL 汇总（未恢复告警/未转事件/阻塞审批/待研判/被阻塞任务），业务中文 2–3 句 |
| 开放域查询（受本体约束） | P1 且未关闭的事件有几条？被阻塞的任务有哪些？ | 模板未命中 → LLM 解析为查询 IR → 本体/mapping 校验 → 参数化 SQL |

### 开放域问答（NL → 受本体约束查询 IR）

- 模板优先：概念/口径/动作与常规状态列表（例如“现在有哪些未关闭的事件？”）仍走确定性模板，
  不调用模型；当问题携带模板不支持的过滤线索（优先级 P0–P4、阻塞、执行成功/失败、巡检发现、
  模型调用、经验卡、分组/排序/时间窗口等）时，列表模板主动让位给开放域查询。
- `query_ir.py` 从 `scenic.yaml` + `mapping.yaml` 生成**可查询目录**（仅表型 source 且字段为简单列，
  `Definition` / `Zone` 不可查询），严格校验 class、field、op、枚举值、limit（1–50）与 time_window。
- `query_compiler.py` 只拼接白名单表/列标识符，所有值绑定为参数（`contains` 转义 `%/_`），
  无条件注入 `venue_id`（`venues` 表用 `id`），只读、无 JOIN、无写操作；超限 limit 自动截断为 50。
- `nl_query.py` 让 LLM 只输出查询 IR JSON（禁止 SQL）；模型输出 `unsupported`、非法字段/类/枚举、
  注入尝试都只会返回 `None` 回退（不执行任何 SQL），API/skill 给出能力提示或交给 Router。
- 接入：`Orchestrator._route` 阶段 -1 传入 `container.llm_client`；`POST /api/v1/ontology/ask`
  取 `app.state.container.llm_client` / `app.state.llm_client`；`ontology_qa` skill 使用
  `context["_llm_client"]` 或默认 LLM 客户端。返回结果 `kind="query"`，`grounding.query_ir`
  记录规范化后的 IR，`grounding.ontology_version` 记录本体版本。
- 测试：`test_ontology_query_ir.py`（校验/参数化/转义/时间窗）、`test_ontology_nl_query.py`
  （fake LLM：计数/列表/模板优先/非法与注入拒绝/跨场地隔离）。

### 业务中文展示层（面向员工/管理者的回答）

- `ontology/labels.yaml` 维护内部代码 → 业务中文名：角色（manager→值班经理）、规则码
  （VEHICLE_12_RIGHT_REAR_WHEEL→12 号观光车右后轮异常）、审批工具（record_manager_decision→
  车辆处置决策审批）、区域、字段名、动态类型；枚举中文名默认取 `scenic.yaml` 的
  `permissible_values` label，`enum_overrides` 可把过长标签口语化（如 BLOCKED→被阻塞）。
- `presentation.py` 提供 `enum_label` / `priority_label` / `lifecycle_label` /
  `role_label` / `tool_label` / `rule_label` / `zone_label` / `field_label` /
  `activity_label` 等函数；问答、动作前置条件回答、开放域查询列表统一用它生成中文，
  **回答正文不暴露内部代码、系统 ID、表字段名**（grounding/data 仍保留规范代码便于审计）。
- 新增“最紧要事项”专用问答（`answer_priority_status`）：命中“最紧急/最紧要/优先处理/先做什么”等
  问题时，直接读取 PostgreSQL 实时事实，用 2–3 句业务中文给出结论（先说不恢复的活跃告警与未转事件
  数量，再说阻塞派单的待审批数，最后带一句待研判/被阻塞存量），不输出任何 ID 或英文代码。
- 开放域查询回答同步改造：筛选条件与列表值用中文标签（如“优先级为高”“阶段不是已关闭”），
  默认隐藏 `*_id`/业务编号等内部字段，文本最多展示前 5 条（完整结果仍在 `data.rows`）。
- 测试：`tests/unit/test_ontology_presentation.py`、`test_ontology_qa.py` 的
  `test_ontology_qa_priority_answer_is_concise_and_business_friendly`。

**接入点**：

1. `Orchestrator._route` 阶段 -1：先调用 `answer_ontology_question`；命中则直接返回
   `intent=ontology_query` 的带依据答案（确定性、零 LLM 猜测），未命中再走 ContextTrigger/Router。
2. Router prompt 增加 `ontology_query` 意图 → 映射到 `ontology_qa` 技能
   （`src/memory_palace/skills/ontology_qa/`），作为 LLM 路由的备用入口。
3. HTTP：`POST /api/v1/ontology/ask` `{ "question": "..." }`，按当前登录场地过滤事实。
4. 求助/流程类问题（怎么处理、有没有案例…）不进入本体问答，仍由 Router + 知识检索处理。

## 本体进入处理链路

- 信号→告警规则读取已发布定义：`EAST_GATE_CAPACITY` 使用 `DEF-ZONE-CAPACITY-EAST-GATE` 的 1200，
  `VEHICLE_12_RIGHT_REAR_WHEEL` 使用 `DEF-VEHICLE-VIBRATION-THRESHOLD` 的 6.0 mm/s；
  告警 `details_json` 记录 definition_id / definition_version / definition_name。
- Router 紧急分流 `is_critical` 读取 `DEF-CRITICAL-PRIORITY-LEVELS`（P0,P1）。
- 建议采纳 ADOPT 与审批批准执行确认时重核事实快照（见上节）。

## 动作规格（Action Spec）

`ontology/actions.yaml` 把核心命令的前置条件与角色从 Python 代码搬到本体声明：

| 动作 | 目标类 | 允许角色 | 核心前置条件 |
|---|---|---|---|
| `CONVERT_ALERT` | SituationAlert | manager / admin | 告警存在且 ACTIVE、含车辆故障告警 |
| `ADD_EVIDENCE` | EventEvidence | operator / manager / admin | 事件存在、DETECTED/TRIAGED、文字非空、附件归属与安全扫描 |
| `DECIDE_ADVICE` | AdviceDecision | manager / admin | 当前建议运行、决定合法、expected_state 一致、理由码、ADOPT 事实新鲜、持久化运行未过期且状态一致 |
| `CREATE_REPAIR_TASK` | Task | manager / admin | 事件 TRIAGED、审批冷却期已结束 |
| `CREATE_DIVERSION_TASK` | Task | manager / admin | 事件 MITIGATING、东门容量告警 ACTIVE |
| `RESOLVE_INCIDENT` | Incident | manager / admin | MITIGATING、任务全 DONE、审批 APPROVED+SUCCEEDED、带附件证据与 SOP 命中、关联告警已恢复 |
| `CLOSE_INCIDENT` | Incident | manager / admin | 事件存在且 RESOLVED/CLOSED |
| `APPROVE_REQUEST` | Approval | admin / manager | 审批存在且 PENDING/NOT_STARTED、事实快照新鲜（409 `APPROVAL_SNAPSHOT_STALE`） |

- 求值器 `actions.py` 支持 `when` 条件、`eq/ne/in/not_in/gte/lte/gt/lt/is_true/is_false/is_null/not_null/empty/not_empty`
  以及 `{fact.path}` 消息模板；命令处理器只负责从 PostgreSQL 组装事实并抛出求值器返回的
  错误类型/文案（`conflict` / `value_error` / `permission_denied` / `not_found` / `stale`），
  不再保留硬编码前置条件。
- 角色与前置条件顺序即运行时拒绝顺序；修改 `actions.yaml` 即可改变运行时门禁行为
  （单测 `test_action_spec_change_in_yaml_changes_runtime_gate` 验证）。
- 问答支持“关闭事件需要什么条件？”等动作前置条件问题；API `/ontology/actions[/{id}]` 与
  MCP `list_actions` / `get_action` 只读暴露规格。

## 依赖

`requirements-ontology.txt`（`pyoxigraph`、`mcp` 等）为可选扩展依赖，已加入 Dockerfile 安装；
不修改 `requirements.lock` 的既有版本。
