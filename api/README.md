# PatentCompass API

独立 FastAPI 后端，提供专利样本导入、增量合并、Word 资料、项目与研究范围、对话编排、持久化任务、统计与全量语义分析、图表历史、报告版本以及 Word 导出。`web/` 已通过同源转发接入；不连接外部专利数据库。

项目列表的“更多操作”支持永久删除项目。`DELETE /api/projects/{id}` 校验所有权并一并清除该项目的对话、研究和报告版本、分析图表、项目资料及导出文件，保留共享数据集。存在未结束任务时返回 `409 PROJECT_HAS_ACTIVE_TASKS`；支持 `Idempotency-Key` 重试。文件清理在数据库事务提交后执行。

新项目绑定 `DEFAULT_DATASET_VERSION_ID` 指向的可用检索库，研究范围初始为 `pending`。首次专题研究由 Agent 生成检索策略，合并关键词、IPC 和可用的混合检索结果，去重后展示拟纳入、待复核、拟排除清单。用户确认一次样本后继续原任务。没有就绪检索库时先选择数据，普通问答无需确认范围。

混合补检最多返回 500 件，完整关键词命中不受该上限影响。向量模型或索引不可用时，候选卡会说明原因并保留关键词与字段命中。未配置生成模型时可手动检索、确认样本并运行统计。联网政策、市场与企业资料使用 `search_web_sources` / `read_web_source`，保存原文与来源快照，不计入本地专利总量。

候选方向与布局路线图直接由模型结合当前检索原文、研究目标和范围生成，经证据校验保存到两个工作台视图。没有分析时先建立快速统计底稿，已有统计或语义结果均可复用。完整语义分析仅在需要全量技术分类和主题矩阵时按需执行，不是生成研究方案的前置条件；仅完成统计或聊天建议不会被视为方案已保存。

对话分为 `routing / executing / answering / completed` 阶段。轻量路由只读取当前请求和少量历史摘要；普通问候、能力介绍和一般知识问答直接绑定 chat，不要求业务准备。执行阶段只公开工具回执和进度，所需产物校验通过后调用 `finish_execution`，由不带业务工具的独立模型调用流式生成正式回答。消息事件与快照的 `channel=answer/execution` 固定所属区域，正文不因后续工具或校验移入执行链路。执行链路默认折叠，正文失败或取消后仍保留已接收文字。旧阶段和重置事件继续作为历史过程读取，旧业务检查点与已保存成果可恢复。

完整导航报告通过共享的草稿、大纲、分节提交和发布工具生成，标题与章节由 Agent 组织。新报告采用 `schema_version=2` 文档树；`POST /api/reports/{id}/revisions` 可一次提交 `document`，与原 `operations` 或单块修改互斥，继续校验基础版本与当前版本。旧报告仅在读取时转换显示，历史快照保持不变。

报告恢复会显式提供已保存草稿和下一节位置，同一执行上下文重复启动时复用现有草稿。章节事实保留完整总量，申请人和 IPC 等长排名仅发送前 30 组并注明截断；完整依据与图表版本仍冻结在后端。非法 JSON 工具参数不会执行；历史回放将被拒绝的参数标记为文本数据，避免模型服务因同一坏历史持续拒绝重试。引用须使用 `citation` 节点，格式错误会返回具体修正说明。

统计图使用冻结数据与 ECharts；技术树、流程和路线图使用受控 `DiagramSpec` 程序绘制；场景插画使用 `generate_report_image`。`IMAGE_BASE_URL` / `IMAGE_API_KEY` 可留空以复用文本模型账号，`IMAGE_MODEL` 默认 `qwen-image-3.0`；百炼域名使用原生图像接口，其他服务使用 OpenAI Images 协议。图片及时保存到本地并记录提示词、模型和哈希，Word 导出使用报告固定的资产。

## 开发环境

本机准备 Docker Desktop（Linux containers）、Python 3.11、uv。Node.js 24 只在本地单独验证图表渲染时需要；正常导出由 Docker worker 内置的 Node.js 执行。

| 服务 | 运行位置 | 本机访问地址 |
| --- | --- | --- |
| FastAPI | `api/.venv` | `http://127.0.0.1:8000` |
| Next.js | 本地 `web/` | `http://127.0.0.1:3000` |
| PostgreSQL 17＋pgvector | Docker | `127.0.0.1:15432` |
| Redis 7 | Docker | `127.0.0.1:16379` |
| Celery worker | Linux Docker | 通过 Redis 接收任务，无 HTTP 端口 |

