# PatentCompass 2 核 2 GB 生产部署与性能优化方案

**审查基线** `main` / `6f6128e`（2026-12-28）。

**目标** 在单台 2 vCPU、2 GB RAM 的 Linux 服务器上运行完整 PatentCompass，保留 PostgreSQL + pgvector、Redis、FastAPI、Celery、Next.js、Word 导出及独立能力/MCP 接口。在真实数据规模下控制宿主内存峰值，提升交互响应速度，保证持久化任务可靠完成。

**方案状态** 已完成本地源码审查和只读资源快照。下面的资源预算、延迟和吞吐指标均为实施目标，尚需在目标规格服务器上实测验收。本轮没有修改业务代码或运行付费模型任务。

## 1. 部署边界与成功标准

### 1.1 运行规模假设

| 项目 | 本轮承诺验收的负载 |
| --- | --- |
| 服务器 | 单机 2 vCPU、2 GB 实际物理 RAM，Linux，内置数据库与任务队列，模型/Embedding/图像服务仍走现有外部接口 |
| 数据 | 520 条原始样本做正确性回归，20,000 条最大真实数据版本和完整现有数据库做容量验收 |
| 用户负载 | 3 个同时交互的用户会话，聚合普通请求最高 5 RPS，支持多个活跃任务提交 |
| 重型任务 | 默认同时实际执行 1 个，由数据库持久化待执行任务，允许排队、取消、重试及断点恢复 |
| 测试时间 | 空闲 15 分钟、交互 30 分钟、重任务混合负载和至少 2 小时持续运行 |

50,000 条单版本用作扩展压力试验，记录容量拐点。用户数量、数据规模、网络延迟超过上述范围时需要重新测量；不以删减数据或限制分析覆盖率满足指标。

### 1.2 发布验收门槛

| 指标 | 必须达到的目标 |
| --- | --- |
| 宿主内存 | 空闲时持续 `MemAvailable >= 512 MiB`；混合负载每秒采样，可用内存 P5 >= 256 MiB，任何采样点 >= 128 MiB |
| 稳定性 | OOM/OOM Kill 为 0，非预期重启为 0，连接池超时为 0，无持续 swap-in/swap-out；2 小时持续运行后空闲内存不随作业轮次单调增长 |
| CPU | 空闲 15 分钟宿主 CPU 平均 < 10%（两核总容量归一为 100%）；重任务可充分使用 CPU，同时满足交互延迟指标 |
| 普通交互 | 20k 数据、3 会话、5 RPS，普通目录、详情、写入 P95 <= 500 ms；重任务执行期间 P95 <= 1 s；预期业务错误之外 HTTP 错误率 < 0.5% |
| 检索 | 暖态、真实 20k 版本、分页 `limit=50` 时字段 P95 <= 1 s，关键词 <= 2 s，语义/混合本地处理 <= 3 s，且结果、排名和计数一致；重任务期间字段 <= 2 s，关键词及语义本地处理 <= 4 s |
| 统计 | 20k 全量确定性统计（含数据落库与图表数据生成）在单任务独占时 <= 20 s，准确性与原实现逐项一致 |
| 异步交互 | 非上传任务提交返回 `202/run_id` P95 <= 500 ms，重任务期间 <= 1 s；活跃事件从已保存到页面显示 P95 <= 2 s，断线兜底更新 <= 5 s |
| 报告 | 含 20 张统计图的指定版本 Word 冷导出 Node 启动次数 <= 2 次，热缓存命中时 0 次；冷导出 P50 较有效基线降低 >= 30%，内容和版式验收通过 |
| 前端 | 典型空闲项目页面周期性 GET <= 6 次/分钟且较同场景基线减少 >= 70%；稳定数据及已结束任务停止周期查询 |
| DB | 峰值业务连接数 <= 12（不含单独维护和观测连接），连接池等待超时为 0；任务积压时 broker 在途消息始终受控 |
| 业务完整性 | 完整功能回归通过，冻结范围、历史成果、版本链、引用、排序、任务契约、公共能力入口保持兼容；无数据丢失、重复发布和静默结果近似化 |

说明：上述耗时指服务端或同机客户端测量，包含序列化及持久化，不包含用户网络和外部模型响应时间。在检索回放中使用固定真实查询向量，在真实模型闭环另计模型耗时。P95 采用同场景连续样本计算，不能使用若干最优请求代替。若同一任务端到端响应依赖模型，不设无法由本机控制的绝对生成耗时门槛，但必须测量本地处理、队列等待、供应商耗时及完整结果。

## 2. 源码现状与证据

