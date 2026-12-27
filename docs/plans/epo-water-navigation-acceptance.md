# 第二轮验收 · 欧洲家用滤水装置三件公开申请

基线 main bf8740b 的首轮未提交工作区。验收产物和逐版核查脚本在 storage/acceptance/epo-jugs-02/。本次是三个真实公开摘要的小样本工程验收。没有核实全文、同族或法律状态，不足以作行业、产品性能或实施自由判断。

## 证据

欧洲专利局公布服务器原始 XML 的申请号、申请日、英文标题与摘要、申请人、完整 IPC 分类号和公开号组成 EPO-water-filters.xlsx。人工预选 8 份家用滤水器候选，5 份未取得可用英文摘要，未纳入。sources.json 保存 URL、SHA256 与工作表行号。采集时未导入联系人或详细地址。EP18150830.0 的 B220 申请日为 2014-03-17，未用编号前缀推算年份。

- [EP1892221A1 壶盖操作计数与信息显示](https://data.epo.org/publication-server/rest/v1.2/publication-dates/20080227/patents/EP1892221NWA1/document.xml)
- [EP3323789A1 滤材分隔、流路与滤芯到期指示](https://data.epo.org/publication-server/rest/v1.2/publication-dates/20180523/patents/EP3323789NWA1/document.xml)
- [EP4686501A1 可替换滤芯的啮合与密封](https://data.epo.org/publication-server/rest/v1.2/publication-dates/20260204/patents/EP4686501NWA1/document.xml)

## 验收过程

1. 保留首轮改动、项目和报告。起始可用内存约 1.82 GiB，按阶段串行执行。已有 1 个 queued 和 3 个 waiting_input，本轮未启动共享 worker。仅对隔离项目本轮已创建的明确任务号执行 app.jobs.execute_run。
2. Chromium 从项目库新建项目，第一次自动选择文件时误选 Word 资料入口，收到 422，未入库。改选 .xlsx 导入，耗时 1.84 秒。预览采用、填写范围、选择全部三件并确认固定集合。数据 89873f5e-2665-419f-8a06-91719dd82c75，范围 36dcba26-0ad2-4113-9251-c3dbb2a44177。
3. 经前端代理 POST /api/projects/b7c2e603-2fdf-440e-a8e6-855747946c1d/conversations 提交一次 auto 对话，semantic_mode=off。未测试“生成 AI 导航报告”按钮自身的路由。仅运行配置的百炼 deepseek-v4.1-flash-1214，禁用向量、图片、联网工具。请求为“请在本项目已确认的三件家用净水壶及滤水装置欧洲公开申请范围内完成专利导航研究，生成完整中文导航报告并导出 Word。仅使用当前项目的三个英文摘要及题录，禁止联网、图像生成、向量检索和语义分类。比较换芯提示、滤材流路和滤芯密封方案，说明各自证据、局限、反例与设计验证优先次序。样本为人工选择，不能推断市场趋势、专利有效性或技术空白。保留申请号及来源。”
4. 364c775b-7d45-4164-926f-8ec930119600 在大纲校验失败，17.8 秒。仅 1 个检索命中而冻结证据共 3 个，示例固定写了 3 个案例。改为按可用键生成大纲提示，缺少案例时只补充同一小样本冻结证据。586a119a-2a5a-4396-a5a8-a2daf23ffca7 延续原草稿，28.4 秒后因手写统计数被拒。改进校验反馈，未降低标准。a987f2af-12d9-426d-ac12-416f5f99f01a 继续原章节，34.8 秒后成功发布。前三个任务均使用同一份报告的累计限额。
5. 18 次请求，模型事件累计输入 34943、输出 6651 token。按[百炼北京区价格](https://help.aliyun.com/zh/model-studio/model-pricing)忙时 2 元和 8 元每百万 token 估算为 0.123094 元。缓存、闲时与免费额度会影响实际账单，不再发起付费调用。
6. 第 1 版 AI 原稿包含动态大纲、分节写作、审稿、实施建议和来源索引。未产出独立布局计划，生成后通过浏览器逐版手动导出。第 2 版通过产品修订 API 校订文本和表格。第 3 版仅通过图表样式修订和报告修订 API 更换年度图，版本链完整。这是同一份报告的三个版本，不能当成三轮独立模型通过。

## 报告与质量评分

|版本|信息充分|证据支持|分析深度|图文一致|表达排版|合计|Word 实测|
|---|---:|---:|---:|---:|---:|---:|---|
|[AI 原稿](http://127.0.0.1:3000/?view=report&project=b7c2e603-2fdf-440e-a8e6-855747946c1d&version=c88827da-716d-49a7-b5ea-66da80148b78)|3|2|2|2|3|12/20|epo-v1.docx，12 页 3 图，7.87 秒|
|[助手校订](http://127.0.0.1:3000/?view=report&project=b7c2e603-2fdf-440e-a8e6-855747946c1d&version=c85362ba-a2c6-49c7-89f7-6dd6a97efd6a)|3|4|3|3|3|16/20|epo-v2.docx，10 页 1 图，4.19 秒|
|[最终校订](http://127.0.0.1:3000/?view=report&project=b7c2e603-2fdf-440e-a8e6-855747946c1d&version=87a10823-fc8e-48ca-b367-25b3486a2e63)|3|4|3|4|3|17/20|epo-v3.docx，10 页 1 图，4.23 秒|

按方案各项 0–4 分的自评，未经过行业专家复核。原稿未达标。壶盖操作计数不能直接推出换芯提醒，三年各 1 件不存在独有峰值，且原稿把“不能推断市场趋势”误判成年度研究。校订后区分设计主张、可验证条件与证据缺口，同频 IPC 与署名用表格，缺年改为独立柱形。样本覆盖有限、缺少实测数据和权项核查，若干页面留白偏多。最终版仅在限定的摘要核查任务内达标，不能据此认定自动生成质量稳定达标。

三个版本均在 Chromium 检查报告入口及导出请求，用本机 Word 实际生成同名 PDF 和逐页 PNG。verify.py 对照显示接口与报告正文、Word XML 和来源。各版 95、102、102 个文本片段均能定位，三段英文引文均匹配官方原文，申请号、来源行、图版本和值相符。片段匹配不代表逐像素或完整顺序验证。

## 修复、回归及边界

- api/app/conversation_report.py、navigation_writer.py、navigation_chapters.py 和 api/patentcompass_core/charts.py 修复小样本案例供给、提示与校验、否定目标、并列年度、地域和覆盖提示、IPC 表格以及缺年图形。未回写历史快照。
- api/tests/test_civil_navigation.py 为独立民用测试，6/6 通过。用原草稿冻结步骤在内存重放 compose 与 chapters，得到 10 个章节节点和 1 图。此重放曾发现 IPC 分支括号错误，已修正并增加功能测试。后续提示和图表改动未再次付费完整生成。
- 串行复跑命令，项目根目录：
```powershell
Push-Location api
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_civil_navigation.py -v
Pop-Location
api\.venv\Scripts\python.exe storage/acceptance/epo-jugs-02/verify.py
git diff --check -- api/app/conversation_report.py api/app/navigation_writer.py api/app/navigation_chapters.py api/patentcompass_core/charts.py
```
- 未验多领域真实数据、高并发、常驻队列和大样本。保留当前数据与版本，不提交、不推送、不部署。
