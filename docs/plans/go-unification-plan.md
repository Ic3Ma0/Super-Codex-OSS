# Super-Codex Go 统一迁移计划

目标是在今天完成 Super-Codex 调度核心从 Python/Go 双实现迁移为 Go 单一实现，同时保持现有派发、worktree、交接、恢复、巡检、整合和验收行为。

## In scope

- Go 成为唯一任务状态、依赖、派发、恢复、巡检和整合规则的权威实现。
- 保留现有 SQLite 台账、事件、任务 ID、worktree、分支和历史回执。
- 迁移 Python 仍负责的命令和项目适配能力。
- 保留桌面工具调用边界，Go 输出结构化请求，由外部桌面工具执行。
- 用现有 Python 全量测试、Go 测试和 移动端适配项目 隔离回放验证行为一致。
- Python 只保留一次性迁移和对照工具，默认入口不再调用 Python。

## 已确认的现状

- Python 约 5,373 行，包含完整 CLI、桌面桥、复杂交付、修复单和兼容逻辑。
- Go 约 5,627 行，已经覆盖核心 CLI、黑板索引、查询、候选判断和部分状态事务。
- 两边目前各自包含部分状态和依赖判断，存在规则分叉风险。
- 当前完整 Python 回归为 139 项，Go 和 Node 测试已通过。
- Python 的核心入口为 `agent_dispatch/cli.py`，状态模型为 `agent_dispatch/state_model.py`。
- Go 的核心入口为 `agent_dispatch/search/core.go`，工作流为 `agent_dispatch/search/workflow.go`。

## 目标架构

```text
Go 核心
├── SQLite 台账与迁移
├── Run / Task / Dispatch / Message / Decision Gate
├── 生命周期状态机和 issue 分类
├── 依赖图、worktree 基线和整合锁
├── 派发、交接、恢复、巡检和验收
├── 幂等 request_id 与回执
└── JSON CLI 协议

外部边界
├── Codex 桌面工具负责创建和投递会话
├── 移动端适配项目 适配器提供项目规则
└── TypeScript 仅作为未来控制面 UI
```

## 迁移顺序

### 1. 固定行为契约

- 从 Python CLI 和现有测试生成命令、输入、输出、错误和台账变化清单。
- 为每个命令建立 Go 契约测试，先锁住旧行为再迁移实现。
- 明确 Python 和 Go 的差异，差异必须有迁移理由或修复记录。

### 2. 统一状态和数据模型

- 在 Go 中集中定义生命周期、依赖类型、issue 分类和状态转换。
- 增加 Run、Task、Dispatch、Message、Decision Gate 的稳定 ID 和关系。
- 现有 `state`、事件和历史回执只做读取兼容，不重新解释历史。
- 所有写入通过同一个 Go 事务入口，Python 不再写台账。

### 3. 迁移只读和巡检能力

- 迁移 `brief`、`tasks`、`task-status`、`inspection`、`dependency-graph`、`integration-plan`、`drift-diagnosis`、`replan`。
- 默认巡检只报告需要处理的事项，保留 `--all`。
- 对旧 移动端适配项目 台账做隔离回放，验证五类阻塞、重复计划、游标失效和已解决增量。

### 4. 迁移任务生命周期

- 迁移 `plan`、`activate`、`bind`、`claim`、`review`、`checkpoint`、`blocked`、`resume`、`cancel`、`withdraw`、`done`。
- 每个写请求统一使用 request_id，并记录 pending、completed、absent 三种结果。
- 重试只能复用原 request_id，禁止丢失回执后新建操作。

### 5. 迁移派发、交接和桌面边界

- Go 生成 `create_thread`、`fork_thread`、`handoff` 和补充消息的结构化请求。
- 桌面工具执行后把结果以结构化回执写回 Go。
- 迁移 `rollover`、`handoff reserve/offer/accept`、`resolve-fork` 和 `retry-fork`。
- 保留总指挥身份、工作树、基线和交接锁校验。

### 6. 迁移交付和整合

- 迁移 `integration-prepare`、`integration-apply`、`deliver` 和 `deliver --resume`。
- Go 统一执行范围、基线、净增量、冲突、交付锁和幂等检查。
- 在隔离 worktree 回放整合成功、冲突、主目录变化、重复令牌和中断恢复。

### 7. 切换入口并删除双核心

- `dispatch.py` 仅作为兼容壳，默认转发 Go。
- 禁止 Python 参与正常状态写入和业务判断。
- 所有测试改为以 Go CLI 为主，Python 兼容测试只覆盖迁移和旧台账读取。
- 完成全量回归后移除 Python 调度核心，保留明确命名的一次性迁移脚本。

## 验收标准

- Go CLI 覆盖当前 Python 默认入口的全部用户可用命令。
- 现有 移动端适配项目 台账不变，旧任务可以查询、恢复、交付和巡检。
- 现有 139 项 Python 行为回归迁移为 Go 契约回归并全部通过。
- Go 测试、Node 桌面桥测试和 移动端适配项目 隔离回放全部通过。
- 运行时不需要 Python 才能完成正常派发、恢复、整合和巡检。
- 任意一次中断、重复执行或回执丢失都能通过 request_id 得到确定结果。
- `core-status` 为 `ready`，主目录和 GitHub 版本一致。

## 风险和处理

- 一天内完整重写 5,373 行 Python 存在行为遗漏风险。处理方式是按命令簇迁移，每簇先契约测试再切换。
- 桌面桥调用属于外部边界，Go 先生成与现有工具兼容的请求格式，不把桌面逻辑混进状态机。
- 旧台账字段不完整时使用兼容投影，禁止凭空补写历史事实。
- 任何关键回归失败都保留 Go 分支和旧入口，停止切换，不覆盖主目录成果。
