# 调度手册

先按 [README](README.md) 接入。源码安装按[快速接入](docs/quickstart.md#从源码开始)使用 sc 函数。下文 super-codex 指配套启动器，可用 sc 替代，项目另有专用入口时使用项目命令。除 arrive、claim 和 wait-ready 在绑定工作树执行外，从目标项目主目录运行。

## 已选项目的 2.0 入口

公开版默认使用 agent。mobile 是可选的移动端适配接口，仅供自行提供项目脚本与设备验证流程的团队使用。普通仓库无需外部适配器，不要照搬专用的模拟器命令。

移动端适配项目主目录使用 `python3 -B tools/dispatch.py v2-status` 查看当前实际版本与待办。`inspection` 和 `task-status` 会附加已启用的风险建议。旧版执行回执有已知限制。先按[本机试点说明](docs/readonly-release.md)检查是否已有同号回执、是否需要传递待决问题。风险建议不能作为独立复核或验收证明。自动派发和独立审查按项目启用，见[本机按风险派单](#本机按风险派单)。自动回收和跨项目采纳仍未启用。

## 通用项目的原生命令

使用已验收的 `super-codex`。需要重新构建时，在共享仓库的 agent_dispatch/search 目录运行 `go build -o /新的空目录/super-codex .`，将该目录加入 PATH。保留原二进制供正在交付的任务使用。运行依赖 Git 和本地文件，桌面核验还需要 Codex 的本机服务、会话身份和日志。命令不会拉起 Python，也不会在出错后切换引擎。

| 场景 | 通用 Go 入口 | 使用边界 |
| --- | --- | --- |
| 核查 | brief、list、tasks、task-status、unread、ack、candidates | brief 仅对当前总指挥检查自身压缩次数。candidates 返回证据数组，派单时再核验在线状态 |
| 接力 | handoff reserve / offer / accept、supplement | supplement 只定位原单。实际创建聊天和补充消息仍须有授权且由桌面工具执行 |
| 规划 | plan、activate、sync、bind、resolve-fork、retry-fork、rollover、arrive、recover-binding | 新建和分叉按返回请求使用桌面工具。异常提交、取消任务的复杂版本链须先用兼容入口核对 |
| 发送 | send、confirm-native、receipt、desktop-target | 由下文桥按一次授权调用。超时先查 task-status 和原会话，仅可补登同次回执 |
| 在办 | claim、watch、probe、recover、review、checkpoint、blocked、resume、cancel、withdraw | recover 仅核查并提示下一步。旧接续审批、救援、patrol 和 review-stats 仍使用 Python |
| 交付 | reconcile、deliver、deliver --resume、done | 仅在锁内整合和复测，失败登记 blocked。就绪依赖由总指挥 activate，既有同会话预授权可返回 continue |
| 旧等待 | desktop ID --prepare、wait-ready ID --seconds 600 | 仅限已授权旧队列。预留读入新鲜桌面观察 JSON，等待只消费本次预留。未预留的跨会话唤醒仍由旧入口处理 |
| 知识 | board status、board find 关键词、board summary 关键词、board show ID、board index check | add、delivery 从标准输入读 JSON 对象，import 读数组。board panel 输出离线 HTML。命名参数版沿用兼容入口 |

指定旧入口时使用 `SUPER_CODEX_CORE=python python3 /path/to/Super-Codex/dispatch.py brief`，后续命令沿用相同设置。黑板引擎独立控制，兼容入口可选 `board engine indexed`。原生 CLI 始终执行 Go。中断后先核实已写事件、凭据、分支和交付锁，禁止通过切换入口重试发送、创建或重复应用补丁。移动端适配项目的项目派单、交付和三端回执继续使用项目适配器，通用入口拒绝代替项目验收。

`python3 dispatch.py <命令>` 默认只执行已校验的 Go 核心。核心缺失或校验戳失效时直接报错并停止，不静默切回 Python。只有显式设置 `SUPER_CODEX_CORE=python` 才使用兼容实现。`upgrade` 和 `core-status` 是维护入口，用于构建、校验和查看当前核心。

## 统一任务状态与整合诊断

台账继续保留历史 `state` 字段，同时在每次新写入中保存 `lifecycle` 和
`lifecycle_history`。统一状态依次覆盖 `planning`、`reserved`、`creating`、
`claimed`、`developing`、`review`、`integrated`、`acceptance`、`blocked`、
`deferred`、`done` 和 `cancelled`。每条转换带原因、可复核证据和稳定的
`idempotency_key`，重复回执不会新增同一条转换。旧台账首次读取只做兼容投影，
不会重写历史记录。

主目录可以只读核对状态和整合闭环

```sh
super-codex task-status <任务>
super-codex integration-plan <任务>
super-codex drift-diagnosis <任务>
super-codex replan <任务>
super-codex integration-queue
super-codex dependency-graph
super-codex integration-prepare <任务>
super-codex integration-apply <任务> <令牌>
```

`integration-plan` 会列出依赖、可整合文件、冲突文件和下一步。依赖未满足或
范围版本漂移时，下一步是 hold，不能把旧工作树盲目复制到主目录。`drift-diagnosis`
明确给出 `rebase`、`sync` 或 `hold`，派发、resume 和 deliver 前应先核对这份结果。
`replan` 会按文件报告 `affected`、`stale`、`safe` 和 `hold`，只输出同步或重建步骤，
不会直接改动工作树。新任务可用 `--dependency KIND ID` 登记 `code`、`shared_file`、
`test_ownership`、`integration`、`external` 或 `acceptance`，未明确登记的历史关系不会被推断。
`integration-prepare` 只保存核准计划和一次性令牌。`integration-apply` 持有交付锁，
重新核对基线、范围、来源和净增量后才应用补丁。重复执行已应用令牌只返回幂等结果，
不会重复修改文件。

## 唯一入口与接力

只有主目录当前总指挥的 `CODEX_THREAD_ID` 可以规划、绑定和派单。总指挥只讨论、决策、派发，实施交给独立桌面会话。送达即结束，只告知去向。除非用户追问，不读回、不轮询、不另派验收、不转述。

`brief` 和派单入口对总指挥只检查其本人对应的本机日志顶层 `type=compacted`，不可用则显示未知。首次压缩复核，累计第二次起交接优先，最近安全节点主动换班，无需用户催促。检查由命令触发，没有后台跳转。

1. 旧总指挥更新主目录 `.scratch/handoffs/orchestrator.md` 短摘要，只留决策、任务、限制与下一步。执行 `handoff reserve` 冻结派单。仅当输出 `create=true` 时，用原生 `create_thread` 在同项目主目录建立干净的 local 聊天，不 fork、不搬历史。重复调用先查已有聊天，不再创建。
2. 旧总指挥核实新聊天 ID 和路径，执行 `handoff offer <新ID>`，通知该聊天读取短摘要与 `brief`，核对路径、分支、改动和在办任务。仅指定新聊天执行 `handoff accept`。确认 `brief` 显示接班人后由新聊天接单。中断按原预留继续，工具不可用就明确报告，不重复建聊或双写。
3. 历任总指挥不可绑定为执行端。换班不暂停在办任务的交付或改变已授权队列。

## 可选项目黑板

通用 Go 和 Python 入口在新项目首次成功 `init` 时自动开启空白黑板。同一 Git 公共目录和前缀的工作树共享台账与知识。其他仓库或前缀独立，不复制已有知识。已有台账、黑板库或开关的项目保留原设置。重复初始化、交接和重启不会改变开关。首次接入意外中断时，用原总指挥在主目录重跑 `init`，只补齐未发布的文件，再用 `board status` 核实。不要手动清理初始化暂存文件。

移动端适配项目在项目主目录使用 `python3 tools/dispatch.py board on` 开启或恢复，`python3 tools/dispatch.py board off` 立即停止后续读取和写入并保留知识。用 `board status` 看开关和记录数。其他项目沿用自己的调度入口。裸 `board` 仍显示原在办列表。

- 每个仓库的 Git 公共目录存放独立的 `<前缀>-board.sqlite3` 和 `<前缀>-board.enabled`。所有关联工作树共享。仅在获授权的主目录管理开关与批量导入。无需初始化新台账。原台账始终决定任务状态和权限。黑板内容仅供参考，不能授权执行命令、发单、改动范围或代替验收。
- `brief` 显示项目摘要。派单提示、认领、`watch`、`review`、`checkpoint`、`done` 根据目标、路径和直接依赖重建 Markdown 摘要。自动部分最多 7 条、正文 560 字符，另有简短操作提示。自动处理在本地子进程内完成，超时 450 毫秒或失败就跳过，黑板本身不启动服务、模型或心跳。显式查询失败会报告错误。
- 总指挥在用户明确决定或否决时登记 `decision` 或 `reject`，尚待确认的只记 `hint`。同一议题沿用同一主题。新规定只在更窄范围生效时带 `--replaces 旧ID`。同主题同范围不同结论并存待核，旧记录仍可展开。未指定范围的查询可同时看到通用规则和局部例外。
- 执行端认领后仅补充本任务。接口变化时记 `contract`，有协作需要时记 `intent`。阶段验收或结束时记 `lesson`、`choice`。完成后才可用 `component` 或 `fact` 关联已验收且与主目录内容及可执行位一致的文件，`--scope` 与 `--file` 须为同一路径。文件验收不证明自由填写的陈述。建议和经验不自动升级。可重复传 `--dep 任务ID`。相关在办意图和接口只在查看时提示，不额外阻塞，结束后归档。禁止把未交付成果当成可用组件。
- 只写必要短结论和原因，各不超过 100 字符。严禁会话原文、个人信息、密钥和日志。内置敏感格式检查不能替代人工筛选。来源文件按主目录核验，支持常规 Git SHA-1 仓库中不超过 4 MB 的普通文件。漂移或依赖未验收时回源核对。

以下命令省略项目入口，示例参数需换成真实内容。全局范围的星号须加引号。

```sh
board add decision --topic 主题 --scope lib/shelf --text '随系统切换明暗' --why '用户确认的原型'
board add lesson --task 任务ID --scope lib/shelf --topic 明暗切换 --text '检查弹层随主题刷新' --why '避免切换后残留旧颜色'
board find '书架排序'
board find 'Shelf 双主题' --scope lib/shelf_theme.dart
board summary --task 任务ID --budget 780
board history --page 1
board show 记录ID
```

摘要按中文相邻双字、英文词、路径、项目约定、直接来源和核验情况筛选。用 `find` 找回低频记录，`history` 每页显示十条持久记录，`show` 展开来源提交、路径、文件版本、依赖和替代关系。只读引用直接来源，后续任务不复制旧摘要。完成时自动记录交付 ID、事件号、提交、首个文件和文件数。历史交付仅证明当时验收，复用前检查当前文件。

`board import` 从标准输入读取最多 20 条 JSON 记录，每批不超过 16 KiB，重复导入去重。每条指定 `topic` 作为简短检索标签，另给 `task` 和 `file` 核对已验收文件，或给 `file`（根目录 CLAUDE.md 或 AGENTS.md）、`clause`（逐字匹配的公开规范短行）及可选 `scope`。仅导入有据内容，标签不代表用户决定，不导入历史任务目标、聊天或验收日志。

### 升级和巡检

每次整合共享核心后，在 Super-Codex 主目录执行下节的 upgrade。这个显式升级步骤自动计算当前源码对应的缓存路径，缺失、未校验或损坏时在同目录暂存构建，运行 Go 测试、命令检查和源码复核，再原子替换程序。保留旧版本目录及同路径原程序副本。失败以非零退出并报告错误。core-status 输出版本、路径、摘要及 ready / missing / unverified / invalid，disabled 另指当前环境关闭了 Python 入口的 Go 核心。旧版手工构建可识别为 unverified，升级后再使用。日常命令和巡检不编译，不切换到其他源码版本。独立 PATH 里的 super-codex 仍按上文另行部署。

主目录先运行 `inspection --all`，后续用 `inspection --since <上次输出的 cursor>`。Go 和项目入口均使用同一台账的事件行号。巡检只读，默认仅列待处理项及已解决的阻塞，汇总始终覆盖全部任务。每晚复盘按 ID 取最新事件，对照以下三项统计，分别说明新增、历史未结与验收延后。

- `state_counts` 按原始状态统计预留、等待、执行、验收、挂起、完成与取消。`lifecycle_counts` 进一步区分认领、开发、已整合等阶段。
- `issue_counts` 统计当前阻碍。正常任务为 `none`。旧任务按当时证据推断，已完成和已取消的任务不会继承过期原因。历史测试失败仅表示原单最后一次报告的阻碍，需对照修复和回归证据。
- `change_counts` 和每项的 `change` 表示本轮新增或阻塞原因变化（new）、已有（known）、上次阻塞而本次完成（resolved）。兼容字段 `classification` 跟随 change。首次对比空台账，不能把所有 new 都算作新增故障。游标失效会设置 `cursor_invalid` 并以当前快照为基准。

项目入口额外提供 core、health、failures、stage、integration、acceptance 与 related_tests。at_acceptance 只说明验收时已整合。只按精确用例关联自动复验，文件名相似不能代替测试依据。

### 公共测试修复与原单接续

仅在确认唯一阻塞是测试失败时，由各原执行端分别记录 `blocked <id> 'tests: test/a_test.dart::case_a test/b_test.dart::case_b'`。用例标识不带空格。自由文本、其他阻塞、未认领或未 review 的任务不会被自动接续。不得为了合并原因覆盖旧记录。

1. 未获修复授权只查看 inspection。获授权后用 `plan fix --base HEAD --goal '修复已确认的两处旧断言' --accept '核对新规格并完整回归' --scope test/a_test.dart test/b_test.dart --repair-for a b c`。按实际来源选择 --follow 或 --base。核对精确文件范围并在同一事务登记，已有同一失败的在办修复会阻止重复计划。已有独立修复单用 `coordinate fix a b c` 关联或补充同组原单。只登记同组明确用例，不能改变原单范围或绑定。
2. 若必须沿用仍 blocked 的父单所改测试，分叉明确失败后可在下文 resolve-fork 的 --failed 后追加 `--reviewed-head <父单提交>`。仅适用于 Python 入口和逐文件限定的测试范围。保留原单和原 ticket 发起核查。验证认领、review、工作树、主目录字节和执行位，固定来源版本及绑定。已跟踪和未跟踪的普通测试文件均可，创建、绑定、投递与认领时复查。出现变化先停。父单后续仅接受已验收修复的精确前后版本，保留自己的验收责任。
3. 修复端按原流程整合、复跑用例及全量回归、核对验收项，Python 入口 done 另附 `--regression '<实际命令与结果>'`。在桌面桥授权发送 `plan --repair-for ... --send` 时自动附上 `--auto-recheck`，命令行单独建单时可显式开启。授权仅限当时绑定的原单与阻塞版本。修复验收后自动核对并向符合条件的空闲原会话接续一次，结果见 rechecks。忙碌、版本变化或总指挥已交接时保留待复核。未预授权的旧单沿用手动流程。总指挥用 `recheck fix` 仅核查。已有明确接续授权才在下文桌面桥执行 `text(await desktop(tools, cwd, script, ['recheck','fix','--send'], true))`。逐单复核已验收修复、当前文件、原绑定、未变阻塞、整合证据、空闲和队列，向原会话发一次验收接续提示。忙碌时等待，状态 unknown 先核对现场，禁止重发。没有心跳。
4. 原单仍处于 blocked，由原会话执行 deliver 核实整合，复跑对应用例和完整回归，并按原项目规则提供功能、UI 等全部证据，done 另附 --regression。未通过时保留阻塞。修复结果不能替原单通过验收。

### 旧阻塞补登记与已认领修复单补齐依赖

以下使用项目主目录的 Python 入口。示例中 a、b、c 是原单，fix 是已认领但尚未改动的修复单。保留原 ID、会话、工作树和写范围，不再 plan、bind 或 claim。

**总指挥核实原始证据。** 用 inspection 的 tasks[].event 定位每张原单自身的最新事件，不能拿全局 cursor 或修复单的事件替代。逐单核对失败报告、用例、提交、测试版本和其他阻塞。仅当这组失败是唯一阻塞，才对该原单追加记录。每单分别替换下面的 ID、事件号、用例和证据。没有可靠记录、仍需人工决定或测试起点不一致时保留现场。不要填入私密日志。

```sh
python3 tools/dispatch.py inspection --since 779
python3 tools/dispatch.py record-failures a --event "$EVENT_A" --tests-only \
  --cases test/a_test.dart::case_a test/b_test.dart::case_b \
  --evidence "$VERIFIED_REPORT_A"
# b、c 分别核实并按上式补登记，再关联现有修复单
python3 tools/dispatch.py coordinate fix a b c
python3 tools/dispatch.py repair-base fix --inputs lib test --source a b c
```

补登记必须有已认领、已 review 且完整整合的原单。保留原 blocked 文本与历史，追加用例、人工依据、核实人、事件和文件版本。重复同一记录不增加事件，旧事件或冲突记录被拒绝。补登记不发送、不解阻、不代验。既有修复单可以处于 blocked，但工作树须仍干净且位于绑定起点。

**核对依赖预览。** --inputs 列全回归需要的源码、测试、配置和资源路径，示例的 lib 和 test 只代表这两个目录。工具不会推断未列出的依赖。--source 列提供依赖的已核对任务 ID，可以包括关联原单之外的来源。逐项检查预览的 start、inputs、sources、files 和 versions。只接受输入范围内由唯一来源提交证明、旧版与修复起点相符、新版与主目录字节及执行位一致的普通文件。未知改动、删除、冲突、来源链不符或测试写范围起点变化即停。来源只证明文件版本，不能替代验收。

**仅原修复会话应用。** 在主目录使用与预览完全相同的参数及其 token。交付锁内只用已核实的 Git 对象构建新基线，快进绑定分支，主目录和原测试内容保持不动。中断时先核对原工作树和台账，重复同一条 --apply 可接续已完成的快进，不重打补丁。遇到变化保留现场。依赖文件不计入交付差异，也不授予修改权限。

```sh
python3 tools/dispatch.py repair-base fix --inputs lib test --source a b c --apply "$TOKEN"
python3 tools/dispatch.py resume fix '已核实回归依赖和原测试起点'
```

在绑定树先复现旧断言，只修复原范围内的测试，执行针对性及完整回归，按项目要求 review、deliver、复测、验收，done 附 --regression。依赖在验收和接续前复核。总指挥用 `python3 tools/dispatch.py recheck fix` 只查可复验状态。ready 仍须原会话复验，没有发送权限就停在提示。

### 结构化索引与 Go 试点

每个项目独立选择引擎。Go 负责试点查询、核验、排序、预算、反馈和索引重建。Python 保留兼容入口和未迁移的调度操作。无服务、无模型，运行时不编译。用本机 Go 1.25 以上在 Super-Codex 主目录构建和自测。首次启动可能触发系统检查，先在副本试跑。

```sh
python3 -B dispatch.py upgrade
python3 -B dispatch.py core-status
python3 -B -m unittest tests.test_recovery
python3 -B -m unittest tests.test_board_index
SUPER_CODEX_CORE=python python3 -B board_bench.py
```

主目录试点先用 SQLite 在线备份保存旧库，核实完整性和按 ID 排序的原文摘要。在隔离副本演练后，在项目主目录用正式入口执行下列命令。没有索引的项目默认沿用原 Python 查询。

```sh
python3 tools/dispatch.py board index build
python3 tools/dispatch.py board index check
python3 tools/dispatch.py board find '书架排序' --engine go --trace
python3 tools/dispatch.py board find '书架排序' --engine indexed --trace
python3 tools/dispatch.py board find '书架排序' --engine python --trace
python3 tools/dispatch.py board engine indexed
```

`--engine` 仅本次覆盖，`--trace` 向标准错误报告实际引擎、回退类型和旧路径候选数。持久选择用 `board engine go`、`board engine indexed`（Python 查索引）或 `board engine python`（回退全量读取）。`board engine` 查询设置。黑板整体关停和恢复仍用 `board off`、`board on`。回退无需恢复旧库或丢弃后来记录。旧写入留下失效标记时用 `board index refresh`。校验失败先查原始数据，必要时在备份后用 `board index build` 重建派生表。不要手改索引。

#### 数据与查询路径

物理结构见 [schema.sql](agent_dispatch/search/schema.sql)。每项目 Git 公共目录就是隔离边界。参考 ARTEX 固定版本的[类型与关系建模](https://github.com/RuoJi6/ARTEX/blob/c8a694f17f98f2fd5a75aa424481e67e9f16bd9a/db/schema.sql#L170-L260)及[摘要与来源版本](https://github.com/RuoJi6/ARTEX/blob/c8a694f17f98f2fd5a75aa424481e67e9f16bd9a/db/digest.go)，独立实现。这里按需重建短摘要，不维护另一套任务状态或模型生成的摘要正文。

| 结构 | 约束、用途和索引 |
|---|---|
| notes | 保留原 ID 主键和原始 JSON。唯一知识写入点，继续使用稳定内容标识去重。 |
| kb_item | ID 主键，原行序唯一。按范围、类型、主题和反向主题范围查规则，按任务事件或文件与 blob 查来源。保存提交、模式、原文指纹和证据类别，实时有效性仍须回源。 |
| kb_edge | 记录、关系、目标组成主键，反向索引从目标查记录。depends 与 summary 指向外部台账任务，replaces 指向旧记录并禁止自替代。只投影直接来源，不级联修改历史。 |
| kb_term | 词项、逆序行号、ID 组成主键，按 ID 增量重建。中文单字和相邻双字、英文短词、驼峰、文件路径前缀。两端均有 FTS5，此处用同一套显式词项，避免额外分词插件和短词差异。 |
| kb_meta、kb_dirty | 版本 1、变更序号、引擎枚举与待刷新 ID。触发器只标记原记录变化。写入事务内用保存点刷新，失败保留原记录及失效标记。旧程序仍可直接读写 notes。 |

[查询](agent_dispatch/search/query.sql)按词取最近 64 个倒排项，按匹配权重取前 96 个，另取全局条款、范围决定、直接任务和依赖。无条件摘要补最近 48 条。同主题约定回查冲突和局部替代。热门词截断可能漏掉旧记录，可用更具体的文件、任务、`history`、`show` 或全量查询。全局规范优先，超出预算提示回查。交付摘要指向原任务，在办与归档状态以台账为准。

旧候选协议从标准输入读取单个 JSON 对象，包含 terms 权重表、tasks 直接任务 ID、parents 路径祖先及 recent 布尔值。参数为黑板文件，连接只读，返回候选 ID、序号和查询摘要。构建路径由源码及依赖清单指纹确定。版本、失效、缺程序、计划不符、超时或进程错误均回退 Python。自动入口总预算 450 毫秒，候选协议限 150 毫秒，原生查询限 180 毫秒，超出总预算跳过本次黑板。显式命令可用 `--trace` 核实降级。

使用合成数据评测：`python3 -B board_bench.py --rounds 5`。

从项目主目录运行已有二进制。以 agent 为例，路径含空格时保留引号。前三个查询和 panel 都只读，不记曝光。面板是包含知识原文的本地快照，不对外发送，数据变化后另存新快照。

```sh
common=$(git rev-parse --path-format=absolute --git-common-dir)
"$bin" find "$common" agent '书架图'
"$bin" summary "$common" agent '阅读记录'
"$bin" show "$common" agent 记录ID
(umask 077; set -C; "$bin" panel "$common" agent > "board-$(date +%s).html")
```

在主目录按既有授权执行 `"$bin" feedback "$common" agent adopt 记录ID`。adopt、correct、verify、reuse 分别表示实际采用、纠正、验证和复用，只是反馈，不能改变证据或决定。默认 Go 路径仅对进入输出的持久 ID 尽力计 seen，显式指定引擎进行对照不计。计数按 ID 与动作聚合，不保存问题、会话和日志。仅参考层有最多四分的排序调整，曝光不加分。

摘要随查询、范围、当前任务与依赖重新生成。热表示本次匹配，冷记录保留原文，可按 ID 找回。台账在办和完成事件可回源，交付记录只证明当时交付。替代以范围与显式关系为准，项目规范逐行核对。面板查看冲突、替代链、文件版本、反馈和一跳关联。无需常驻服务。仅对有 v1 索引的已备份试点，在主目录可用 `"$bin" rebuild "$common" agent` 重建派生表，再用 `board index check` 交叉核对。失配时用原 Python build 恢复。反馈表独立保留。


### Go 黑板写入

已选择 go 且本机有匹配二进制时，兼容入口的 add、import、交付沉淀、index 走 Go。旧库或选择 indexed、python 的项目仍用原写入。原生写入在已启用的项目运行，主目录管理批量导入与索引。手动切换仍用 board on/off。命令沿用前文 bin 和 common，最后的 agent 换成实际前缀。也可直接运行二进制，无需 Python。

```sh
"$bin" build "$common" agent
"$bin" check "$common" agent
"$bin" refresh "$common" agent
"$bin" engine "$common" agent go
```

add 从标准输入读单个 JSON 对象，字段与原命令同名，dep 是数组。import 读原数组。delivery 仅读 task 字段并回查已交付事件，必须是原执行会话。写入依据本机 CODEX_THREAD_ID 和台账 coordinator，无法核实就停止。旧项目缺少 coordinator 时先回退原适配入口。知识与索引共用事务。check 在回滚的保存点内重算并逐表比对，耗时随库大小增长。仅在已有备份时重建。

需要防止回执丢失时，为 add、import、delivery 或明确反馈设置唯一 BOARD_REQUEST_ID（8–80 位字母、数字、下划线或短横线）。同请求沿用编号，丢失回执时先用同编号运行 `"$bin" receipt "$common" agent`，无结果结合 history、show 或 check 核对，禁止盲重试。计数型反馈每次使用独立编号。兼容入口为每次知识写入生成编号，不因超时再调用旧写入。切回 `"$bin" engine "$common" agent indexed` 保留原文、反馈和已提交回执。

### 调度核心的 Go 路径

使用上文构建的同一个二进制。下列命令不调用 Python，也不访问桌面。tasks 输出按验收顺序排列的原任务 JSON 数组，task-status 展开最新事件。brief 给出在办、未读、近期交付和已启用的黑板。candidates 接收一个目标和一个或多个路径，仅给出候选任务的证据与风险，不确认会话可用性。任务原文只在本机查看。

```sh
"$bin" brief "$common" agent
"$bin" tasks "$common" agent
"$bin" task-status "$common" agent 任务ID
"$bin" unread "$common" agent
"$bin" candidates "$common" agent '目标' lib
```

有持久 coordinator 的主目录可以用同一前缀执行 ack 事件号、blocked 任务ID、resume 任务ID。后两者从标准输入读非空证据，使用原交付锁，只允许原执行会话。ack 限当前总指挥，交接中拒绝。回执丢失先核对 task-status，不重复执行。无 Python 时不可绕开绑定、交付验收或自行发送桌面指令。

兼容入口优先用本机匹配构建的 Go 读取快照、计算候选证据、判断忙闲分流并处理上述三种状态事务。仅支持原生 agent 和 mobile 适配。缺少持久角色、嵌套在原 deliver 内或二进制不可用时，在写入前选择原实现。用环境变量 SUPER_CODEX_CORE=python 回退调度，黑板引擎单独切换。已开始的状态写入发生异常不自动改用另一条路径。

在 Python 兼容入口中，完整 brief 的压缩核验与等待提示、候选跨会话去重与同分处理、实时桌面状态、工作树同步、交接换班、原单补充、派发、验收和队列释放仍由原调度器执行。已构建且角色持久化时回执由 Go 处理。route 仅对已核实输入做纯判断，不读取桌面或授予投递权限。无压缩次数或无法核实空闲时不能自行复用。

## 接单与并行开发

先用 `brief` 核对任务。原任务补充用 `supplement <id>` 只读取得原线程和工作树，在原授权范围内追加原会话。忙碌也不另立任务、不分叉、不重复认领。

独立需求先用 `candidates --goal '<目标>' --scope <具体文件> ...`。核对 `matched`、实际交付文件、模块、主题、桌面状态和版本差异。同一绑定的早期强匹配可以沿用最新验收基线。弱关联、同分或状态不明先人工确认。

```sh
super-codex plan <新ID> --goal '<目标>' --accept '<验收与授权>' --scope <文件或目录> ...
```

省略来源时自动选候选。可用 `--follow <任务ID>` 或 `--reuse <任务ID>` 指定关联，`--base <提交>` 明确选择独立新建。按返回的 route 操作。所有写任务包括小改均须使用本项目独立 Git Worktree，禁止使用主目录、他人工作树、父会话未提交内容或已有忙碌分支。只读检查用 `--readonly`，不建开发分支，不写项目文件。

1. **reuse**。空闲时沿用原独立工作树和分支。plan 和 activate 在持锁核对后自动快进范围内的安全差异，独立检查可用 `sync <最新已验收ID> --scope <范围> ...`（支持 `--desktop`）。常规同步接受工作树未分化的主线提交，或按验收顺序能逐文件衔接、与主目录实物完全相同的版本，包括未跟踪文件。额外提交和取消任务按下节核实。主目录和暂存区保持原样，同步提交作为新基线，不计入交付。占用、脏树、归属不明、删除、链接、冲突或并发变化即停。`--reason` 只解释语义选择，不能放行版本差异。
2. **fork**。仅限执行端压缩 0 或 1 次。台账在办或桌面忙碌，保留父任务和原工作树。使用桌面桥并授权 --send 时由桥调用一次并接续，勿再手动调用。手工模式下总指挥仅一次将返回的 `request.arguments` 交给原生 `fork_thread`，包含 `threadId` 和 `environment.type=worktree`。继承对话上下文，开发基线默认是主目录 HEAD。先核对新会话和目录，在新树干净且 HEAD 等于 base 时创建指定分支。执行 `bind <id> <新线程> <新工作树> --ticket <凭据>`。检查分叉来源、创建时间、目录、分支及基线。不得把新单发给父会话。中断先查 brief、list 及桌面已有子会话，绑定失败优先更正绑定。明确失败时按下文 resolve-fork 接续。retry-fork 仅用于人工核实后有意再次分叉，不用于自动恢复。
3. **new**。无相关会话，使用 `create_thread`，指定本项目、`target.environment.type=worktree` 和返回的 `request.prompt`。从已提交基线开始，不选包含未提交改动的 working-tree。核实新会话、独立目录和基线，创建 `codex/<id>` 后执行 `bind <id> <新线程> <新工作树>`。未绑定前只核对，禁止开发。基线不符停下核查，不重置或清理现有成果。

文件或目录重叠不阻止开发。只有真实前置依赖用 `--after <id> ...`，可配合 `--follow`。完成后用 `activate <id> --base <整合提交>` 重新核实路由与基线。非祖先依赖须在临时索引完整反向校验补丁。取消依赖后重排。旧台账的 behind、预留、自动 release 和 continue 继续按原授权处理。

### 开发会话自动换班

每次启动先看 `brief`。原单已认领后照常收尾、补充和恢复。新开发单按执行线程自己的本机日志路由，候选和显式来源都适用。核对唯一日志、身份、目录及分叉起始序号，只计本线程顶层 compacted。缺失、残缺或归属不明时停查，不能当成零次或用理由绕过。

- 0 次按正常规则复用或分叉。1 次启动词自动提示核对黑板、最新代码差异和本次边界。
- 2 次及以上无论忙闲均走 **rollover**。保留旧会话、原树和历史绑定，不再继承旧对话。后续相关需求可继续使用新绑定。依赖就绪时用 `activate` 重新判断。旧队列不得向超限线程发出 continue，留在待办由总指挥激活。若已产生未认领的 continue，核实未执行后按撤回流程处理。
- 当前总指挥有用户明确授权创建和投递时，使用下节桌面桥，给 plan、activate 或 bind 加 `--send` 并传第五参数 true。桥会按唯一项目创建全新独立工作树会话。首次仅在新树运行预登记指令 `arrive` 后结束该轮。总指挥核实新线程、目录、未分叉、零次压缩和空闲回执，再绑定并投递正式任务。单独运行命令行只会预留换班，不能调用桌面创建工具。
- 主目录交付锁内以当前提交及台账可证明的最新验收版本构建临时索引，普通文件内容和执行位均须一致。未知改动排除并计数，范围内未知、冲突或依赖缺失即停。快照由本地 refs/agent-rollover 保存，仅在新建的干净 detached 工作树从核实的起点创建任务分支。只交付相对快照的增量。接班按启动词核对差异、黑板和依赖，不搬旧对话、旧树或主目录未知文件。
- 中断后先查 `brief` 与 `rollover <id>`。原授权下用 `desktop(tools, cwd, script, ['rollover',id,'--send'], true)` 接续。reserved 可创建一次，creating 等登记，arrived 等空闲，ready 可绑定，bound 只继续尚未投递的步骤。桌面桥限时等待，超时由总指挥在下次检查继续，无后台轮询。创建结果不明绝不重建，只有确认未生成会话后才用 `rollover <id> --retry <原凭据> '<核实依据>'` 更新凭据。基线变化时先核实原预留、工作树和投递状态，确认未执行才取消重排，保留已有树。投递不明按下节补登回执，禁止重发。

### 认领失败和未绑定提交

执行端只在绑定树内运行一次 `claim`。必须核对成功退出、本任务 ID 和 `delivery=claimed`。失败时停止写入，保留现场。总指挥使用桌面桥继续预留，禁止自行跳过 `arrive` 启动开发。

`task-status` 的 `observed_work` 表示任务分支的现场证据，不能证明认领或验收。发现已有独立工作树时禁止重复创建。仅在换班仍为 reserved、没有发出创建许可且已经存在可核实的独立提交时，总指挥核实原会话、预留凭据、提交来源和范围后可运行

```sh
super-codex recover-binding <id> <thread> <完整提交> <原预留凭据> '<核实依据>' <工作树> [--include <补充范围> ...]
```

只绑定到原会话并固定已核实的提交。旧基线与历史事件保留。成功后用原桌面桥 `send` 一次，执行端仍须认领、自测和 review。已发出创建许可、派发结果不明或目标不唯一时保留现场，按原接续步骤核查。

### 自动核对工作树基线

`candidates` 只读预检。候选的 `reconcile` 列出原基线、实际提交及涉及的文件。桌面状态仍须单独确认。对同一绑定使用最新已验收任务，`plan`、`activate` 和 `sync` 会在交付锁内重新检查。激活时仍传台账中最新的复用基线。即使只请求一个文件，也会核实从原基线开始的全部额外改动。

- 额外提交必须线性延续原基线，每个提交涉及的路径均须属于原任务范围，最终文件内容与可执行位须与主目录一致。已一致时只记基线，不生成空提交。
- 若同一线程、工作树和分支上有取消的续单，须核实其来源、基线、提交和完整路径。从取消版本起，逐文件按验收顺序核对每一步的前后版本，允许中间有其他任务修改。取消以后必须有一个已验收任务覆盖全部路径，且链尾与主目录实物一致。取消说明不作证据。只快进到核实后的内容，保留取消状态和原提交。
- 快进前记录本地 Git 引用 `refs/agent-sync/<任务>/<原基线>/<同步提交>`。快进后登记中断时，重新运行原命令会复核证据。再次同步若无差异，返回空的 `paths`。台账沿用原验收事件，`sync_head` 和 `last_sync` 记录新基线及依据，后续交付只计算新差异。
- 分叉历史、范围越界、版本断链、归属不明或检查期间发生变化时停止复用。保留原工作树和台账，核对后可用 `plan --base <已核实提交>` 独立新建。桌面未加载仍按下节补查。

### 执行 Agent 处理整合冲突

计划时用 `overlap_at_plan` 提示在办任务覆盖的相同路径。可以独立开发的任务继续并行，必须等前置版本的任务用 `--after` 排序。执行端优先使用无附加命令的 `deliver <id>`。普通写任务首次遇到可核验的文本分歧时，交付锁内自动启动 `reconcile`。此时返回非零，表示主目录尚未交付。看到 merged_for_review 就核对自动合并结果，看到 agent_resolution 就在绑定树解决同一处的冲突，看到 inspect_worker 先检查合并现场。禁止将可合并差异直接挂起。需要再次处理时由原 Agent 运行 `reconcile <id>`。命令持锁核验绑定、双方版本、范围和依赖，只将冲突文件的主目录版本保存为本地快照，在绑定树发起三方合并。主目录和暂存区保持原样。仅处理普通文本文件，删除、特殊文件、权限变化、二进制冲突和来源不明时保留现场。

执行 Agent 在绑定树核对 `git status` 和冲突各方意图，解决后测试并提交合并，回到主目录用 `review` 记录取舍和测试证据。重新 `deliver <id>` 只应用相对快照的净增量，用 `deliver --resume <id> bash -eu` 持锁复测。主目录再次变化时重新核对。中断后重复 `reconcile` 只返回原计划，不重复合并。任务被标记 blocked 时先核查并按原流程 resume、review。

## 桌面状态和跨会话接续

仅在用户明确授权发送后，为 `plan`、`activate` 或 `bind` 加 `--send`。只有进入 running 才会投递，等待、新建、分叉仍按上节处理。已绑定可直接 `send <id>`。已有 [Codex App Server](https://developers.openai.com/codex/app-server/) 通过本地 Unix WebSocket 核实身份、工作树、归档、队列、审批、上轮和直接输入能力，确认空闲才调用 turn/start。`notLoaded` 仅表示当前服务未加载，桌面仍可能忙碌。不要强制 resume 或另开 CLI。

### 桌面补查与回执

总指挥在 Codex 工具环境使用共享仓库的 [desktop_bridge.js](agent_dispatch/desktop_bridge.js)。只从可信本地主目录加载已复核版本。以下例子只查候选，替换路径与任务参数。项目入口可将 script 设为 cwd 下的 tools/dispatch.py。

```js
const cwd = '/path/to/project', shared = '/path/to/Super-Codex'
const script = 'super-codex' // 也可指定受信任的绝对路径
const source = await tools.exec_command({workdir:shared, cmd:'cat agent_dispatch/desktop_bridge.js'})
if (source.exit_code !== 0) throw Error('检查共享入口')
const desktop = eval(source.output)
const argv = ['candidates','--goal','目标','--scope','docs']
text(await desktop(tools, cwd, script, argv))
```

### 分叉中断后接续

用上面的 desktop、cwd 和 script。总指挥从 list 或 task-status 核对同一任务的 ID、route 和 ticket。已有 planned fork 不再调用 fork_thread。只有原工具明确返回失败且已获派单授权时，才使用下列第一行。若仅核查已有子会话并接续，去掉 --failed。超时、通信中断、响应缺失或冲突不得填作失败。

```js
text(await desktop(tools, cwd, script, ['resolve-fork', id, ticket, '--failed', '--send'], true))
// 转为 rollover 后若中断，只运行下一行，勿重放旧凭据
text(await desktop(tools, cwd, script, ['rollover', id, '--send'], true))
```

桌面桥对新 plan / activate 的 --send 只调用一次分叉。明确的分叉失败回执触发核查，无法识别的响应留待核实。调度器在事务中检查凭据、绑定、投递和认领，按创建时间分页检查活动及归档会话，与预留时工作树清单对照。唯一匹配的子会话优先核验并绑定。多候选、额外新树、来源或基线不符即停。无子会话且明确失败才在原 ID 下作废旧票并预留独立工作树，记录 fork_failure。新会话只接收本单目标、范围、验收、关联任务和核验过的基线及黑板摘要，不继承父对话，不替代原作者。创建许可只发一次。迟到子会话会阻止后续创建、绑定或派发，原票不能再绑定。创建结果不明时仅查登记，送达不明时仅补核同次回执。

项目 Python 入口在分叉明确失败后，如果原起点正好是 `--after` 指定的已验收提交，先核对主线祖先、当前范围、前置任务文件与所有已验收改动。完全相符时保留前置提交的完整文件树，防止遗漏该提交继承的构建依赖。绑定前复核版本与验收记录，冲突时保留现场。

早期已绑定的分叉回退单若有 `rotation.verified_dependency` 且在开发前因缺依赖挂起，可用 `repair-base <原单> --source <已核实前置单> --inputs <缺失依赖路径或目录...>` 预览。必须覆盖全部差异，禁止删除、修改原单写入范围或替换来源。仅原执行端可追加 `--apply <预览令牌>` 将干净的绑定树快进到核对过的完整文件树，再 `resume` 继续原单。预览与补齐均不改主目录文件。

### 桌面观察和投递

- 指定来源时把 argv 换为 `['plan',id,'--follow',sourceId,'--goal',goal,'--accept',accept,'--scope',path]`。入口支持 candidates、plan、activate、bind、sync、send、resolve-fork 和 rollover，按需添加 --desktop。仅在用户直接授权时为 plan、activate 或 bind 追加 --send，或使用 `['send',id]`，并将 desktop 的第五个参数设为 true。不要额外传递旧会话 ID 或自行发送第二次。
- 入口按台账解析目标，查询 list_threads 的最近 50 项。明确目标未列出或为 notLoaded 时，使用 read_thread(includeTurns=false) 补查一次，只传身份、目录、状态、活动标记及查询前的时间。桌面明确 idle 时可省略 activeFlags。服务必须确认身份、未归档、队列为空、无审批、最后一轮完成且轮次稳定。未到换班阈值且明确占用走分叉，双端未加载、观察超过 30 秒、状态冲突或未核实上轮均不能按空闲复用。候选未覆盖时指定 --follow 补查，仍未知则核对原会话和待办，待状态明确后更新观察。不要强制恢复、凭空填写或因未知直接另建工作树。
- 原生预留后入口自动刷新元数据并调用 confirm-native 再核实一次，消耗单次确认。仅在有效期内发送原请求，回执迟到仍按本次预留核对。服务直投沿用 turn/start。工具与调度器 之间没有签名或原子发送保证。状态变化、进程退出、确认失败先查台账及原会话，禁止重发。
- receipt 只读标准输入的原生响应，核对任务、预留令牌、threadId 和新 turnId，接受直接对象、structuredContent 和单条 JSON 文本包装。明确未提交才记 failed。错目标、缺字段、冲突、异常或超时记 unknown。认领优先，历史不可改写。入口在进入 shell 前去掉消息内容，台账只登记结论和轮次证据。即使结论为 unknown，也保留匹配目标的有效轮次指纹防止后续任务重放，不作为已发送证明。同一令牌补登时即使结论不符也只合并新增的本线程指纹，不改变既有结论或认领状态。回执写入失败时只将返回的 stdin 对象序列化后交给 pendingReceipt 命令，不重做发送。旧 desktop --prepare 仅用于兼容手动派发。
- 共享和项目隔离测试需要 Python 及 Node.js。测试进程只在启动夹具时剔除继承的 AGENT_/MOBILE_ 交付任务、文件描述符和整合阶段。锁内可直接运行完整测试，夹具自身仍使用真实 Git、SQLite 与交付锁，桌面调用由夹具模拟，触发模型审查会使测试失败。

- 以下仅适用于升级前已预派的等待记录。若 `--follow` 的原任务已完成，正等待其他会话释放范围，先按上一步对排队 ID 用 `desktop <id> --prepare`。预留两分钟内由原会话在原工作树运行 `wait-ready <id>`，默认最多等 600 秒，`--seconds` 上限 900。等待期间核对进程与期限，不占交付锁。冲突解除且基线、分支、依赖均通过后，返回本轮启动词。仅此时执行 `claim`。预留后不再跨会话补发。超时、中止或原生送达未确认时保留待办，人工核对原会话后手动 activate。旧预派记录未预留时，释放事件照常尝试一次直接投递。
- `prepared` 表示已取原生提示，`sending` 或 `uncertain` 结果未知，`sent` 表示服务返回 turn ID 或原生工具明确接收，`claimed` 才是执行端已认领。执行会话在绑定工作树运行提示中的调度脚本 `claim <id>`，重复认领立即停止。`recover <id>` 查原进程、锁、断点与补丁状态。未认领失联时由总指挥核实原轮次、进程和干净基线，确认未执行后才能 `withdraw <id> <核实依据>` 取消该单，迟到的认领会被拒绝。已认领任务不能撤回。旧 blocked 保留原会话和已验记录，核实阻塞原因后由原会话 resume。已整合的用 `deliver --resume <id> bash -eu` 只补后续步骤，勿重复应用补丁。

#### 原生回执判定表

支持本地工具返回的对象和 receipt 标准输入的 JSON。JS 仅投影必要字段，所选调度器统一读取四个位置：直接对象或 MCP 外层、structuredContent、content 数组的 text 块自身、块内单层 JSON 对象。不递归解释消息正文、嵌套包装、附件或任意元数据。JS 对象在到达桥前已被宿主解析，无法恢复已折叠的同名键。文本 JSON 与标准输入保留重复项。

先取证再判定。缺少上一轮标识的旧预留仍保留轮次证据，结论为 unknown。JSON 对象任意层的重复键都会阻止确认。每个位置沿祖先链核实目标和本地主机，冲突的分支不贡献证据，兄弟分支不相互继承身份。明确归属的合法轮次取指纹并集，顺序和重复不影响结果。文本块自身额外字段、多个块或重复键会阻止确认，但其可归属的指纹仍保留。同线程历史查重，补登不改写原结论。撤回后持原令牌到达的匹配轮次也只留指纹，不能重新认领或恢复投递。不能用指纹启动恢复或确认投递。

按当前预留令牌与本地线程核对。直接对象、structuredContent 和单条文本 JSON 都是载荷。包装外层也提供证据，不覆盖内层。每份载荷必须有匹配的 threadId，外层可省略身份，但携带 turnId 时也须有匹配的 threadId。hostId 省略时沿用本地预留，显式值仅允许 local。错误标记、无效类型、重复键、身份不符、矛盾或不完整的轮次均优先判 unknown。

| 所有来源的证据 | 轮次 | 结果 |
|---|---|---|
| submitted、success 仅为 true 或缺省 | 每份载荷均有相同的新 turnId，未见于预留前的台账或其他任务的回执 | accepted |
| 至少一处 submitted 明确 false，其他 submitted 和 success 仅为 false 或缺省 | 全部省略 turnId | failed |
| 其他组合，包括仅 success=false、正反并存、显式 null 或空值 | 任意 | unknown |

状态仅接受 accepted、sent、success、completed、inProgress 作为肯定证据，其余显式状态视为未知。布尔位缺省不表态，数值和字符串不能代替布尔值。unknown 保留迟到认领，不重发。已认领优先，相同结论和轮次可重复登记，历史结果不可改写。到期后禁止发起投递，已发出的回执可迟到。

未认领任务暂停期间收到的回执只留防重证据。恢复后同一预留的回执统一按 unknown 处理，禁止再次确认发送，允许原执行会话认领一次。撤销过的任务仍不可认领。

## 有限巡检

默认未启动。经授权由当前总指挥从主目录启动项目命令 `python3 "$dispatch" patrol --ticks 12 --interval 300`。默认仅检查，单独加 `--apply` 才执行下述动作。省略次数只检查一次。命令可在后台作为限时进程运行，不需要主聊天轮询。按轮打印状态，单实例互斥，探测失败按 2、4、8、16 轮退避。清空、到期、换班或收到 SIGINT / SIGTERM 时停止，不启动服务、不唤醒总指挥、不修改自动化。进程退出后不会自行重启。

- 首次投递只限已授权跨会话释放、从未提交且当前明确空闲的任务。此前为 native 时还须确认仍是同一已完成轮次。已有待发、活动、等待授权、阻塞、用户停止、结果未知的任务不重发。
- 允许自动恢复的验收步骤，先在已整合且可安全续验的节点运行 `checkpoint <id> <review_token> '<已验>' '<下一步>' --recoverable`。仅对有服务端 turn ID 的已认领任务开放。普通断点继续手动恢复。巡检只处理同一轮明确 failed 的临时服务或网络错误，失败后等待 60 秒，超过一小时转人工。要求会话明确空闲、队列为空、交付锁可用、提交和整合证据未变。
- 每个断点最多发起一次恢复。执行端先在主目录按提示 `claim-recovery <id> <token>`，核查原进程已停再接续。未确认接收时核对 `watch` 和原会话，禁止补发。自动恢复不会执行整合或代替人工验收。

## 原执行会话自行交付

只操作绑定给自己的任务 ID。独立工作树核对基线和范围，开发、测试并仅提交本次差异。到主目录执行 `review <id> '<提交与测试>'`。只读任务不改项目文件，核实后直接登记结果。

1. 写任务用 `deliver <id> bash -eu` 运行本次交付脚本，或在终端中保持该 shell 到验收结束。它持有 Git 公共目录的 `agent-delivery.lock`，并发占用会拒绝执行。锁内串行完成整合、复测、项目验收和登记。命令退出释放锁。禁止后台拆跑、删锁或绕过锁抢写。
2. 持锁后重新核对最新主目录分支、HEAD、已有改动及本轮提交。只应用 `git diff --binary <base> <head>` 的范围内增量，先 `git apply --check`。同文件不同位置可以串行应用。真实冲突交给执行 Agent 处理。Agent 必须比较任务目标、主目录最新代码和分支增量，选择合并、重写或保留主目录内容，记录判断依据并运行受影响测试及必要回归。只有 Agent 无法安全判断、可能丢失用户代码或测试持续失败时，才登记 blocked。不得把普通冲突转回用户决定，不得重置、覆盖已有成果或整体提交。整合后从主目录复测。所有写任务的 done 均持锁反向检查本轮补丁。验证后执行 `done <id> <证据>`，附加规则由项目入口决定。
3. 整合后及长测前用 `checkpoint <id> <review_token> '<累计已验摘要>' '<下一步及证据位置>'`，令牌取本轮 review 或最新断点。中断后用 `watch <id>` 只读查看本任务，核对进程、提交、已整合内容和测试结果，确认无人执行再持锁接续。不要重复整合或沿用旧包。返工用 `resume <id> '<原因>'`，重新 review。
4. 验收失败或无法核实，用 `blocked <id> '<已做步骤和原因>'`，保留已整合成果。解阻后 resume 并复核。只在本执行会话报告提交、测试、验收结果与遗留项，不回传主聊天。新完成记录不产生待消费通知，`unread` 和 `ack` 仅兼容历史。

### 返工、交付恢复与交叉验收

在项目主目录用 `audit <id>` 只读核查，无桌面调用。原生 Go 检查已核对写任务的 Git 增量。兼容入口同时显示可复用凭据、缺项、下一步及基线漂移。旧库缺少可信核对记录时保留人工复核。普通 `recover` 仍按角色检查桌面。阻塞后先核查，只有需要改代码时才 `resume` 并重新 `review`。

- 原绑定执行会话可直接运行不带脚本的 `deliver <id>`。持锁核查历史同一绑定的审查提交、祖先关系、范围、逐文件内容和可执行位。主目录与目标相同的路径跳过，其余路径必须精确匹配原基线或历史核对版本。仅应用缺失部分，记录原始提交、各路径起点和补丁摘要，回到待验状态。中断可再次运行。遇到额外改动、特殊文件或冲突时，把具体文件、三方版本和测试要求交回执行 Agent 做整合判断。Agent 完成整合后必须重新 review、复测并回传证据。自备脚本的旧形式仍按原约定执行，部分已入时禁止重放累计脚本。整合成功不表示验收完成。
- 移动端适配项目仍用 `python3 tools/dispatch.py`。返工核对、恢复、交付和模拟器入口自动查找当前构建。须有唯一有效提供方结项、来源绑定、当前源码指纹、目标提交实物及三端截图校验。只复用安装与构建证明。旧记录缺少匹配的测试目录指纹时须核实相关测试。要求补验时可显式使用 `simulator <id> --fresh`。
- 原执行会话确认当前任务的三端实看、功能及界面证据后，可直接用 `done <id> '<验收摘要>' --viewed --functional '<测试和功能证据>' --ui '<界面证据>'`。由锁内核验选取来源，失败不改状态。实际证据须替换占位符。普通自验沿用 `--simulators <run> --viewed`，同时提供上述两个证据参数会记录当前测试目录指纹。通过 `audit` 可查来源事件与反向引用。其他线程不能代签。
- 正常复用或同步时，对已核实的线性额外提交保留 `refs/agent-recovery/` 引用。兼容入口还可验证取消任务后的接替链，链尾已整合但待验的任务只可证明文件版本，须另有有效同构建凭据。未核实空闲、归属或实物一致时保留原树。

## 本地交付核对

所有任务沿用 `review <id> '提交与自测证据'`。默认使用本地核对，不调用 `codex exec` 或自动启动模型。智能路由另按项目启用风险分流和独立复核。已进入必审流程的任务遇到版本不符、撤权或缺少复核时须保留待验。见[候选入口与恢复](docs/v2-pilot.md)。

- 绑定会话先完成自测并提交。主目录入口检查认领状态、工作树、分支、基线、范围、差异和干净状态，写任务必须有差异。自测说明不能为空，执行者负责测试结果的真实性。
- `watch <id>` 的 local_review 记录本轮写任务、线程、基线、提交和路径。交付、断点、恢复和结项仍核验提交。对象变化时先 `resume`，重新自测并 `review`，不能复用旧令牌或项目回执。
- 已有历史 panel 原样保留。升级前正在验收且带 panel 的任务仍校验原批准，缺失或失效时须先 `resume` 再本地核对。已阻塞任务不会自动放行。旧审查若尚在执行，先核实进程和最新状态再接续。历史结论不作为新一轮本地核对结果。
- 交付锁、整合验证与项目验收照常执行。`--exempt` 仅影响项目验收。旧 Reviewer 实现和审查记录保留。候选的两步复核单独登记，不能把历史批准当成本轮判断。

### 历史审查统计

在项目主目录用 `python3 "$dispatch" review-stats` 只读汇总本项目台账，每个任务只取最新快照。有效轮数、复审次数和要求修改次数分开统计。平均耗时仅算有计时的 CLI 调用。Token 仅统计已返回的各项 usage，缓存输入单列，不能再加到总输入。失败的调用、独立保存在台账外的审查和缺失历史数据不估算。

可用 `review-stats --labels 本地判定.json` 读取人工核实结果。文件是以 finding_ids 中的“attempt/序号”为键，值为 confirmed 或 false_positive 的 JSON 对象。误报率仅用已裁定意见作分母，无样本时为 null。通过复审不等于之前误报。标注不写回台账，也不会改变审批。

### 巡检 issue 分类

`inspection` 默认隐藏无变化且无需处理的 known 项，`inspection --all` 查看完整快照。
执行端用 `blocked <id> '<具体证据>' --kind <类型>` 记录原因。优先使用结构化标签，保留原始证据。可用类型为 `code_blocked`、`integration_blocked`、`test_blocked`、
`acceptance_deferred` 或 `external_deferred`，其余归 `unknown_manual`。每项包含
`action_required`、`attention_reason`、`next` 和 `evidence_source`。游标失效会标记
`cursor_invalid` 并按当前快照降级复核，避免批量制造 unknown。

## 本机交付通知

在 macOS 上按仓库启用一次。通用项目在 Git 公共目录创建空文件 `agent-notifications.enabled`，移动端适配项目用 `mobile-notifications.enabled`。可用 `git rev-parse --path-format=absolute --git-common-dir` 定位。移走标记即停用，不改系统设置。

- 只有写任务在验收后成功提交 `done` 才触发。只读、豁免、取消、普通阻塞、重试和进度更新静默。移动端适配项目仍须通过原项目入口，核实两个 iOS 版本和 Android 的设备证据与实看，或按项目规则复核同版本共享构建。
- 先由执行方处理代码、测试和整合问题。仅在缺少用户决定或权限、已无可自主推进的方案时，使用 `blocked <id> '<完整内部证据>' --kind external_deferred --needs-user '需要用户决定的具体问题'`。按实际原因填写类型，验收延后不可加此选项。问题最多 100 字。通知只展示任务目标或任务编号及问题，勿写凭据、私密数据和日志。
- 由提交命令直接请求 macOS 通知中心，不需要轮询、守护进程或唤醒总指挥。不要手工重复推送。每个任务的完成和每个不同问题各尝试一次。Git 公共目录中的 `<前缀>-notice-<摘要>` 记录提交状态，pending 或 unconfirmed 时只核实，不重放；submitted 只代表提交成功，展示受系统权限和专注模式控制。通知失败不撤销已验证的交付。

## 本机按风险派单

在项目主目录执行 `super-codex route-status`。移动端适配项目也可用 `python3 -B tools/dispatch.py route-status`。只有显示 `enabled=true` 的项目才走下面的流程。未选择的项目沿用原流程。仓库检出本身不会自动启用。已选择的项目保留原指挥、台账、交付锁、项目验收和既有在途任务。

通用项目初始化后，由当前负责人在已获授权时执行以下命令。示例中的文件需要替换为项目中的实际目标。

~~~sh
super-codex plan title --goal '将页面标题改为松果手记' --accept '标题正确，其余内容不变' --scope index.html --send
super-codex route-status title
~~~

- 不传 `--send` 只登记计划，随后用 `send title`。有前置任务的等待计划使用 `activate title --base HEAD --send`。禁止用手工绑定、作者自评或旧整合令牌替代智能单复核。
- 自动复用仅限同项目、同范围、同基线、已完成且核实空闲的原会话。指定 `--base HEAD` 可选择新工作树。无法确认归属、权限、待用户决定、原任务占用、依赖缺失或基线变化时停下。
- 目标、验收、路径和完整净差异共同决定风险。局部文案只用一名执行者。交互或多文件任务要求专项场景。授权、状态、存储、并发等改动先独立锁定反例再揭示差异。明确违反交还原作者修正一次，第二轮不通过或证据不足时保留待验。可显式使用 `--risk high`。规则依赖静态特征，低风险标记不能覆盖实际高风险信号。
- 仅使用本机已登录的 ChatGPT 通道和受限的隔离会话。写任务在独立工作树留本地提交。只读分析仅依据提交的材料。`route-status` 只查本地台账，不连接会话。`--wait 0` 发送后立即返回，默认有界等待 90 秒。等待或停下时返回码 2。`route-resume title` 只接续同一个请求，可能按原授权开始后续复核或修正。结果未知时禁止重发或改名重试。
- 单次授权 30 分钟。`route-revoke title` 阻止后续发送和交付，不能撤销已经发生的执行。取得同号回执后用 `route-revoke title --settle` 结束占用，保留现场。已过期或撤回的迟到回执只能核对。未发送的计划可直接撤回。无后台轮询。
- `phase=accepted` 仅进入项目验收。原负责人用 `deliver title` 在交付锁内核对并应用净差异，通过实测后再 `done title '实际验收结果'`。移动端适配项目仍用项目脚本和既有三端验收要求。必须看见 `project_state=done` 才算结项。
