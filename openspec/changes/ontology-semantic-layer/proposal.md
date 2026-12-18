# 业务本体语义层（事件响应环 + 经验传承环）

## Why

系统已有完整的产品设计文档（02 术语、09/27 领域模型、19–23 知识资产）与 SQL 表结构，但领域对象、关系和枚举仍以“文档 + DDL”形式散落：

- 没有一份机器可读的单一事实源，程序无法读取概念与关系；
- 没有不变量审计，无法用统一规则发现“闭环缺证据”“采纳了无依据建议”等数据漂移；
- 没有面向事件的关系图谱与对 AI 助手的统一只读接口。

## What Changes

- 新增 `ontology/scenic.yaml`（LinkML 风格）定义双环 26 个类、49 个关系、16 个枚举；
  `ontology/mapping.yaml` 声明对象到 PostgreSQL 表的映射。
- 新增 `src/memory_palace/ontology/`：schema loader、Turtle exporter、Oxigraph/进程内 store、
  SPARQL 不变量审计、事件关系子图、只读 MCP server。
- 新增 CLI `scripts/export_ontology.py` 与 MCP 入口 `scripts/ontology_mcp_server.py`。
- 新增只读 API：`/api/v1/ontology/concepts`、`/concepts/{name}`、
  `/ontology/incidents/{id}/graph`、`/ontology/audit`。
- `deploy/docker-compose.yml` 新增可选 `oxigraph` 服务（`--profile ontology`）；
  `requirements-ontology.txt` 增加 `pyoxigraph`/`mcp` 依赖，Dockerfile 安装。
- 新增 7 条 SPARQL 不变量（`ontology/queries/invariants/*.rq`）。

## Capabilities

### New Capabilities

- `ontology-semantic-layer`: 业务本体单一事实源 + RDF 派生图 + 不变量审计
- `ontology-api`: 概念查询、事件关系图、审计报告的只读接口
- `ontology-mcp`: 只读 MCP server（概念/关系/SPARQL/事件图/审计）

## Impact

- 不修改 PostgreSQL 事实源，不改变既有业务命令与门禁；
- RDF 图是派生投影，可全量重建；
- 新依赖走 `requirements-ontology.txt`，不升级 `requirements.lock` 既有版本。
