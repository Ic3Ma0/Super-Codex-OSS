# 公开版本验证

仅使用新建 Git 项目和合成数据。请从 [快速接入](quickstart.md) 开始。测试结果以当前检出版本和本机安装状态为准。

核心回归在 `agent_dispatch/search` 中运行 `go test ./...`。在仓库根目录运行 `python3 -B -m unittest discover -s tests`。移动端适配契约默认使用合成样例，也可通过 SC_TEST_MOBILE_TOOLS 指定可信的外部适配器。

## 从新克隆验证桌面派单

在 macOS 上使用新的 HOME、独立的 Python 虚拟环境和全新的业务仓库。复用已登录的 Codex 桌面服务及 Go 模块缓存。未复制其他项目的配置、台账或凭据。

1. 安装 requirements.txt 并执行 upgrade，确认核心状态为 ready。
2. 在目标项目运行 onboard.py、init、onboard.py --enable 和 route-status。核实当前负责人和路由登记。
3. 为书架标题与进度提示分别建立任务。两单先后以 --send --wait 0 发出，分别进入独立工作树。使用 route-resume 接续原请求，核对每单的回执和提交。
4. 在主工作区逐单 deliver，以 deliver --resume 持锁复测。分别检查标题和进度提示，再联合断言两个结果。登记 done 后，两张任务单的 project_state 均为 done。

这两项为低风险改动，未触发独立审查。真实桌面验证需要本机登录与用户授权，离线测试不会代替这项操作。其他系统或不同桌面协议版本需要单独验证。
