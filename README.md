<div align="center">

<img src="docs/readme/mark.svg" width="88" height="88" alt="Super-Codex" />

### Super-Codex

**一个对话，指挥多个 Codex Agent。**

你说想做什么，总指挥拆分任务、安排并行开发，再把审查和验收结果带回同一个对话。

[![Codex Desktop](https://img.shields.io/badge/Codex-Desktop-25292e?logo=apple&logoColor=white)](docs/quickstart.md#桌面连接)
[![Super-Codex 2.0](https://img.shields.io/badge/Super--Codex-2.0-16a394)](GUIDE.md)
[![License MIT](https://img.shields.io/badge/license-MIT-25292e)](LICENSE)

[**快速开始**](#快速开始) &nbsp;·&nbsp; [使用指南](docs/quickstart.md) &nbsp;·&nbsp; [调度手册](GUIDE.md) &nbsp;·&nbsp; [架构图](docs/readme/architecture.png)

<br />

<picture>
  <source media="(max-width: 600px)" srcset="docs/readme/session-mobile.jpg">
  <img src="docs/readme/session.jpg" width="100%" alt="协作示意图。总指挥汇总书架入口和备份合并两项任务，说明复审结果和待验收场景。">
</picture>

<sub>Codex 桌面端协作示例 · 阅读应用的「继续阅读」功能，界面为示意图</sub>

</div>

## 一次需求，多个 Agent 怎么配合？

> 从书架点一下就能接着读。导入旧备份时，别把我读到的位置覆盖了。

**分头开发。** 总指挥把书架入口交给一个 Agent，把备份合并交给另一个。两个会话各自在独立的 Git 工作树里修改和测试。试用时发现长书名挤掉了章节？在原对话里说一声，总指挥会优先把反馈交回负责书架的 Agent。

**按风险审查。** 启用智能路由后，总指挥会根据实际改动重新评估风险。书架交互需要检查长书名和空书架。涉及阅读进度写入时，独立审查者先想出可能失败的场景，再读代码。发现明确缺陷，就交回原作者修正并复审。

**合在一起验收。** 本地读到第 12 章，导入停在第 3 章的旧备份，再从书架点「继续阅读」。只有实际打开第 12 章，才能确认这条需求通过。代码提交、审查结论和项目验收分别记录，缺少证据的部分会标为待验。

## 快速开始

在业务项目的**上一级目录**运行下面的命令，让两个仓库并排放置。

```sh
git clone https://github.com/Ic3Ma0/Super-Codex-OSS.git Super-Codex
```

回到**业务项目**，在 Codex 桌面端打开一个会话，复制下面这段话。首次检查无需安装 Skill。

```text
请读取 ../Super-Codex/.agents/skills/super-codex/SKILL.md
按总指挥流程检查当前项目，告诉我能用哪些功能、还缺什么。
先不安装、不初始化、不派单。
```

正式派单需要已登录的 Codex 桌面端、Codex CLI、Git、Python 3.9+ 和 Go 1.25+。目前主要在 macOS 上验证。已有项目请先核对当前负责人和在办任务。

[配置环境](docs/quickstart.md#从源码开始) · [安装总指挥 Skill](docs/quickstart.md#接入总指挥-skill) · [第一次派单](docs/quickstart.md#第一次派单)

## 常见问题

<details>
<summary>会话中断或没有收到回执怎么办？</summary>

先查原任务的负责人、提交和回执，确认上一次执行到了哪一步。送达结果未知时，按原任务核对，避免重复派单。换人接手时，结合项目黑板上的决定、接口约定和实际代码继续工作。

[查看中断与恢复指南](docs/quickstart.md#中断与恢复)

</details>

<details>
<summary>一次隔离测试中，独立审查发现了什么？</summary>

一项最初判为低风险的任务在代码提交后升级为独立审查。审查者发现负数输入的处理违反要求。原作者修正后，另一位审查者重新核对，五组整数断言全部通过，任务才结项。

同一轮测试还并发提交了两次相同编号的派单请求，桌面端只收到一次。撤回授权后，迟到的回执也没有让任务进入交付。

</details>

## 使用边界

Super-Codex 是独立的第三方开源项目，与 OpenAI 无隶属关系，也未获其官方背书。桌面协议可能随版本变化，首次使用或升级后请[检查桌面连接](docs/quickstart.md#桌面连接)。真实派单会将任务材料交给 Codex 处理，并消耗账户用量。请勿提供凭据或无权共享的内容。

[MIT 许可证](LICENSE) · [项目适配与测试](docs/quickstart.md#项目适配与测试) · [完整调度手册](GUIDE.md)
