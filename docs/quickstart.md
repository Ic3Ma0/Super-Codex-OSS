# Super-Codex 2.0 使用指南

[返回首页](../README.md) · [调度手册](../GUIDE.md)

## 快速接入

### 接入总指挥 Skill

先取得可信的 Super-Codex 源码副本。以下示例假设两个仓库同级，放在其他位置时换成实际路径。

**免安装体验**　在要开发的项目里打开 Codex，直接发这段话。

> 请读取 `../Super-Codex/.agents/skills/super-codex/SKILL.md` 并按它检查当前项目。告诉我能用哪种调度方式、还缺什么。先不要安装、初始化、创建任务或发送消息。

**跨项目使用**　在 Super-Codex 仓库根目录运行以下命令一次。它为当前用户创建指向源码的链接，不向业务项目复制文件。先检查来源和技能内容，后续源码更新也会反映在链接中。

```sh
python3 -B .agents/skills/super-codex/scripts/install.py
```

在目标项目新开会话，用 `$super-codex` 选择技能。未显示时重启 Codex 或先使用免安装方式。参阅 [Codex 技能目录与链接](https://learn.chatgpt.com/docs/build-skills)。Skill 提供操作指引，构建核心、接入项目、启用智能路由和授权投递分别核实。

| 想做什么 | 可以直接对 Codex 说 |
| --- | --- |
| 检查环境 | `$super-codex 检查当前项目的接入、负责人和在办任务，只读。` |
| 首次接入 | `$super-codex 接入当前项目并担任总指挥。若已有负责人就保留现场。先不派单。` |
| 规划第一单 | `$super-codex 我想让用户从书架一步恢复阅读。先说拆分和验收思路，不写台账。` |
| 并行开发 | `$super-codex 请安排 Agent 实现书架入口和导入时的进度保护，允许派单和独立复核。合并后验证旧备份不会让阅读进度倒退，不发布。` |
| 继续打磨 | `$super-codex 请让原书架开发者修正长书名遮住章节的问题，沿用原单。` |

没有收到派单回执时，先查同一任务，避免再次提交。只想在某个项目使用时，可一直用免安装方式。

### 已经在用 Super-Codex

在目标项目的**主工作区**检查当前状态。仅在已安装配套智能启动器时使用以下命令。已有项目专用脚本时请沿用原入口，跳过初始化。

```sh
super-codex brief
super-codex route-status
```

查看当前写入版本用 `core-status`，已开通项目还可以用 `v2-status` 核对派发、审查和资源观察状态。

### 从源码开始

在已登录的 Codex 桌面会话中操作。需要 Git、Python 3.9+、Go 1.25+ 和 PATH 中的 Codex CLI。以下示例假设工具目录叫 `Super-Codex`，同级的 `MyBook` 是有首个提交的新 Git 仓库。在工具目录创建独立 Python 环境：

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -B dispatch.py upgrade
python -B dispatch.py core-status
```

确认 `state=ready`。切换到目标项目，保留同一个终端环境。后续命令使用源码入口，它同时处理智能路由和已校验的 Go 核心。单独编译的 Go 二进制不包含 Python 智能路由。

```sh
tool="$(pwd -P)"
cd ../MyBook
sc() { "$tool/.venv/bin/python" -B "$tool/dispatch.py" "$@"; }
"$tool/.venv/bin/python" -B "$tool/.agents/skills/super-codex/scripts/inspect_project.py" .
"$tool/.venv/bin/python" -B "$tool/onboard.py"
```

仅当项目标记为 `no_local_markers`、连接检查通过且你有权接入时执行以下步骤。已有项目先查原入口和负责人，不要覆盖原台账。

```sh
sc init
sc brief
"$tool/.venv/bin/python" -B "$tool/onboard.py" --enable
sc route-status
```

`init` 使用真实的 CODEX_THREAD_ID 登记总指挥。`--enable` 只登记当前空项目的目录和台账身份，不创建会话、不投递。确认 `enabled=true`。后续新开终端时重新设置 tool 和 sc。不要在在途任务中切换源码、重新克隆或修改注册文件。

### 桌面连接

- 本机实测 macOS、Codex CLI 0.179.0、App Server 0.180.0、websockets 13.1 和 15.0.1。其他平台或版本未做同等验证。桌面会话来源和沙箱字段变更时，工具可能停止派单。
- `codex app-server daemon version` 应返回 running。检查当前 PATH、登录和 CODEX_HOME 是否与桌面端一致。空的隔离目录不包含桌面连接。不要复制登录凭据或伪造会话 ID。
- 找不到 Python 依赖时检查是否在工具的虚拟环境中。Go 下载失败时检查模块网络；若测试调用 ps 被拒绝，在已授权的本机开发终端完成升级，不要跳过自测。
- 未连接时可以查阅文档和运行离线测试。已派单但结果不明时先查看原单，禁止盲目重发。源码指纹改变时保留原副本供在途任务完成，另行克隆新版本用于新项目。

## 第一次派单

以书架提示为例。把路径换成项目中的真实文件，验收条件同时写清预期效果和不能破坏的行为。

```sh
sc candidates --goal '给书架增加空状态提示' --scope src/library.py
sc plan shelf-empty \
  --goal '给书架增加空状态提示' \
  --accept '无书时显示「还没有书」，有书时列表不变' \
  --scope src/library.py
sc task-status shelf-empty
```

到这里仅登记计划。按 `route-status` 的结果选择下面一条路径。真实投递需要已登录的 Codex 桌面环境、可用的本机 App Server 和明确授权。Python 桌面连接需要 `websockets.sync.client.unix_connect`。

### 智能路由已启用

确认任务范围并获得授权后，发送刚才登记的任务。**下方命令会启动真实执行。**

```sh
sc send shelf-empty --wait 0
sc route-status shelf-empty
```

- `--wait 0` 让命令发出后立即返回。默认最多等待 90 秒。返回码 2 时先查看状态，避免重复发送。
- 已明确授权的新任务可以在 `plan` 时加 `--send`，省去单独的 `send`。涉及数据迁移等改动可加 `--risk high`。确实依赖另一项任务时用 `--after`。
- 高风险任务由独立审查者核对验收条件和实际差异。发现明确问题可退回原作者修正一次。第二轮仍未通过或证据不足时暂停交付。

### 标准调度

当 `enabled=false` 时，查看 `plan` 返回的 `route`。由总指挥通过 Codex 桌面工具完成会话选择与绑定。

| 返回值 | 下一步 |
| :--- | :--- |
| `reuse` | 核实空闲状态、原工作树和基线后复用原会话。 |
| `fork` | 按返回参数分叉相关会话，使用新工作树并凭预留票据绑定。 |
| `new` | 使用返回的启动词创建独立工作树会话，核对分支与提交后绑定。 |

详见[接单与并行开发](../GUIDE.md#接单与并行开发)和[桌面投递](../GUIDE.md#桌面状态和跨会话接续)。普通流程中的 `review` 登记提交与自测证据，独立审查需要单独启用。

### 如何确认完成

收到发送回执后，任务仍可能在执行。智能单的 `phase=accepted` 表示可以进入项目验收。负责人用 `deliver` 持锁整合，在最新主工作区复测，满足项目要求后才用 `done` 登记结果。智能单可从 `route-status` 确认 `project_state=done`。

## 中断与恢复

| 遇到的情况 | 先做什么 |
| :--- | :--- |
| 发送后没收到回复 | `sc task-status shelf-empty` 核对原单。智能单再查 `sc route-status shelf-empty`，结果未知时不要重发。 |
| 智能单需要接续 | 核实原授权仍有效后用 `sc route-resume shelf-empty`。它可能继续复核或返工。 |
| 要停止后续执行 | `sc route-revoke shelf-empty` 撤回智能单后续授权，已经发生的操作会保留。 |
| 并行任务互相等待 | `sc dependency-graph` 看前置依赖，`sc integration-queue` 看交付顺序。 |
| 主分支有新提交 | `sc drift-diagnosis shelf-empty` 检查基线变化。已整合的改动按[交付流程](../GUIDE.md#原执行会话自行交付)接续复测。 |
| 想找回项目约定 | `sc board status` 查看黑板，`sc board find '阅读进度'` 检索历史决定。 |

## 项目适配与测试

任务与黑板数据保存在目标仓库的 Git 公共目录。同一项目的工作树共享记录，普通克隆不会带走本机台账。项目可以通过 [Policy](../agent_dispatch/policy.py) 定制文件分类、执行提示和验收规则。

- [智能路由与授权](../GUIDE.md#本机按风险派单) · 会话复用、复核、撤权与接续。
- [任务状态与整合诊断](../GUIDE.md#统一任务状态与整合诊断) · 状态历史、依赖和整合检查。
- [按项目开放的只读工具](../docs/readonly-release.md) · 健康检查、增量巡检、回执核对、离线盲评和资源预演。资源预演不会删除工作树，自动清理和跨项目经验采纳默认关闭。

<details>
<summary>维护者如何运行测试</summary>

在 Super-Codex 仓库完成核心构建后执行。桌面桥测试需要 Node.js。测试使用临时仓库和模拟桌面接口。

```sh
python3 -B -m unittest discover -v
node --test tests/test_desktop_native.js
(cd agent_dispatch/search && go test -race ./...)
go test cmd/smart-launch/*.go
```

通用测试位于 [tests/](../tests/)。根目录的 [test_dispatch.py](../test_dispatch.py) 也供项目适配器按路径加载。

</details>