| 资源热点 | 当前实现与证据 | 对 2C2G 的影响 |
| --- | --- | --- |
| 生产启动 | `deploy/compose.yml:1-63` 仅数据库、Redis、worker，`scripts/start-dev.ps1:27-36` 使用 Uvicorn reload，`scripts/start-web.ps1:10` 使用 Next dev | 热重载、源码挂载和构建开销，缺少完整生产资源隔离 |
| Celery 与任务调度 | `deploy/compose.yml:50` 默认 5 并发；`api/app/worker.py:6-27` 统一任务和 prefork；`api/app/jobs.py:342-365` 补偿派发 | 大幅降低并发后，长队列和重复派发问题更突出 |
| 内部模型并发 | `api/app/agent_semantics.py:55-92` 固定 4 路，`hybrid_classification.py:159,282-325` 固定 4 路，`semantic_service.py:89` 固定 2 路 | 单个 Celery 任务也可能产生大量在途请求、结果对象和检查点写入 |
| 数据库连接 | `api/app/db.py:8` 每进程 pool_size=5, max_overflow=5；`main.py:861-893` SSE 每 250ms 查询事件和状态 | 5 子进程 + API 理论最多约 60 个连接（按需创建），单空闲 SSE 每秒约 8 条 SQL |
| 专利分页 | `api/app/main.py:47-64,705-707` 调用 `data_service.py:150-222` 全量构造 ORM 列表后在 Python 分页 | 即使页面只展示 50 条，也会加载整个匹配集合 |
| 语义/混合检索 | `data_service.py:190-218` 全量候选、文本哈希及向量元数据，然后 pgvector 排序；`exploration.py:246-342` 部分查询已经 SQL 分页 | SQL 精确排序前仍存在全量 Python 驻留及巨大 `IN` 集合 |
| 统计分析 | `data_service.py:305-355` 和 `api/patentcompass_core/statistics.py:26-78` 加载申请、公开、转换记录；`chart_service.py:124-165` 部分局部图表全载 | ORM、原始记录和统计对象重复驻留；统计和历史下钻成本随数据量上升 |
| 独立能力 | `api/app/capability_service.py:75-116,299-385` 数据集来源全量转 records/payload，部分能力加载全量向量及长事务 | 即使 worker 串行，API 提交、同步能力或 MCP 调用本身也可能吃满内存 |
| 索引、导入与合并 | `data_service.py:64-99,244-274`、`api/patentcompass_core/parsing.py:73-152`、`merge_service.py:111-142,208-215`、`jobs.py:130-160` | Excel 已 read_only，但仍累积全记录，复制数据和 JSON 检查点；索引任务全载申请；合并新旧版本内存叠加 |
| Word 与图表 | `api/patentcompass_core/rendering.py:29-49,147-180`、`rich_rendering.py:276-305,345-346`、`api/chart-renderer/render.mjs:17-43` | 每张图都启动 Node/ECharts/Sharp，导出 BytesIO 转 bytes 后再写文件；`.doc` 另需 LibreOffice |
| 前端重复请求 | `web/src/components/workbench.tsx:24,278-281`、`workspace.tsx:115-122`、`chat.tsx:70-77`、`report-editor.tsx:200-201,332,381`、`web/src/lib/api.ts:30-38` | 稳定页面仍周期查询，任务卡片存在重叠刷新，全局 refresh 放大请求，后台通知/SSE 增加 SQL |
| 目录查询 | `web/src/components/project-library.tsx:13-35`、`api/app/main.py:457-472,493-500,585-595` | 报告库项目详情扇出、数据集版本 N+1、质量明细重复读入 |

已有可直接复用的机制包括 `api/app/study_evidence.py:256-259` 的 `load_only` 与 `yield_per=500`，已有 SQL 分页的探索接口，Celery 任务租约、心跳及检查点，报告版本摘要/展示视图，前端 SWR、SSE 游标回放和终态处理。报告编辑器和比较视图已按需加载，ECharts 已有客户端按需创建和释放。

### 2.1 本机资源与数据快照

2026-12-28 12:14:49（UTC+8），通过 `docker stats --no-stream` 和 PostgreSQL 只读统计获取以下结果。

| 项目 | 观察值 |
| --- | ---: |
| PostgreSQL 容器工作集 | 111.1 MiB（前一轮约 60.7 MiB） |
| Redis 容器工作集 | 13.09 MiB |
| Celery 容器工作集 | 371.7 MiB（1 个父进程 + 5 个子进程） |
| 三个开发容器合计 | 约 496 MiB |
| PostgreSQL 全库申请数 / 向量数 | 35,071 / 34,523 |
| 最大数据版本 | 20,000 申请、20,000 公开、20,000 向量 |
| 数据版本数 / 数据库大小 | 12 / 约 763 MB |
| 关键关系 | `patent_embeddings` 约 357 MB（含约 160 MB HNSW 索引），`run_steps` 约 112 MB，`patent_applications` 约 104 MB |
| worker 镜像 / storage 文件量 | 约 1.63 GB / 约 1.61 GB（含备份、验收材料等） |

当时没有 API 和 Web 进程监听 8000/3000；Docker 运行在约 6.6 GiB 的本地环境，无本项目容器资源上限。快照仅用来确定热点和验收数据规模。用它无法推算完整生产系统的峰值或优化收益。`storage/backups/global_20000_20261218/after.dump` 可作为容量测试恢复源之一，需校验恢复后数据版本数及记录数。

