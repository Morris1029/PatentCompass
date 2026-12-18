# Direct Research Strategy Implementation Plan

**Goal:** 根据当前检索专利、研究目标和确认范围生成并保存候选方向与布局路线，完整语义分析保持可选。

**Architecture:** 复用 `patent-research-strategy`、`save_research_strategy` 和版本化分析视图。对话区分方案生成与统计分析，方案生成仅在需要时建立确定性统计底稿，完成条件必须包含已保存的方案。复用同一对话、范围及数据版本的近期检索原文。

**Tech Stack:** FastAPI、SQLAlchemy、pytest、Next.js、React、Node test。

## 1. 对话生成和保存

- 修改 `api/app/conversation_routing.py`、`api/app/orchestration.py`、`api/app/agent_runtime.py`，区分 strategy 意图，禁止其自动进入全量分类，并校验方案产物。
- 更新 `api/patentcompass_agent/BUILTIN_RUNTIME.md`、`SYSTEM_PROMPT.md`、方案 Skill 和规划提示；生成建议必须结合研究目标和相关原文，没有分析时先建立统计底稿。
- 验证：`api/tests/test_research_strategy.py` 覆盖已有统计、尚无分析、研究绑定、原文复用、错误产物和可选语义分析。

## 2. 工作台入口

- 修改 `web/src/components/workbench.tsx`、`web/src/lib/analysis-conversation.ts` 和统计空状态说明。
- 允许从尚无分析或旧 unavailable 视图直接发起模型方案生成；完整语义分析显示为可选。
- 验证：前端行为测试覆盖两个视角的空状态、生成请求和已保存结果。

## 3. 最小验证

- 后端运行方案、对话路由及语义分析相关定向测试。
- 前端运行相关测试和 `pnpm typecheck`。
- 检查本轮修改差异；保留已有工作区改动，不提交、不改变历史报告或无关运行任务。

## 验证结果

- 相关后端用例 81 项通过；最后修订后方案定向 9 项复测通过，包含无分析／已有统计、绑定研究／普通对话、单条原文读取及跨数据版本拒绝。
- 相关前端行为用例 23 项及 `pnpm typecheck` 通过，覆盖旧 unavailable、无分析、空方案、已保存方案和检索对话续接。
- 真实模型通过原始消息 API 完成验收：35 条 landing 范围内的专利，结合“进入无人机飞控行业”目标生成 2 个候选方向及阶段路线，两个视图均为 ready，未创建全量语义任务。临时项目已清理，共享数据保留。
- 真实验收中发现单条专利读取被通用权限校验误拒绝；改为核对本轮固定数据版本，再由能力层校验数据集所有权，新增正反向回归。
- 本地 worker 已加载最终代码，API 就绪和前端均为 HTTP 200。未提交或推送。
- 验收记录：`storage/acceptance/direct-strategy-20261116/result.json`。
