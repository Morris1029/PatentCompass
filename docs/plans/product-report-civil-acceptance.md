# PatentCompass 产品体验与导航报告验收记录

基于 main bf8740b（上一提交 5ead715），在现有工作区未提交状态验收。所有可交付样本均为合成数据，无法证明真实行业结论或完整 AI 报告质量。保留原有 web/AGENTS.md、web/.npmrc 和 docs/report 下用户 Word 文档。无提交、推送或部署。

## 复现环境

- 前端 http://127.0.0.1:3000/ 和后端 8000 已运行。初始数据库未监听，pytest 连接超时。用 docker start patentcompass-dev-postgres-1 patentcompass-dev-redis-1 恢复原开发服务，项目列表返回 200，0.094 秒。未启动共享 worker，未改变持久化配置。
- 浏览器通过实际页面提交。参照 scripts/frontend-data-smoke-test.py 的 execute_fresh，仅针对本轮 HTTP 创建的 queued 任务调用 app.jobs.execute_run，在该进程将 llm、embedding、image 的 base_url、api_key、model 设为空。任务耗时为执行函数时间，不含人工调度。没有验证 Celery 常驻消费或真实模型。已有三个验收脚本涉及固定领域样本或真实模型，未整套运行。
- 初筛只检查目标文件，通用范围及版本测试间接加载了无人机示例。发现后停止使用，替换为独立合成民用工作簿，重新执行。初始结果不计入最终成绩。
- 本地证据目录 storage/acceptance/civil-water-qa-01/。保留三个合成项目（含一个未绑定空项目），一份 synthetic-energy.xlsx、12 条合成申请及其报告。两次创建操作的自动等待超时，随后经项目列表确认落库。未删除验收数据。

## 验收矩阵

|优先级|用户路径和复现条件|本次结果|
|---|---|---|
|P0|新建项目，导入 Excel，预览并确认采用|原 API 对未指定名称的文件套用固定领域标签。改用文件名，保留显式名称。仅核对本次新数据集 ID、来源和 SHA256 后修正标签。首次导入执行 4.16 秒，12 件。新命名规则经隔离数据库测试。|
|P0|检索余热回收或循环水过滤，预览范围、确认、刷新|从同一数据版本分别命中 4 件，确认前保持 12 件，确认后各自范围为 4 件。未建向量时提示回退关键词。|
|P1|无模型时生成态势分析|对话任务 1.68 秒后 MODEL_NOT_CONFIGURED。无研究版本项目可用“仅统计（无需模型）”。工业节能 2.06 秒，循环水过滤 1.83 秒，原文可追溯。研究版本已有时保持原对话路径。|
|P1|顶部查看报告、研究读取 503、刷新、跨项目、390 像素宽|原来重复报错并持续显示加载中。修复后手动重试恢复指定研究，移动端无顶部横向溢出。侧栏仍打开当前采用报告。只读 Chromium 脚本通过，5.44 秒。|
|P1|通过报告页生成统计简报|工业节能 2.28 秒，循环水过滤 1.69 秒。后者使用新版模板，标明固定集合、计数单位、并列结果及限制。单一 IPC 只有表格。没有把低频分类解读为机会。|
|P0|编辑第 1 版，未保存时导出，保存并回查|未保存时禁用导出，保存 2.42 秒。历史只读，再次指定第 1 版导出，请求与结果均为 c65e2cba-a49e-4dc6-9b63-c11d98e85c41。第 2 版 ca087e90-e7fa-4407-a1c9-bf1656ba29ec 独有新增的验收说明，Word PDF 文本检查一致。|
|P0|百分比热力图导出|原先强制件数及零下限。修复后保留 50% 至 90% 的冻结图例。sample.docx 为独立合成排版样本，3 页含封面、目录、热力图。|
|P1|指定版本 Word 实渲染|本机 Word 只读打开并导出 PDF。原 energy-v1 来源落到下一页。修复后 v1-fixed 为 4 页 3 图，v2 为 8 页 3 图，water 为 4 页 2 图。导出任务分别 8.55、8.42、6.82 秒。旧报告保留原文字，不追改。|
|P2|信息层级与反馈|显示数据版本短号、固定件数和研究版本。未引用来源时不显示误导性的零计数。提交导出时禁用重复点击。非对话任务重试跟进新任务 ID，未做真实任务失败再重试的全链路验证。|
|待验|真实民用数据、研究方案、动态大纲、完整 AI 报告与多领域泛化|未调用付费生成，未做真实数据质量评分。未验大数据性能、并发编辑冲突与长期中断恢复。|

## 可复查入口

- 循环水过滤新版统计简报 http://127.0.0.1:3000/?view=report&project=121e74ff-7fd6-48c3-a448-3a32b94a4cfe&version=de441e63-eb1e-44c4-ae85-e92a5a2617fd
- 工业节能历史版 http://127.0.0.1:3000/?view=report&project=c27cf91b-89d0-4f1e-becf-f10519639932&version=c65e2cba-a49e-4dc6-9b63-c11d98e85c41
- 工业节能编辑版 http://127.0.0.1:3000/?view=report&project=c27cf91b-89d0-4f1e-becf-f10519639932&version=ca087e90-e7fa-4407-a1c9-bf1656ba29ec

## 复跑命令（项目根目录，PowerShell）

```powershell
Push-Location web
node --test tests/analysis-conversation.test.mjs tests/workspace-navigation.test.mjs tests/exploration.test.mjs tests/explorer-search.test.mjs tests/report-document.test.mjs tests/research-strategy.test.mjs tests/research-overview.test.mjs
node node_modules/typescript/bin/tsc --noEmit --incremental false
Pop-Location
Push-Location api
.\.venv\Scripts\python.exe -m pytest -q tests/test_exploration_search_scope.py tests/test_rich_report_export.py tests/test_report_document.py tests/test_report_version_reads.py --tb=short --maxfail=1
Pop-Location
$env:PW_PATH=(Get-Item 'E:\environment\nodejs\node_cache\_npx\*\node_modules\playwright-core' | Select-Object -First 1).FullName
$env:PW_BROWSER="$env:LOCALAPPDATA\ms-playwright\chromium_headless_shell-1223\chrome-headless-shell-win64\chrome-headless-shell.exe"
node storage/acceptance/civil-water-qa-01/recheck.cjs
git diff --check -- web/src web/tests api
```

前端 40/40（1.50 秒），类型检查通过。后端 39/39（25.70 秒），Alembic path_separator 弃用提醒一条。代码差异检查无空白错误。浏览器脚本依赖本机缓存与上述合成项目，不改业务数据。

## 阶段评价

本轮用可核查项计分，每项通过得 1 分，尚未验证得 0 分。只用于表示验证覆盖。
1. 基线 3/4。已核对工作区、服务、浏览器，未复跑所有历史脚本。
2. 产品路径 5/6。通过导入、检索隔离、确认刷新、报告恢复、跨项目。未验证真实异步任务重试。
3. 报告 4/6。通过范围及数值、限制与来源、指定版本、Word 实渲染。未验证真实行业证据与 AI 动态章节。
4. 回归 3/4。通过定向前端、后端、浏览器。未验证多领域真实数据。