## 3. 目标生产架构与起始资源预算

```mermaid
flowchart LR
    U[浏览器 / API / MCP 客户端] --> P[轻量 TLS 反向代理]
    P --> W[Next.js standalone 单进程]
    P --> A[FastAPI 单 Uvicorn 进程]
    W --> A
    A --> D[(PostgreSQL + pgvector)]
    A --> R[(Redis / Celery)]
    R --> C[Celery prefork: 1 个执行子进程]
    C --> D
    C --> F[共享 storage / Word / 图表文件]
    A --> F
    C --> M[外部模型 / Embedding / 图像服务]
    A --> M
```

| 服务 | 混合负载目标工作集 | 建议初始容器内存上限 | 配置方向 |
| --- | ---: | ---: | --- |
| Linux、Docker 及系统进程 | 300 MiB | — | 最小服务集，服务器仅拉取构建好的镜像 |
| PostgreSQL + pgvector | 300 MiB | 350 MiB | 控制连接、work_mem 和并行查询 |
| Redis | 65 MiB | 104 MiB | AOF，队列 noeviction，压测重写峰值 |
| FastAPI | 190 MiB | 220 MiB | 1 个 Uvicorn worker，按需读取、限制重型同步在途请求 |
| Celery worker（含 Node/LO） | 550 MiB | 600 MiB | 1 个 prefork 子进程，重任务串行，批处理 |
| Next.js | 175 MiB | 195 MiB | standalone、生产单进程 |
| TLS 反向代理 | 20 MiB | 24 MiB | 轻量代理，流式转发 |
| 合计 | 1,600 MiB | 容器上限合计 1,493 MiB | 名义 2 GiB 预留约 448 MiB 工作集空间 |

预算属于起始配置。执行前读取目标机 `MemTotal`，根据容器峰值、宿主 `MemAvailable`、页缓存及共享内存调整。任务高峰时 Redis AOF rewrite、PostgreSQL 维护、Node 和 LibreOffice 子进程都必须计入相应 cgroup。容器 working set 与 RSS 不应直接相加作为真实宿主使用量。资源上限分配以整机发布门槛为准。

建议初始参数（保留开发环境现有配置）：

| 参数 | 生产低配配置 |
| --- | --- |
| API workers | 1；无需 `--reload` |
| Celery | `--pool=prefork --concurrency=1 --prefetch-multiplier=1`，保留 late ack、丢失任务重投和现有数据库租约 |
| API DB pool | `pool_size=3, max_overflow=2` |
| worker DB pool | `pool_size=2, max_overflow=2`，按心跳、嵌套任务、多线程真实连接等待再调整 |
| PG | `shared_buffers=96-128MB`、`work_mem=2-4MB`、`maintenance_work_mem=32MB`、`autovacuum_work_mem=16-32MB`、`max_connections=20-25`、`max_parallel_workers_per_gather=0` |
| Redis | `appendonly yes`、`maxmemory 48mb` 起测（必要时 64 MB）、`maxmemory-policy noeviction`，监控 AOF rewrite/temp 文件和内存 |
| 模型内部并发 | 抽取与混合分类 2 路、taxonomy 1-2 路，Embedding 初始沿用现有 batch size 10；按峰值和吞吐实测调优 |
| 进程回收 | 可在实测显示内存漂移后使用 Celery `max-tasks-per-child=10-20` 和任务完成后 RSS 回收；容器 cgroup 负责硬限制 |

不新增常驻 Redis 缓存、额外 Celery worker、Celery Beat、GPU/本地模型或独立监控栈作为首轮部署依赖。Redis 仍承担可靠 broker 角色，图表缓存采用磁盘，应用状态仍以 PostgreSQL 为准。当前固定 `local-dev` 业务身份不提供多租户登录，生产反代应部署于受控网络或增加入口认证、TLS 和访问控制，避免直接公开业务 API/MCP 和数据库；该入口保护不改变现有业务身份模型。

## 4. 按模块实施与独立验收

### P0 / 阶段 0 · 建立可重复基线和容量数据

- [ ] 固化基线提交 `6f6128e`，备份并恢复到独立测试库和 storage。记录实际 520 样本的申请/公开/来源数，最大真实版本 ID、35,071 全库记录数、向量模型和数量、PostgreSQL/Redis/Node/字体版本。
- [ ] 在同一 2C2G Linux 实机或等价 2 vCPU、2 GiB VM 上建立隔离环境，固定容器镜像、测试数据和模型回放响应，分别测空闲、3 会话普通访问、20k 检索与统计、导入、合并、索引/分类、20 图 Word 导出。
- [ ] 记录当前宿主 CPU、MemAvailable、swap、容器 memory.current/peak/events、连接数、SQL 调用数、P50/P95、任务耗时及队列状态。若基线因 OOM 无法完成，保留失败证据，继续以正确性快照和绝对发布门槛比较。

