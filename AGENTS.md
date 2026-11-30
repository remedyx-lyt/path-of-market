# 项目开发约定

- 先读 `README.md`、`docs/current-state.md`、`docs/task-board.md` 和相关任务说明；沿用 React → FastAPI（Agent 与本地存储） 的职责与 M0 → M1 → M2 → M3 顺序。
- 用户要求：Agent 的会话、上下文、工具协议、循环、压缩、恢复等核心机制，先核对成熟开源实现或供应商官方文档。优先参考 Pi、Claude Code 等已有实践；在 `docs/agent-design-decisions.md` 记录来源、采用的机制、适配理由与实际状态，不凭印象自创整套框架。
- 区分通用机制、某个项目的实现选择、本项目的业务适配。参考源码不等于必须引入整个依赖；直接复用第三方代码时保留许可证和来源。
- 会话采用 JSONL 追加事件的方向：消息/工具结果逐条记录，节点带 `id`、`parentId`，上下文取当前分支；当前存储与恢复约定见 docs/backend-compatibility.md；机制依据见设计决策文档。不能把工具缓存或一次性返回值写成“会话记忆已完成”。
- 产品用户提供研究对象、问题与时间即可；公开年报应由系统自己查找下载，上传文件是补充。不能以开发者手工准备 PDF 或写死链接代替自动发现验收。
- 用户要求本次选定的所有研究资料默认完整阅读，适用于年报、季报、公告、研报、网页正文等。搜索摘要/关键词只用于发现和回查；长资料分批读并记录覆盖范围。严格区分发现、获取、解析、已返回原文和模型已阅读；受预算/权限/OCR 等限制时明确未读范围，不能宣称通读。
- 每次只完成当前明确任务，运行相关检查，更新进度和任务板，并保存本地 Git。密钥、PDF 缓存与私人研究结果不提交；不输出 `.env` 内容。
- 完成 Agent 核心更新后向用户提供学习交接：改了什么、为什么、程序中具体文件/入口、调用关系、已实现与待接线的区别、验证情况。新增工具逐个说明名称和用途，给可点击代码位置。
- 前端改动先读 `docs/design-style.md`。来源、工具调用和已实现状态必须真实。

## Agent skills

### Issue tracker

规格与任务票以本地 Markdown 存在 `.scratch/<功能名>/`（一张票一个文件）。See `docs/agents/issue-tracker.md`.

### Triage labels

使用默认五个分诊角色（needs-triage、needs-info、ready-for-agent、ready-for-human、wontfix），记在票文件的 `Status:` 行。See `docs/agents/triage-labels.md`.

### Domain docs

单一上下文：根目录 `GLOSSARY.md` + `docs/adr/`（按需由 grill-with-docs / domain-modeling 创建）。See `docs/agents/domain.md`.