Compose 工程名为 `patentcompass-dev`。数据库、Redis 使用独立命名卷；原始文件和导出文件保存在项目 `storage/`。worker 只读挂载 `api/app/`、`api/patentcompass_core/` 和 `database/`，与本地 API 共享 `storage/`，不会读取 Windows 虚拟环境。

从项目根目录执行：

```powershell
.\scripts\start-dev.ps1
```

脚本会首次复制 `api/.env.example` 到 `api/.env`、同步锁定依赖、启动数据库和 Redis、执行 Alembic 迁移、构建并启动 worker，最后在当前终端启动本地 API 热重载。按 Ctrl+C 结束 API 后，Docker 服务仍保留。

已有镜像时可跳过构建；只准备依赖服务而不启动 API 时使用 `-ServicesOnly`：

```powershell
.\scripts\start-dev.ps1 -SkipBuild -ServicesOnly
Set-Location api
uv run --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Swagger 为 [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)，完整请求、响应及参数约束以 `/openapi.json` 为准。`/health/live` 检查 API 存活，`/health/ready` 检查 PostgreSQL、pgvector 和 Redis，并返回模型能力状态。本地调试器选择 `api/.venv/Scripts/python.exe`，工作目录设为 `api/`，模块使用 `uvicorn`，参数同上。

## 配置与重启

`api/.env` 仅用于本地开发，不提交到 Git。本地 API 使用 `127.0.0.1:15432` 和 `127.0.0.1:16379`；worker 由 Compose 覆盖为 `postgres:5432`、`redis:6379`。开发库凭证见环境模板，数据库名为 `patentcompass`。

- 修改 API Python 代码：本地 `--reload` 自动重载。
- 修改任务 Python 代码：从项目根目录执行 `docker compose -f deploy/compose.yml restart worker`。
- 修改 Python、图表依赖或 Dockerfile：更新对应锁文件，再执行 `docker compose -f deploy/compose.yml up -d --build worker`。修改 `chart-renderer/render.mjs` 也需要重建镜像。
- 修改 `.env`：重启本地 API，并执行 `docker compose -f deploy/compose.yml up -d --force-recreate worker`；仅 `restart` 不重新加载容器环境变量。
- 修改数据库结构：编写并检查迁移后，进入 `api/` 执行 `uv run --frozen alembic upgrade head`。应用启动不会自动建表。

停止本项目容器：

```powershell
.\scripts\stop-dev.ps1
```

此脚本保留数据卷和文件。容器重建也保留这些数据；不需要执行删除数据卷的清理命令。备份时应同时保存 PostgreSQL 备份及 `storage/`，确保文件引用可恢复。

外部兼容模型分开配置：

```dotenv
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=...
LLM_MODEL=deepseek-v4.1-flash-1214
LLM_EXTRA_BODY={"enable_thinking":false}
EMBEDDING_BASE_URL=https://provider.example/v1
EMBEDDING_API_KEY=...
EMBEDDING_MODEL=...
```

这些地址只是格式示例；基础地址需包含提供商要求的 API 前缀，适配器分别附加 `/responses` 和 `/embeddings`。规划、问答、语义抽取与归并、摘要、图表解读和改写均走 Responses，不回退到 Chat Completions。供应商须实际支持 Responses、工具往返和所用流式事件；仅支持 Chat Completions 的地址不能直接使用。

对话模型默认使用 `deepseek-v4.1-flash-1214`，百炼 API Key 填入 `LLM_API_KEY`；密钥不写入源码或日志。可选 `MODEL_TIMEOUT` 控制模型请求超时秒数。`LLM_EXTRA_BODY` 是可选 JSON 对象，仅传递提供商支持的额外参数，不能覆盖模型、输入、工具、流式和续接等受控字段；默认 `{}`。后端使用 `store=false` 并自行保存必要的输出项及工具结果；模型的拒绝、不完整或失败响应不会当作成功回答保存。配置项名称沿用原接口约定，不新增对外 Responses 聊天入口。

`EMBEDDING_BATCH_SIZE` 控制每次向量请求的文本数量，默认 10。应按模型服务的批次上限设置；模型或批次大小变化时使用不同检查点，已存在的相同模型向量仍复用。修改模型配置后需同时重启本地 API，并重新创建 worker 容器读取 `.env`。

## 独立能力与接入入口

`patentcompass_core/` 接收普通记录、快照和显式模型配置，不导入 `app`、FastAPI、SQLAlchemy 或 Celery。可直接调用解析、检索和统计等能力；需要模型、Word 转换或渲染时，由调用方提供对应配置和运行依赖。从项目根目录运行不调用模型的示例：

```powershell
uv run --project api --frozen python examples/capabilities.py
```

原有项目、对话、任务、报告和文件接口保留。新增组件入口与 MCP 共用同一应用服务：

| 入口 | 用途 |
| --- | --- |
| `GET /api/capabilities` | 能力目录、参数结构及同步/任务执行方式 |
| `POST /api/capabilities/{name}/invoke` | 用明确记录或数据版本调用能力 |
| `POST /api/capabilities/files` | 上传解析所需文件并取得受控文件引用 |
| `/mcp/` | Streamable HTTP MCP，工具参数和能力实现与 HTTP 共用 |

异步 HTTP 调用需要 `Idempotency-Key`，返回 `202` 与 `run_id/status`；MCP 异步工具使用 `request` 加 `idempotency_key` 参数。任务状态、事件、取消和重试复用现有运行记录。独立报告构建和改写只产生内容，不自动发布或采用项目报告版本。完整输入、输出、示例和边界见[组件说明](../docs/capabilities.md)。

独立 `patentcompass_agent/` 提供主 Agent Prompt、六项 Skills 和共享专业指令。新对话的内置运行层完整读取主 Prompt，按需加载 Skills，并与 MCP 共用 `tool_service` 参数契约及后端业务实现；专业判断由宿主模型完成。MCP 总计 40 项工具，包含 17 项项目/外部推理工具和三项技能发现/读取工具。`start_agent_task` 复用原报告发布、修改、图表与导出脚本，可在原前端查看同一成果。原运行恢复和无模型时的显式统计功能保留。配置、打包和验证边界见[迁移说明](../docs/portable-agent.md)。

## 接口与最小使用流程

当前使用固定内部身份 `local-dev`，资源仍检查所属项目及引用关系。此配置适用于本机验证，尚未提供登录、组织或多租户权限体系。

以下为设计中的 29 个业务操作；健康检查和文档路由另外提供。长任务返回 `202` 和 `run_id`，结果通过运行接口读取。

完整前端另有资料、图表修订和研究版本等增量操作。原有 44 项业务操作保留，另增加组件目录、调用和文件上传入口；具体字段以 OpenAPI 为准。

| 方法与路径 | 用途 |
| --- | --- |
| `POST /api/projects` | 创建项目与待确定的范围草稿 |
| `GET /api/projects` | 项目列表 |
| `GET /api/projects/{id}` | 项目详情及最新资源引用 |
| `PATCH /api/projects/{id}/scope` | 仅在范围待确定时保存草稿 |
| `POST /api/projects/{id}/explore` | 手动检索并保存候选集合 |
| `POST /api/projects/{id}/explore/scope` | 预览或确认采用指定集合 |
| `GET /api/datasets` | 数据集及版本列表 |
| `POST /api/datasets/imports` | 上传 Excel 或复用已上传文件，创建导入任务 |
| `GET /api/datasets/{id}/quality` | 读取指定数据版本的质量及覆盖说明 |
| `PUT /api/projects/{id}/datasets` | 绑定一个就绪数据版本 |
| `GET /api/projects/{id}/patents` | 字段、关键词或语义检索及历史快照下钻 |
| `GET /api/projects/{id}/patents/{patent_id}` | 专利摘要、来源行与公开记录 |
| `POST /api/projects/{id}/conversations` | 原子保存新对话、首条消息及关联任务 |
| `GET /api/projects/{id}/conversations` | 项目对话历史 |
| `GET /api/conversations/{id}/messages` | 消息历史及引用 |
| `POST /api/conversations/{id}/messages` | 发送消息并创建关联任务 |
| `POST /api/projects/{id}/runs` | 创建分析、报告或向量建索引任务 |
| `GET /api/runs/{id}` | 状态、待输入问题、错误、步骤与产物引用 |
| `GET /api/runs/{id}/events` | SSE 事件及按序号补读 |
| `GET /api/runs/{id}/scope-candidates` | 按 `input_request_id` 分页查看候选清单及判定理由 |
| `POST /api/runs/{id}/inputs` | 调整条件重新检索、确认样本或提交其他任务输入 |
| `POST /api/runs/{id}/cancel` | 请求取消任务 |
| `POST /api/runs/{id}/retry` | 创建关联重试任务 |
| `GET /api/projects/{id}/analysis` | 读取已保存的工作台分析结果 |
| `GET /api/charts/{id}` | 图表配置、数据、口径及版本 |
| `GET /api/evidence/{id}` | 固定版本的原文或统计证据 |
| `GET /api/reports/{id}/versions` | 报告版本列表与父版本 |
| `GET /api/reports/{id}/versions/{version}` | 不可变报告正文与证据快照 |
| `POST /api/reports/{id}/revisions` | 基于指定版本修改段落或标题 |
| `PUT /api/reports/{id}/current-version` | 切换当前采用版本 |
| `POST /api/reports/{id}/exports` | 指定版本导出 Word |
| `GET /api/files/{id}` | 下载原始文件或完成产物 |

| 增量方法与路径 | 用途 |
| --- | --- |
| `POST /api/projects/{id}/materials` | 上传 Word 并创建解析任务 |
| `GET /api/projects/{id}/materials` | 项目资料与解析状态 |
| `GET /api/materials/{id}` | 原文件、版本及段落/表格文本定位 |
| `POST /api/projects/{id}/analysis/revisions` | 纠正分类归属并重新统计为新分析 |
| `GET /api/charts/{id}/versions` | 图表不可变版本列表 |
| `POST /api/charts/{id}/revisions` | 样式、局部筛选或模型解读 |
| `PUT /api/charts/{id}/current-version` | 明确采用历史图表版本 |

消息可使用 `action=auto`、`attachments=[material_id]`、`report_mode` 和 `semantic_mode`。旧客户端仍默认 `chat`；语义偏好支持 `auto/off/full`，聊天入口与默认值采用 `auto`。探索与突破口问答优先检索少量证据，普通分析先使用快速统计，自动选择全量时通过分析深度卡片说明范围和预计模型请求量。附件解析就绪后才允许发送，空文字仅在有附件时有效。受约束的计划、问题、检查点、消息和成果卡都持久化；等待输入必须使用返回的问题标识，发生并发变化时需明确重新确认。

完整分析使用 `{"action":"analyze","semantic_mode":"full"}`。内置宿主一次启动语义任务，由同一模型按 Skill 在独立短上下文中处理每批最多 10 条、最多 4 路并发，主对话不再逐批读写和重复解释原文；外部 MCP 的手动批次协议保留。相同原文、模型参数和提示版本复用缓存，兼容的已取消/失败任务可复用已完成检查点。全量覆盖所有入选申请，分别展示处理、完整归类和待复核数量；统计值与主体矩阵由程序计算，材料不计入申请数。工具结果的 `execution` 返回实际模型请求数与上游提供的 token 用量。

增量导入增加表单 `base_dataset_version_id`，按原申请号生成新完整快照；非空差异通过运行的 `import_conflicts` 问题逐项选择 `old/new/merge`，没有就绪前不可绑定。质量接口包含全部来源和差异。数据就绪后仍需显式采用新版本，旧报告继续读取旧数据。

报告修订可使用 `operations` 列表替代原单块请求；两种形式互斥。支持标题、文字、内容插入/移除/移动、路线图、图表插入/更新、图表宽度与对齐、页面排版。整体校验后原子保存新版本；章节操作使用明确的有序块列表。图表和报告的“浏览”与“采用”独立。

建议按下列顺序通过 Swagger 验证：

1. 创建项目；初始范围可保存 `{"industry":"无人机","source_region":"中国","coverage":"部分检索结果"}` 作为说明。
2. 上传 `database/patent-demo.xlsx`，轮询导入运行，检查质量结果为 520 条申请、526 个公开标识、520 份行级摘要。导入不会自动绑定项目。
3. 绑定就绪 `dataset_version_id`。相同原始文件与清洗规则复用已存在版本，不重复计数。
4. 提交 `{"action":"analyze","semantic_mode":"off"}`。任务返回 `scope_proposal` 时核对候选清单，通过 `/inputs` 提交 `input_request_id`（取 `input_request.id`）、`expected_scope_version_id` 和 `values.confirmed=true`。如采用全库，核对总数后另传 `values.confirm_all=true`。
5. 读取分析、图表、证据，并使用图表快照下钻到对应专利。
6. 提交 `{"action":"generate_report","report_mode":"statistical"}`，读取结果中的报告和版本标识。
7. 对一个正文块提交 `replacement_text`，读取新版本；浏览旧版只读取，切回旧版使用 `current-version`。
8. 指定 `report_version_id` 和 `format=docx` 创建导出运行，成功后下载 `file_id`。

调整候选条件时通过 `/inputs` 传 `values.requery=true` 和 `values.scope`，可修改 `q`、`applicant`、`ipc`、`start`、`end`、`exclude`。重新检索后核对新清单再确认。零命中、取消或检索失败均保留原有范围。

手动检索时向 `/explore` 传 `version`（检索库版本 ID）、`scope`（当前范围 ID）、`search_scope=dataset` 及筛选条件。首次采用向 `/explore/scope` 提交 `selection_id`（取检索结果的 `id`）、`operation=replace`、`expected_scope_version_id`、`expected_revision` 和 `confirmed=true`。可先传 `preview=true` 核对件数，采用全库还须传 `confirm_all=true`。确认后可追加同库申请，临时筛选不会修改正式范围。

导入使用 `multipart/form-data`，来源说明放在 `source_metadata` JSON 字符串中，例如 `{"query":"无人机","region":"中国","partial_results":true}`。读取质量需要指定 `dataset_version_id` 查询参数。

向量功能使用相同运行入口的 `action=index`，需先配置 embedding 服务并绑定数据版本。切换 embedding 模型后重新建立索引。专利检索默认 `mode=auto`，编号和 IPC 走字段检索，自然语言优先混合检索。显式指定 `mode=semantic` 或 `mode=hybrid` 需要对应模型和完整索引。

运行状态包括 `queued`、`running`、`waiting_input`、`succeeded`、`failed`、`cancelling`、`cancelled`。SSE 断开不取消任务；数据库保存事件和步骤。API 运行时定期补偿派发，并在 worker 租约过期后恢复任务，因此处理新任务和故障恢复时需保持 API 与 worker 均运行。

对话模型通过只读检索工具定位冻结范围内的原文，再生成回答并保存引用；每次消息分别固定发送时的上下文，历史报告追问沿用该报告的数据与范围。供应商 Responses 的文本增量经数据库事件转发为 `message.delta`，最终完成后保存回答并发出 `message.completed`；工具轮次的过渡文字可能通过 `message.reset` 清除。前端 SSE 事件契约保留，断线后按事件序号补读。

范围、数据绑定和报告当前版本更新分别携带 `expected_scope_version_id`、`expected_revision`、`expected_current_version_id`；过期更新返回 `409`。报告路径中的 `{version}` 使用版本 UUID，不是数字序号。结构化修改指定 `base_version_id`、`expected_current_version_id`、`block_id` 与 `replacement_text`；自然语言修改用 `instruction` 替换 `replacement_text`，两者只能提供一项。需要可靠重试写入时携带 `Idempotency-Key`，相同键与相同请求复用原结果，避免重复提交任务。分页使用接口返回的 `next_cursor`，不自行拼接游标。SSE 使用 `after` 查询参数或 `Last-Event-ID` 请求头续读。

报告版本目录可使用 `GET /api/reports/{id}/versions?summary=true`，仅返回版本元数据并在数据库中分页。浏览和比较使用 `GET /api/reports/{id}/versions/{version}?view=display`，保留版本元数据，正文仅含 `title`、`layout`、`blocks`；不传这些参数时继续返回原有完整内容。历史快照仍完整保存，比较不会创建版本或生成 Word。

报告的 V1、V2 表示研究轮次。日常正文、图表与排版修改在所属研究中追加不可变修改记录，不增加研究编号；无实际变化不保存新记录。旧报告快照统一归入 V1，原 UUID、父链、正文和采用位置保留。`versions` 目录可增加 `research_id` 筛选，同研究比较修改记录，跨研究比较整体报告。

`GET /api/reports/{id}/research-versions` 分页返回已发布研究；`POST` 同路径携带 `base_revision_id`，只在同一项目创建新主对话及未编号草稿。草稿第一次成功生成报告时，才分配下一个研究编号并采用。普通聊天、分析完成、失败、取消均不占号。

普通新对话沿用项目当前范围，独立研究对话沿用该研究范围，明确引用历史报告时使用报告快照。采用或恢复报告不会改写项目默认范围。报告任务需要确认归属时，在 `execution_confirmation` 中返回 `research_assignment`，用 `values.research_choice=new|existing` 选择归属。执行授权卡的范围只读，变更样本须重新检索并确认。

确认新研究时，未绑定会话直接成为草稿主对话；已有主对话则在同项目建立新对话并保留来源入口。规划阶段仅保存提议和冻结依据，确认后才保存归属决定；后续步骤和重试复用该决定，不随项目采用状态改投。按钮入口继续作为快捷方式，问答、仅检索或仅分析均不会因此创建研究绑定。

`GET /api/research-versions/{id}` 返回研究详情及独立上下文；`POST /api/research-versions/{id}/conversation` 确保并返回固定主对话。范围、数据、分析任务可传 `research_id`，分别维护各轮研究的工作上下文。报告追问默认使用报告冻结依据，明确询问工作分析时采用该研究的工作上下文。

`PUT /api/research-versions/{id}/adopt` 携带 `expected_current_version_id` 采用该研究最新内容。`POST /api/research-versions/{id}/restore` 携带 `revision_id`、所属研究的 `expected_current_version_id` 和项目的 `expected_adopted_version_id`，异步追加恢复记录并采用所属研究；其它研究和修改历史保留。旧 `current-version` 接口只用于采用研究的最新记录，历史内容须通过恢复接口操作。

从报告进入修改时复用所属主对话。普通对话内确认修改后，同一任务转交主对话，原消息保留关联入口；来源通过 `source_message_id` 保留。`GET /api/conversations/{id}/messages/{message}/context` 支持读取目标消息上下文，前端 `message=<id>` 可定位高亮。页面直接保存没有对话来源时显示“报告页面保存”。

报告先计算候选内容，最终快照、研究编号、采用位置、任务成功、成果消息和事件在同一事务发布。稳定操作标识跨重试复用；发布时校验当前记录，生成与恢复还校验研究上下文，避免并发静默覆盖。修改非当前研究只更新该研究；显式恢复才切换采用状态。

## 模型与结果边界

未配置模型时仍可使用：导入和质量检查、字段及关键词检索、年度/申请人/IPC 统计、原文证据、统计简报、结构化正文修改、版本切换和 Word 导出。

自由对话、AI 摘要、语义分类、图表解读、自然语言修改及向量索引需要对应模型配置；缺失时返回明确错误。普通统计不会因模型缺失而失败，技术视角仍可展示 IPC 结构。完整语义模式形成可追溯主题、候选方向和阶段行动；缺少原文依据的归属保留为待复核。地域只统计实际申请人来源国家，省市、有效保护地及同族视角保留缺失原因。

所有统计仅覆盖已导入且入选的申请记录。共同申请人分别全计数，多 IPC 标签分别计数，因此分类或申请人的合计可能大于申请总量。语义检索的 `returned_count` 是候选条数，不能代替总体数量。

图表使用 ECharts 配置保存，导出时由 worker 的 ECharts SVG SSR＋Sharp 转成 PNG 并插入 Word。历史报告冻结正文、图表、数据版本和证据；之后更新范围或数据不会覆盖旧报告。报告导出只支持 `.docx`；项目资料支持 `.docx` 及由 Linux worker LibreOffice 转换的 `.doc`。不包含 PDF 导出、外部补检、权利要求、完整法律状态或同族分析。

前期后端记录见 [后端验收记录](../docs/plans/2026-10-19-backend-verification.md)。本轮接入与真实联调记录见 [前后端集成验收](../docs/plans/2026-10-19-frontend-integration.md)；产品 worker 已包含 LibreOffice 与中文字体，并完成指定版本 Word 的逐页检查。

## 验证与故障定位

从 `api/` 执行：

```powershell
uv run --frozen python -m pytest -q
uv run --frozen alembic check
```

测试中的模型调用使用受控测试替身，不代表外部真实模型已经联调。数据库集成测试在同一 PostgreSQL 中自动创建独立的 `patentcompass_test` 数据库，并通过事务回滚隔离用例，不会清空开发业务库；可用 `TEST_DATABASE_URL` 指定测试服务连接。真实接口与 Docker worker 闭环应同时检查导入数、报告版本及下载文件。

单元和集成测试会自动禁用本地 `.env` 中的模型配置，避免混入真实模型调用。要验收已配置的真实服务，在项目根目录单独执行：

```powershell
uv run --project api --frozen python scripts/model-probe.py
uv run --project api --frozen python scripts/model-smoke-test.py --timeout 600
```

第一个脚本分别请求真实对话和 Embedding 接口，记录脱敏错误、响应耗时及向量维度。第二个脚本通过本地 API 和 worker，复用已导入的 520 条样本建立向量、验证中英文语义与混合检索、工具调用与原文引用、AI 报告、自然语言修改及历史报告追问。它会创建独立验收项目并生成实际模型调用费用；结果分阶段保存在 `storage/acceptance/`，失败时保留已完成证据，不生成模拟成功结果。

对于生成较慢的思考模型，可将 `.env` 中的 `MODEL_TIMEOUT` 调整为 180 秒后重新加载服务。真实验收失败时可以续验，复用已通过阶段并通过失败任务的重试接口继续，不必重新生成整份向量：

```powershell
uv run --project api --frozen python scripts/model-smoke-test.py --timeout 600 --request-timeout 210 --resume storage/acceptance/<验收标识>/result.json
```

续验会新建结果目录，保留原始失败记录；历史报告追问完成后恢复测试项目的完整样本范围。

首次真实模型验收的结果、修复和内容复核边界见[真实模型验收记录](../docs/plans/2026-10-19-live-model-verification.md)。

本地 API 和 worker 运行时，从项目根目录执行真实样本 HTTP 验收：

```powershell
uv run --project api --frozen python scripts/smoke-test.py
```

脚本创建独立验收项目，读取原始工作簿，不修改样本；验证导入去重、520/526/520 数量、独立统计计算、范围确认续跑、图表下钻、证据、SSE、报告 V1→V2→切回 V1→V3 分支，以及指定 V1 的 Word 下载。结果 JSON 和 Word 保存到 `storage/acceptance/<验收标识>/`；重复执行会新增验收项目并复用同一导入数据版本。

在没有其他本项目任务或测试运行时，可验证真实服务中断恢复；脚本只操作 `patentcompass-dev` 的服务，短时停止 Redis/worker，并重建 PostgreSQL 容器但保留数据卷：

```powershell
uv run --project api --frozen python scripts/failure-smoke-test.py
```

此脚本默认读取最近一次成功验收的 `result.json`，将 Redis 停机期间的 `202/queued`、恢复后的任务成功、worker 重启续处理及 PostgreSQL 重建后的项目/报告/文件留存结果追加到同一文件。可用 `--result <路径>` 指定验收记录，或用 `--checks redis worker` 仅验证选定服务。测试完成后各服务保持运行。

`--checks worker-interrupted` 单独验证执行中崩溃恢复：对指定报告 V1 创建导出，已保存快照检查点后强制停止本项目 worker，重启后等待默认 90 秒租约到期，验证同一运行至少执行第二次、复用原检查点并只生成一个导出文件。此检查最多等待 180 秒，并将恢复结果追加到验收 JSON。

从项目根目录检查服务及 worker：

```powershell
docker compose -f deploy/compose.yml ps
docker compose -f deploy/compose.yml logs --tail 100 worker
docker compose -f deploy/compose.yml exec -T worker celery -A app.worker:celery_app inspect ping --timeout=5
```

任务长期停在 `queued` 时检查 API 是否运行、Redis 和 worker 是否在线；`failed` 时读取运行的结构化错误和 worker 日志。原始文件使用哈希校验及数据库文件标识，不接受任意服务器路径。

只验证图表渲染时，可在 `api/chart-renderer/` 执行 `npm ci`，再从项目根目录调用：

```powershell
node api/chart-renderer/render.mjs --input storage/option.json --output storage/chart.png
```

输入为纯 JSON ECharts option，或 `{"option":{...},"width":1200,"height":640}`；不执行传入的 JavaScript。正常 Word 导出无需本机安装图表依赖。