**验收** 产生可重放场景、记录数及范围快照、机器资源日志和每场景原始时延样本。模型、数据、请求参数、并发和温冷缓存条件固定，后续各阶段可复测。

### P0 / 阶段 1 · 生产部署、并发和任务调度

**改动范围** `deploy/compose.yml`、新增生产 Compose 和 API/Web 镜像构建文件，`api/app/config.py`、`db.py`、`worker.py`、`jobs.py:235-365`、`agent_runtime.py:425-476`，现有启动/验收脚本。

1. 独立生产 Compose，使用固定镜像版本和容器资源限制。API 与 worker 使用同一源码/锁文件版本，生产 API 镜像包含 `alembic.ini` 和 migrations；单独迁移任务先完成再启动业务。根 `.dockerignore:1-12` 的白名单还缺 Agent 目录和迁移文件，补齐精确构建上下文并验证无本地源码挂载的 clean build。Next 使用 CI/构建机预构建的 standalone 产物，复制 `public` 和 `.next/static`，目标服务器仅 pull/up。worker 保留生产图表 Node、Sharp、LibreOffice、中文字体、Agent Skills 等功能依赖。API 也可能通过 MCP 同步提交报告章节并渲染 DiagramSpec（`mcp_server.py:24-46`、`report_draft_service.py:175-194`、`report_document_service.py:53-66`），须保留对应图表依赖和字体，且与 worker 重型渲染共享容量控制；同步接口等待和响应契约继续可用。
2. API、Web 和 worker 保持各 1 个运行实例，数据库/Redis 内网访问，storage 持久共享。容器健康检查、Init、日志轮转、进程重启和退场顺序可验证。反代保持 API JSON、上传、下载、MCP、SSE 及同源访问，流式转发禁用 buffering。优先维持现有 Next 代理，直通 API 由传输语义测试验证后启用。
3. 单 worker 低配调度。保留 `ResearchRun` 为可靠任务源，将可派发任务过滤前置、限制 broker 在途/预派发窗口，避免 `jobs.py:342-365` 最早 20 条先 limit 再过滤以及每 30 秒重复发布旧任务的问题。利用现有锁、租约和幂等标识保留补偿派发，区分已可靠派发、恢复待派发、确认待执行状态。
4. 同一执行线程中仍按现有方式执行 Agent 依赖的子任务。等待人工确认释放执行槽。交互短任务与批量索引、导入、全量分析、报告等按可预测任务类型公平选择，老任务不能长期饥饿。自动编排任务可能升级为重型任务，仍纳入单重任务预算。首轮在安全边界切换任务，并验证父子任务同时中断后的孤儿子任务继续执行或恢复。单执行槽意味着长任务运行期间新后台聊天可能排队，要求 API 与页面访问保持响应，排队状态可见且可取消。若后续确有并行聊天要求，基线通过后再测试 2 个执行子进程和全局重任务互斥，仍须通过相同整机门槛。
5. 配置化 DB 和模型内部并发。保留 fork 后连接池 reset、`pool_pre_ping`、租约和心跳；减少外部模型 I/O 期间不必要的数据库 session 占用。`agent_semantics.py`、`hybrid_classification.py` 和 `semantic_service.py` 同步使用实际并发配置，控制在途 futures 数量、取消余下请求，更新统计和确认卡并发字段。避免在每个完成批次全量重建语义检查点。

**验收**

- 生产 Compose 全部服务健康，一次迁移成功，冷启动后 API/Web 可用，服务器无开发 watcher 及构建进程。
- 同时提交 3 个重任务，最大实际重任务并发为 1。再提交 50 个混合任务，健康期无无谓重复派发，broker 消息数量有界，故障恢复允许可靠重投但每个任务只发生一次有效业务发布，短任务与长任务均能完成，`waiting_input` 不占执行槽。
- 租约超时、worker 中途退出、Redis 暂停、取消、重复 delivery、失败重试保留已提交检查点及固定研究范围。Redis 恢复后有待补偿任务可继续。无重复 Word 文件/报告发布、无假成功。
- 模型并发 2 路时在途请求受控、模型结果与冻结输入/缓存语义一致，默认配置行为继续通过现有测试。
- 业务 DB 连接峰值 <= 12，无连接池超时，API 在重任务期间达到第一章延迟目标。

**验证入口** `api/tests/test_jobs.py`、`test_semantic_performance.py`、`test_conversation_execution.py`、`test_conversation_channels.py`、`test_report_operations.py`，独立测试部署运行 `scripts/failure-smoke-test.py`。该脚本目前硬编码开发 Compose，先支持通过参数选定测试 Compose 和项目，故障注入仅用于独立测试卷。

### P0 / 阶段 2 · 专利检索、分页及请求级内存优化

**改动范围** `api/app/main.py:47-64,705-707`、`data_service.py:150-222`、`exploration.py:152,182-186,246-342`、`conversation_tool.py:407-433`、`agent_runtime.py:188`、`capability_service.py:75-116,299-344`、索引所需 Alembic 迁移。

