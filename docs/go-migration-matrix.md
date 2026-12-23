# Go 迁移矩阵

| 命令 | Go 状态 | Python 兼容边界 |
| --- | --- | --- |
| brief/tasks/task-status | 已有 | 旧格式和项目适配仍由 Python 校验 |
| inspection/dependency-graph/integration-plan/drift-diagnosis/replan/integration-queue | Go 只读入口已建立 | 精确 Git 漂移和 issue 投影暂由 Python 提供 |
| plan/activate/bind/claim/review/blocked/resume/done | 部分迁移 | 通用入口默认走 Go 工作流。显式 Python 和项目适配仍保留，项目验收只能从项目入口执行 |
| integration-prepare/apply/confirm | 已迁移 | Go 在交付锁内校验基线、净增量、冲突和重复应用。confirm 只补记已完整应用的中断结果 |
| deliver (agent) | 已迁移 | Go 持有交付锁并执行已核准命令，无命令时核实历史起点并应用缺失增量。项目交付仍由适配器处理 |
| receipt | 已迁移 | Go 处理结构化回执，桌面采集仍是外部边界 |
| fork/resolve-fork/retry-fork/handoff | Go 核心已有等价事务 | 当前兼容入口保留 Python 桌面桥适配，避免在未知桥回执时重复创建或接班 |

2.0 候选的 `health`、`assurance` 两条入口均可用。离线 `compare`、`lessons`、`resource-preview` 和 `resource-shadow` 由通用入口调用 Go，项目适配器仍掌握本项目最终验收。实际生效范围见[试点边界](v2-pilot.md)。

本阶段 Go 只读入口保持旧台账可读，不删除 Python。桌面桥相关命令完成桥协议回放后再移除兼容入口。
