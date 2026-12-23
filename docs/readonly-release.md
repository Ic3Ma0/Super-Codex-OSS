# 本机 2.0 只读试点

在获选项目目录运行共享仓库的 `python3 /path/to/Super-Codex/dispatch.py health`。它只读当前台账，列出状态、待核动作、依赖、资源保护原因及按当前风险规则模拟的汇总。风险计数不派发任务，不代表有人做过复核。结果含 `readonly_release`，可核对实际提交、版本和程序摘要。

在获选的工具仓库里可执行 `python3 dispatch.py compare < trials.json`。输入为隔离对照的 trials 与 pairs，输出只代表给定样本。评分不调用模型。真实用户盲评、预算、未见样本和隔离性需单独验证。

只读白名单位于工具主目录的 `.git/readonly-releases/active.json`。按 Git 公共目录身份和命令选择，health 还要匹配台账身份及应用适配摘要。程序固定在同目录下的版本子目录。缺失、漂移、数据库有活动日志或能力关闭时停止该命令。可用命令由项目和功能白名单共同决定。原有核心、显式 Python、项目工具脚本和在途写入保持原路径。core-status 仍显示原有写入核心。

回退时在工具仓库交付锁内核对当前指针，原子恢复上一份经核验的配置或将 projects 设为空对象。保留程序、回执及所有数据库。核实已关闭命令被拒绝且旧核心仍就绪。不要通过重放写入验证切换。

## 第二批只读能力

在项目公共目录身份和适配器都匹配时，可从 移动端适配项目 目录调用共享脚本。

```sh
python3 -B ../Super-Codex/dispatch.py inspection-v2
python3 -B ../Super-Codex/dispatch.py inspection-v2 --since "$cursor" --marker "$marker"
```

首轮返回完整任务状态及 cursor 和 marker。后续两项必须取自同一份输出。若 full_review 为 true，忽略 change 分类，重新核对全量状态，保存这次的新标记。命令不会确认已读、接手任务或升级项目脚本。原 inspection 入口不变。

在 Super-Codex 工具仓库使用以下离线入口。它们只读标准输入，不联网、不调用模型、不授权清理。

- `python3 -B dispatch.py compare-plan < cases.json` 接收包含 12 个对象的 JSON 数组。Category 取 simple、interaction、state、architecture，各三项。Case、Snapshot、Model、Permissions、Budget、Rubric 均为非空文本。固定模型、权限和预算，轮换 ABC 顺序，生成三轮空结果及 plan_sha256。独立保存原始计划以核对，摘要不能单独证明材料来源。
- `python3 -B dispatch.py compare < trials.json` 只补各组 Attempts 及 pairs，勿改分组与样本。保留 plan_sha256 可核对计划漂移。旧格式仍可不带计划摘要。缺少盲评、成本数据或真实结果时不要推断优劣。
- `python3 -B dispatch.py observation < journal.jsonl` 核对去标识化观察记录。逐行填写 delivery、at、policy、valid_until、max_items、max_bytes、items、bytes、synthetic、expected_candidate、selected、protected_object、recovery_verified、false_selection、paused、revoked。时间为 Unix 秒。delivery 只用匿名且稳定的本地编号。同次交付重复上报不累计，结果冲突则停止核查。达到 14 天及 50 次真实交付仍需独立复核和明确授权。空记录只显示待观察，合成记录不会计入。

正常入口默认关闭。选择配置另核对评估源码和命令名，显式 Python 兼容入口与旧写入核心保持原样。软件回退时原子恢复与当前启动文件匹配的先前选择，不覆盖在线台账。

## 移动端适配项目 原有入口

在已选项目主目录直接调用。所有新增查询只读取本地材料，不会派单、授权或清理。

```sh
python3 -B tools/dispatch.py v2-status
python3 -B tools/dispatch.py health
python3 -B tools/dispatch.py inspection-v2
python3 -B tools/dispatch.py route-check
python3 -B tools/dispatch.py resource-preview
```

- `v2-status` 分开显示读取和写入版本、生命周期、待办、最近事件、风险建议、资源保护和观察计数。可用空间为查询当时的值，预留、估计释放量等缺值保留未知。未核实的工作树、旧目录和设备始终保护。
- `route-check ID` 核对单项，不带 ID 列出在途项。原有 `inspection` 增加 v2 字段，`task-status ID` 增加 v2_advice。缺少选择、核验失败或版本不一致时，旧输出没有这份附加建议。判断基于任务文字和登记路径，不能证明代码、权限或设备验收。decision 先处理用户决定或范围问题，investigate 先查连续失败的根因，independent_review 等待独立复核，scenario_check 补专项验证，project_acceptance 保留项目原验收。没有自动发起任何会话。
- 在旧写入核心执行 blocked、resume 或 ack 前，可用 `python3 -B tools/dispatch.py receipt-check < request.json` 核实已知回执冲突。输入对象含 id 和 action。前两种操作另提供 evidence，可带 request_id。blocked 可另含 kind 和 question。不要在文档、日志或对外消息保留真实请求号。hold 表示先停下核实现状。no_known_collision 只说明在这次快照没有发现已知冲突。它不授权写入，也不能排除并发变化。旧入口对同号跨任务和恢复后相同原因的阻塞存在失真风险。旧项目适配经过 Go 转接时可能丢弃 --needs-user 的问题。不要直接重试，先查询实际状态并在当前会话告知用户待决问题。
- `resource-preview` 查看保护原因、开始时间、实际观察跨度、合格交付数和漏采数。只在已选应用正常提交带三端核验的 done 后做一次只读盘点。另存不含路径、原文、任务名和截图的独立元数据。缺记录不补算，过期、重建、记录不匹配时暂停核查。目录为共享仓库 .git/readonly-releases/observations 下的专用批次。关闭 record-preview 即停采，保留历史。无常驻轮询。最少 14 天且 50 次，正反例、恢复、独立复核和授权仍须单独核实。没有授权回收类别，实际释放保持零。

## 工具仓库的离线验收

- `python3 -B dispatch.py archive-verify /绝对路径/副本.bundle < 清单.json` 在临时裸仓库独立还原。清单含 sha256、base 起点提交、head 引用名、refs 对象。refs 的每个键是完整引用名，值是完整提交号，包含所有依赖。用事先保存的树摘要核对 tree。不会替换真实工作树或台账，未跟踪文件和外部大对象需另验。
- `python3 -B dispatch.py blind-plan < 已填结果的计划.json` 在校验冻结计划后仅让合格结果参与。保管者将 private_key 和 commitment 分开留存，用私有映射准备匿名材料。评审者仅看当轮 first 或 swapped 中一次性编号及匿名材料，不能看到来源或组别。每次保留 id、left、right 并新增 choice，取 left、right、tie 或 unknown。两轮独立完成才汇总。空计划始终没有投票。
- `python3 -B dispatch.py blind-score < 汇总.json` 读取 batch 原计划、private_key、原 commitment、votes 两轮结果数组。错序、重复、缺票或计划变化会被拒绝。顺序影响胜者时记入 disagreement。计划摘要需在评审前独立留存，不能证明评价者身份或材料来源。两命令均不调用模型。