1. 普通列表改用 SQL 精确 `COUNT` 与 `(created_at,id)` 游标分页，查询 `limit+1` 行及对应公开记录。分析内部现有 `(application_date DESC,id)` 排序分别保留。旧 `next_cursor` 可正常续读，搜索过滤、默认参数、完整集合总量与空结果语义一致。字段及关键词过滤尽量在 SQL 内完成，复杂关键词评分可以逐批读取并有界挑选 topK。
2. 复用探索接口已有数据库分页，减少每次页面读取全量研究范围 ID 和历史分析 JSON membership。使用 JOIN/EXISTS 和集合计数处理 dataset / research / selection 三种检索范围；冻结选择按固定排名读取，严格保留覆盖率、集合指纹、引用权限和研究范围确认行为。
3. 语义检索仍使用现有精确排名和 pgvector。将模型、维度、文本哈希、非零向量及索引覆盖校验下推 SQL，向量排名在数据库完成，混合模式保持现有 RRF、并列顺序和 500 候选语义。仅加载最终页面或必要候选数据。当前库已发现针对 1024 维模型的局部 HNSW 表达式索引，仓库迁移及当前通用查询未明确保证使用它。先以 `EXPLAIN (ANALYZE, BUFFERS)` 选最少必需索引，不能用 ANN 近似排名直接替换既有精确结果。
4. 同步能力 API/MCP 的 dataset 来源复用数据库路径。外部显式 `records` 和独立 `patentcompass_core` 的普通对象接口保持兼容。对于需要返回完整向量/记录的已有能力，优化序列化和迭代，保留返回合同。对话工具计数、查询合并和图表下钻只取所需字段。

**验收**

- 用同一 520 样本和 20k 数据做原实现与新实现的固定查询对照，包括字段/关键词/语义/混合、空结果、相同日期、最后一页、旧 cursor、所有范围和冻结选择。总量、候选数、ID、顺序、分页、证据、公开号和过滤语义 100% 一致。
- 字段 `limit=50` 单次物化 <= 51 个申请对象及当页公开关联数据；不在 API 启动一个全量 ORM 列表。典型 20k 单请求 API RSS 增量 <= 64 MiB，记录序列化另计。
- 20k 暖态 3 会话实测字段 P95 <= 1 s、关键词 <= 2 s、语义/混合本地处理 <= 3 s，重任务运行时符合第一章目标。保留索引缺失/模型未配置错误及关键词回退说明。
- 查询计划与新增索引须有前后对比，迁移及索引建造的 CPU、内存、磁盘峰值单独达标，保持数据与历史快照。

**验证入口** `api/tests/test_data.py`、`test_core_patents.py`、`test_exploration_search_scope.py`、`test_intelligent_search.py`、`test_patent_message_references.py`、`test_api.py`、`test_capabilities.py`、`test_mcp.py`，前端 `web/tests/explorer-search.test.mjs`。

### P0 / 阶段 3 · 全量统计、索引、导入与持久化内存

**改动范围** `api/app/data_service.py:64-99,244-274,305-355`、`study_evidence.py:256-259`、`chart_service.py:124-165`、`merge_service.py`、`jobs.py:130-160`、`capability_service.py:75-116,154-173,259-265,347-385`、`api/patentcompass_core/parsing.py`、`statistics.py`，及必要的数据访问层。

1. 统计尽可能以数据库按申请级计数、年份/标签/申请人等维度聚合，JSON 多值按每件申请内去重展开。使用精简投影与流式分批消费维护图表成员 ID、申请人国家和地域口径、代表专利、公开记录与质量信息。无需保留一份完整 ORM 对象及另一份完整领域记录。保留全量多标签计数和下钻，不截断分析结果。
2. 语义分析仍覆盖每一条入选记录，按现有缓存、抽取、归并和成员持久化规则限制批次驻留；不能全量保留多份摘要、向量或模型输出。Embedding 已有分批请求，进一步按稳定 ID 只取 `id/title/abstract` 等必要字段，批量检查现有哈希和已完成批次，保留模型/批次检查点和恢复机制。
3. 异步 HTTP/MCP 的数据库来源请求只持久化版本 ID、冻结范围、成员/不可变选择指纹及必要的参数，worker 分批解析。历史任务旧 records payload、直接 records 输入及原 200/202、run_id、结果格式兼容。后台处理模型 I/O 时释放可安全释放的 session，结果以有校验的短事务保存。
4. 导入/增量合并按批次解析、写入 staging 或事务内批量持久化，减少旧申请、公开和新版本同时驻留内存。检查点使用分块或持久化引用，兼容已存在的大 JSON 检查点及旧任务恢复。保留实际原始文件、Excel 行号、公开多条记录、质量/冲突详情、人工冲突选择、原子发布和失败全量回滚。大文件上传、读取及SHA 校验可分块完成，现有 20 MiB 文件上限、幂等、错误合同不变。测试最大尺寸压缩 Excel 的解压峰值及 `.doc` 转换文件链路。
5. 归档空间与资源监控包含 TOAST 大 JSON、临时 SQL 磁盘和导入中间数据。只有可重建的中间文件和缓存按策略清理，保留历史成果、引用关系和恢复所需检查点。

**验收**

- 对照现有独立统计及原始数据，申请总量、共同申请人全计数、多 IPC、国家来源、矩阵、主题成员、所有图表下钻 ID、代表专利和证据 100% 一致。业务缺失信息继续明确展示。
- 20k 全量确定性统计独占执行 <= 20 s，worker RSS 峰值增量目标 <= 180 MiB，并符合整机门槛。完成缓存/无缓存语义分析、20k 向量索引及重跑故障恢复，无漏项、异步任务 payload 无重复整库记录。
- 20k 导入和增量合并完成，真实规模源文件含多公开、重复、非法行、冲突内容时保留与原功能一致的结果和错误。20 MiB 上传限制仍被执行，大工作簿在测试数据约束下能够完成且无 OOM。输入失败、取消、重试均通过。
- 真实 520 样本及其 526 条公开关系（以恢复数据版本校验为准），新旧对照一致。20k 全量分析使用受控模型回放完成容量验收，另选择实际数据和已配置外部服务验证真实模型工作流；两类证据分别报告。

**验证入口** `api/tests/test_data.py`、`test_semantic_performance.py`、`test_hybrid_classification.py`、`test_semantic_charts.py`、`test_study_evidence.py`、`test_materials_merge.py`、`test_core_analysis_composition.py`、`test_jobs.py`、`test_capabilities.py`、`test_extension_api.py`、`test_mcp.py`。

### P1 / 阶段 4 · Word 报告、图表渲染与导出文件

**改动范围** `api/patentcompass_core/rendering.py`、`rich_rendering.py`、`api/chart-renderer/render.mjs`、`api/app/report_service.py:397-436`、`report_document_service.py:53-67`、`files.py:18-37`、`api/patentcompass_core/documents.py:60-76` 以及报告回归测试。

1. 继续支持原单图渲染公开接口与 renderer callback，引入报告级批量 manifest。每批建议最多 16 张图，单 Node 子进程内逐图生成 SVG/PNG，逐图 dispose 并写磁盘，返回检查点后退出。校验每批内存、超时、取消和异常恢复，冷图 20 张最多启动 2 次 Node。保留 LibreOffice `.doc` 转换和中文字体，导出、导入、转换共享重任务限制。
2. 冻结图表配置、输出尺寸、打印变换、字体布局及 renderer/ECharts/Sharp 版本作为磁盘缓存内容键；使用原子写入和内容校验，设置可配置容量（例如 128 MiB 起测）及淘汰策略。缓存命中也执行现有访问权限和报告资产 SHA 校验，丢失缓存时按原冻结快照渲染，报告资产和已导出文件完整保留。
3. 内部 DOCX 导出直写临时路径，分块计算 SHA 并安全持久化，减少 `BytesIO -> bytes -> 文件` 重复拷贝。独立 core 的 bytes 接口保持兼容，已有 FileResponse 下载和同任务重试导出复用继续可用。

**验收**

- 对相同含 10 张及 20 张图的普通/富文本导航报告分别执行至少 5 轮冷、热测试，冷 20 图 Node 启动次数 <= 2，热 20 图内容键相同则 0。记录耗时、RSS/cgroup 峰值、缓存命中率；冷 P50 较基线下降 >= 30%，峰值不高于基线且整机门槛通过。
- 按 Word 结构对比标题、正文、表格、目录、编号、引用及冻结图表；逐页检查典型中文报告、技术树、热图和流程图。所有历史版本可读、可导出，报告修改后正确命中未变图表或重新渲染变化图表。
- 缓存损坏、缺失、权限校验、导出取消、worker 中断和任务重试全部验收。现有 `.docx`、`.doc` 资料处理及 Word 下载合同保持完整。

**验证入口** `api/tests/test_core_reports_rendering.py`、`test_rich_report_export.py`、`test_report_operations.py`、`test_report_images.py`、`test_report_version_reads.py`、`test_reports.py`。

### P1 / 阶段 5 · 前端状态刷新与 SSE 请求合并

**改动范围** `web/src/lib/api.ts`、`web/src/components/workspace.tsx`、`workbench.tsx`、`chat.tsx`、`report-editor.tsx`、`shared.tsx`、`project-library.tsx`，`api/app/main.py:457-500,832-893`、`conversation_notices.py`。生产 Next 配置在阶段 1 完成。

1. 稳定/历史资源停止周期轮询，按项目、附件解析和 run 实际状态刷新，focus/reconnect、显式写入和版本变更继续触发精确失效。同一 run 使用共享查询 key/订阅，移除重叠的任务状态请求。后台隐藏管理区时减少无效轮询，保留编辑草稿、导航和状态恢复。
2. 精简 SSE 的空轮。活跃事件到达时按现有约 250ms 节奏读取，无事件时自适应退避到 1-2s，收到新事件立即恢复。心跳 15s。保留序号、`Last-Event-ID/after`、活动/回答增量、等待确认、终态、取消和断线补读合同。首轮复用现有数据库事件模型，无需引入新消息系统。
3. 通知空闲状态 15-30s、有活动任务 5s；聚焦、操作和跨标签提示即时刷新。如果重复查询仍开销明显，再用低成本 revision/ETag 判断，保留未读、锚点、跳转和准确通知。报告库批量获取当前采用报告版本，数据集目录避免 N+1，完整历史详情继续按需加载。

**验收**

- 同一典型空闲页面至少观察 5 分钟，周期 GET <= 6/min，相比基线降 >= 70%。稳定附件、终态 run、冻结历史资源周期请求为 0；未读跨端通知空闲 <= 30s、活动 <= 5s。
- 空闲 SSE 每条连接数据库查询 <= 2/s，活跃事件保存至 UI 显示 P95 <= 2s，断线兜底 <= 5s。连续增量、重连、切页、恢复无丢失和重复。
- 对话流式回答、待确认卡片、失败和取消展示、附件解析、报告插图、编辑草稿、历史报告、跨端版本冲突、运行管理返回原视图全部通过真实浏览器验证。
- 同域 JSON、上传、Word 下载、SSE 和 MCP 接口在生产代理环境通过传输回归。报告导出二进制内容和 Content-Disposition 正确。

**验证入口** `api/tests/test_api.py`、`test_chat_streaming.py`、`test_conversation_answer_versions.py`，`web/tests/analysis-conversation.test.mjs`、`message-stream.test.mjs`、`management.test.mjs`、`workspace-navigation.test.mjs`、`report-document.test.mjs`、`report-selection.test.mjs`，以及前端完整 `typecheck/test/build` 和现有 HTTP smoke。

## 5. 功能完整性回归矩阵

单项性能达标后需再通过以下端到端业务，禁止以无法访问入口、跳过原数据或失去历史可追溯性换取资源收益。

| 业务 | 必验内容 |
| --- | --- |
| 项目与范围 | 创建、编辑、删除项目，数据绑定，范围编辑与确认，旧研究/冻结范围，引用关系和版本冲突校验 |
| 数据和材料 | Excel 导入、追加合并/冲突确认、质量报告、`.doc` 和 `.docx` 资料、来源行、原文件、上传与下载 |
| 检索 | 字段、关键词、语义、混合及自动模式，全数据、研究范围、固定检索结果内的独立搜索，分页、总量、排序与原文下钻 |
| 分析 | 无模型确定性统计、全量语义分类、图表、主题矩阵、趋势/主体/IPC、分组及证据、图表修改与历史分析快照 |
| Agent 对话 | 路由、流式正文、工具执行链路、范围/研究归属确认、重新生成、消息历史/引用、联网证据和产物链接 |
| 研究和报告 | 候选方向、布局路线图、新研究、旧研究修改、生成、分节恢复、正文编辑、版本比较、采用、恢复、指定历史版本 Word 导出、图示和插画 |
| 能力接口 | `/api/capabilities`、`/mcp/`、独立 core 与可迁移 Agent 入口，HTTP/MCP 契约、显式 records、数据集来源、模型缺失错误 |
| 任务治理 | `queued/running/waiting_input/succeeded/failed/cancelling/cancelled`、取消、重试、检查点、租约恢复、幂等、运行管理、通知 |
| 部署与数据恢复 | 健康检查、停机重启、备份恢复、同源访问、代理上传下载与流式传输、旧存储卷和旧任务可读 |

现有自动化测试命令（在开发机或 CI 执行，避免目标生产机器承担构建和全量测试负载）：

在 `api/` 目录执行以下两条命令，现有集成测试使用单独的 PostgreSQL 测试库。

```bash
uv run --frozen python -m pytest -q
uv run --frozen alembic check
```

在 `web/` 目录分别执行以下命令。

```bash
pnpm test
pnpm typecheck
pnpm build
```

在隔离 2C2G 生产镜像验收实例上，先跑无付费模型的 smoke，再跑真实模型闭环。运行前确认测试基地址和数据版本，模型脚本会产生实际调用费用。以下地址代表从测试网络可访问的 API，生产同源传输还需经正式反向代理单独测量。

```bash
uv run --project api --frozen python scripts/smoke-test.py --base-url http://test-host:8000
uv run --project api --frozen python scripts/capability-smoke-test.py --base-url http://test-host:8000
```

实际模型、完整前端数据及恢复验收使用 `scripts/model-smoke-test.py`、`scripts/builtin-agent-smoke-test.py`、`scripts/frontend-data-smoke-test.py --executor celery --include-doc`、`scripts/frontend-runtime-smoke-test.py`、`scripts/portable-agent-smoke-test.py`、`scripts/failure-smoke-test.py`。根据各脚本 `--help` 传入测试实例、真实数据版本及 timeout。容量测量通过常规 Celery 入口执行，不能用绕过队列的 oneoff 或 exec 模式代替正式验收。

## 6. 整机压测与验收证据

| 场景 | 负载设置 | 必须记录 |
| --- | --- | --- |
| A0 冷启动与空闲 | 备份恢复 + 首次迁移，15 分钟 | 健康、启动耗时、宿主 CPU/可用内存、进程数、容器工作集 |
| A1 正常交互 | 真实 20k 版本，3 会话，聚合 5 RPS，30 分钟 | P50/P95/P99、错误率、连接数、空闲页面 GET、SSE SQL、返回一致性 |
| A2 独占任务 | 逐次运行 20k 导入、合并、索引、确定性统计、全量语义分类、20 图 Word 冷/热及 `.doc` 转换 | 任务等待/执行耗时、峰值 RSS/cgroup、处理数、模型请求数、Node 启动数、产物校验 |
| A3 并发混合 | 3 个重任务同时提交，持续 A1 普通访问，包含活跃 SSE | 实际重并发、最长排队、状态、普通响应延迟、重试及任务公平性 |
| A4 队列和故障 | 50 个任务含短/长、取消、待确认、worker/Redis 故障重投 | 消息重复界限、租约恢复、完整任务与产物、旧检查点、无双发布 |
| A5 持续运行 | 至少 2 小时，多轮检索、重任务、导出、失败恢复和服务重启 | 1 秒间隔宿主/容器监控、CPU、swap、OOM、RSS 漂移、PG/Redis 状态、文件一致性 |
| A6 扩展边界 | 50k 合法测试数据版本及历史版本 | 内存、耗时、磁盘和容量拐点，记录扩展容量，不作为 20k 正式功能通过的替代依据 |

采集方法保持一致，使用系统自带或已有工具，如 `free`、`vmstat 1`、`docker stats`、cgroup v2 中 `memory.current` / `memory.peak` / `memory.events`、`pg_stat_activity`、`pg_stat_statements`（仅在验收库配置）与 `EXPLAIN (ANALYZE, BUFFERS)`。使用客户端脚本从另一台机器产生 HTTP 压测请求，避免把负载生成器算入应用服务器预算。

原始证据建议保存到 `storage/acceptance/2c2g-<commit>-<timestamp>/`，至少包含 `environment.json`、`metrics.csv`、`requests.jsonl`、`task-results.json`、`correctness.json`、典型 Word 文件和 `result.md`。每次报告标明基线/优化后 commit、数据版本/规模、实际镜像、VM 参数、温冷缓存、是否外部模型、是否通过及失败证据。外部模型回放与真实调用分别归档。

执行阶段 1-5 时每阶段先运行复现用例，再实现最小改动，定向测试和容量场景达标后形成独立提交。全部完成后对同一最终提交执行完整功能回归和 A0-A5。阶段通过及单项自测不能直接替代最终整机发布门槛。

## 7. 上线顺序与回退

1. 在独立生产候选环境通过所有发布门槛，固定 Git commit 和镜像 digest。目标机停止旧任务派发并等待执行中的任务安全结束或按既有取消/恢复机制处理，备份 PostgreSQL 与共享 storage，保留旧生产镜像及配置。
2. 完成数据库迁移和必要索引后启动数据库、Redis、API、worker、Web 和反代。检查 `/health/live`、`/health/ready`、实际 enqueue/执行、报告历史下载、MCP、SSE 和浏览器访问。
3. 在真实 2C2G 目标机重复空闲、普通交互及至少一轮受控重任务，达到宿主内存和功能门槛后才公布服务入口。
4. 如果出现 OOM、业务语义差异、数据丢失、不可恢复任务或绝对性能标准失败，停止发布。配置问题先回退至已验收版本；数据库变更按已验证的兼容迁移或备份恢复方案进行回退。不可兼容迁移前，必须在独立环境完成备份恢复演练。

## 8. 优先级与交付节奏

| 顺序 | 阶段 | 估计工程量（人日） | 交付判定 |
| --- | --- | ---: | --- |
| 1 | 基线与数据固化 | 0.5-1.5 | 可重复测量基础 |
| 2 | 生产部署、任务并发与连接 | 2-4 | 空闲开销下降且持久化任务稳定 |
| 3 | 检索/分页及同步能力路径 | 2-4 | 真实 20k 稳定检索且排名与集合一致 |
| 4 | 统计、索引、导入和合并 | 3-6 | 20k 真实全量工作流符合整机内存门槛 |
| 5 | 图表批渲染和文件导出 | 2-3 | 指定版本 Word、缓存和中文报告验收 |
| 6 | 前端和 SSE | 1-3 | 空闲请求、数据库查询下降且实时交互完整 |
| 7 | 最终整机验收与恢复演练 | 2-3 | 最终提交在 2C2G 上通过 A0-A5 与全部回归 |

按单人串行估算约 12.5-24.5 个工作日，检索、图表和前端定向优化可并行。实际周期取决于基线差异、已有历史数据兼容情况和外部模型测试时间。阶段 1 适合尽早交付生产候选配置，部署承诺必须等待最终完整验收。
