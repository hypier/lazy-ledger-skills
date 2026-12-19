# Lazy Ledger 3.2.1

以智能管家为主的本地记账 skill。用户提供事实和目标，管家负责记账、导入对账、预算、分析、复核与报告；专业角色按任务加载，普通记账不需要启动多个 agent。

本次重构在 `codex/ledger-butler-refactor` 完成。CLI 已缩为参数与分发入口，CLI 和 HTTP 共用业务服务。实施与验收见 [执行计划](product-design-audit/execution-plan-2026-10.md) 和 [验收记录](product-design-audit/release-3.0.md)。

当前开发分支已开始实施[智能记账与账目体检方案](product-design-audit/intelligent-ledger-2026-12.md)，保留原有 JSON 账本和历史格式。以下新入口可在本地副本试用，无需迁移现有账本。

| 要做的事 | 入口 | 结果 |
|---|---|---|
| 记一笔或一组 | 工作台「记一笔」或 [`request`](references/request.md) | 逐笔校验、一次提交，返回金额、余额及快照状态 |
| 一组里有几笔忘了金额 | 工作台「记一笔」或 [`record` 请求的 `save_clear` 字段](references/record.md) | 先记独立、明确的几笔。刷新后仍可逐笔补金额，或明确跳过 |
| 检查已有账目 | 工作台「更多 → 账目体检」或 `scripts/ledger checkup` | 优先展示三类待核问题，包括有依据的账单差异和余额差异。加 `--details` 查看相关流水，`--deep` 详查结构和历史趋势 |
| 归集出差支出 | 「更多」里的「临时归集」或 `scripts/ledger group` | 从行程、地点、商户等线索找候选，只统计已确认的流水，分列垫付和待收回金额 |
| 查看月度支出 | 「统计」或「更多」里的「月度支出体检」或 `scripts/ledger month-check` | 对比同期，解释次数、均价和一次性开销的影响，查看待核明细或临时排除某笔 |

后三项只读。用 `--month YYYY-MM` 限定月份，用 `group` 或 `month-check` 的 `--exclude 流水ID` 临时排除一笔。普通记账可加 `--background-history`，本地快照完成前回执显示 `queued`。已启用的写后同步方式保持不变，详见[历史与恢复](references/history.md)。

## 第五版工作台本地预览

在开发工作区根目录运行以下命令即可试用随源码提交的打包版。预览要求 Python 3，使用独立临时目录，不需要安装、配置账本或登录。

```sh
python3 -IB frontend/openui/test/preview-workbench.py
```

- 程序创建新的合成账本、档案和运行配置，打印进程号、路径和 Git 状态。确认 `git` 为 `off`，账本名为临时目录内的 `fixture.json`。将输出的 `http://127.0.0.1:<随机端口>/` 加上 `app` 后打开。访问同一端口的 `/api/health` 可核对实际路径。
- 预览使用本工作区的服务和已构建资源，只有回环监听。每次启动都会重建四个月的合成数据。可以增删改、撤销和设置预算，请勿填写个人信息。回到启动终端按 Ctrl+C 停止，正常退出时删除此次合成数据。重启重复上述命令并使用新输出的地址。
- 总览点「本月结余」可看成员、转账、工作和最近流水。选择「全部月份」进入全期流水，顶部汇总覆盖全账本，下方笔数随筛选变化。全期体检和待核对均可返回来源月。账户打开跨月流水，分类预算只查该月计入预算的支出。
- 全局搜索可用 `/` 或 Ctrl/⌘+K。前进、后退恢复本次浏览中的月份和筛选，重载会清空筛选。眼睛按钮控制本页和切页后的金额显示。隐私模式仅影响显示，旧版报告与独立归档仍含原始金额。
- 本地版本用 `git rev-parse HEAD` 核对，资源摘要见 `assets/openui/build.json`。改动源码后按下文重新构建，再运行 `npm test`。命令覆盖打包版、各组嵌套测试和独立 OpenUI 渲染。

### 工作资金与代管演示

从同一工作区运行 `python3 -IB frontend/openui/test/preview-workbench.py --work-funds`。
打开输出的 `http://127.0.0.1:<随机端口>/app#work_funds`。每次运行都新建独立合成账本，Git 关闭。
在启动终端按 Ctrl+C 停止。重新运行即可复位，其他实例不受影响。

1. 「总览」或「账户」可进入「工作资金」。在「账户 → 设置账户用途」明确指定工作账户。工作卡保留实账，单列在家庭资产负债之外。
2. 演示已导入一笔 50,000 元转账，银行单号为 `DEMO-ICBC-1101`。点「入账原单」可查来源，点「编辑」可改分项。30,000 元所得默认未分配。只有明确指定成员才填写归属。另有 20,000 元代管待转，家庭自有净额为 30,000 元。
3. 「核销」优先查找已有真实出账。演示可选择新增出账，家庭卡于 2026-11-10 转出 8,000 元，核销同额。再于 2026-12-04 转出余款 12,000 元并核销。按月查看，家庭账面净资产依次为 42,000 和 30,000 元，自有净额不变。选择已有出账只追加关联。
4. 新转账从「记一笔」选择工作卡转入家庭卡，填写总额，添加所得和代管，预览后确认。已有原单直接编辑。对话和 JSON 示例见[工作转账](references/record.md#work-transfers)。命令行可用 `account add/update --role work`、`record --items`、`update --splits`、`update --custody-settlements` 和 `work-funds --as-of YYYY-MM-DD`。交互式更新使用 [request](references/request.md)，或在 `update` 中同时提供 `--operation-id`、`--expected-revision` 和 `--context-token`。

## 已实现

- 共享账务内核：十进制金额、统一收支/余额/预算口径，明确转账、退款、垫付、部分结算与当期核销。
- 独立用户习惯文档：每次任务加载 `user-profile.md`；明确规则、历史观察和单次选择分开。未知付款账户保持未分配。
- 一致写入：锁、完整上下文校验、幂等回执、字段证据、操作记录、定向撤销和可恢复多文件事务。
- 受控演进：字段登记、迁移预览/备份/指标核对；自定义解析脚本与系统分离，登记、样例验证、本机授权后才运行。
- 导入对账：微信/支付宝 CSV、已声明布局的银行和信用卡 CSV、规范化 CSV/TSV、macOS 截图 OCR。来源去重、跨来源关联、总额核验；截图确认前不入账，退款不反推原支出。
- 可选 Git：建账时询问，不启用/仅本地/私有远程三种模式；私有 GitHub 建仓与核验、手动或已授权的写后同步、离线重试、三方合并、同来源身份统一、冲突计划、历史差异与新设备恢复。
- 主动复核：写后维护发现事项，支持待补充、忽略、暂缓、解决和按新证据重开；通知回执去重。
- `scripts/ledger open` 打开固定的 React 工作台。总览、流水、账户、预算、统计和更多都可离线使用。更多中可打开体检、待核对和旧版报告。统计页提供同环比和按日期、收支类型、分类、账户查看的图表及对应流水。只有点击「在本机解读」才会尝试调用浏览器已安装的模型。
- 按需展示：Markdown、JSON 和只读 HTML 共用报告数据，归档保存不可变快照。
- AI 自主展示：由 IDE 中的 AI 按问题直接生成 OpenUI Lang，支持嵌套布局、说明、分栏、标签页和折叠依据；也可生成独立 HTML/CSS/JS/SVG。组件能力与提示词从实际代码导出，脚本负责数据投影、校验、预览和归档，无需额外模型 API 或 MCP。
- 收支展示：收入来源、每日收入与支出趋势、独立收入/支出明细均可按需组合；全部交易支持类型筛选。收入指标、图表和独立明细使用同一账务口径，排除还款、垫付回收及不计入总额的记录。

## 使用

```sh
export LAZY_LEDGER_FILE=/path/to/personal/ledger.json
scripts/ledger init --git-mode undecided
scripts/ledger request --input '{"action":"record","operation_id":"unique-request-id","items":[{"note":"午饭","amount":28,"category":"餐饮","type":"expense"}]}'
scripts/ledger open
scripts/ledger request --input '{"action":"summary","period":"this-month"}'
scripts/ledger request --input '{"action":"transactions","limit":7}'
scripts/ledger checkup --deep --details
scripts/ledger report build --start 2026-10-01 --end 2026-10-31 --archive
scripts/ledger report build --start 2026-10-01 --end 2026-10-31 --format openui --archive
```

账本使用 `<文件名主体>-runtime/` 隔离画像、能力、报告和本机设置；建议放在 skill 安装目录之外。未决定 Git 模式时照常记账，不初始化历史或上传。

在已选定的账本上，简单记账和查询可直接发一次本地请求。已有上下文的修改、补记、删除、撤销和规则变更需要携带版本及令牌。网页写入统一携带操作 ID、版本和上下文令牌，删除须明确确认。接口、回执和兼容说明见[本地请求接口](references/request.md)。

AI 生成入口为 `report ui-spec` → 冻结报告 → `report data` → AI 编写源码 → `report validate` → `report compose`。支持 `--openui` 或 `--html-source`；`--replace` 可更新独立预览，`--archive` 保存源码和不可变快照。旧 `--layout` 入口保留兼容。AI OpenUI 校验需要 Node.js 18+，安装版无需 npm；HTML 的内容含义仍需 AI 核对。`report watch` 可监听源码，校验通过后自动更新本地预览，失败时保留上一版并输出诊断；不接管 IDE 的逐 token 输出。具体命令见 [生成式展示](references/generative-ui.md)。

```sh
scripts/ledger history configure --mode local
scripts/ledger history remote --repository OWNER/BOOK --create
# 用户选定目标后，明确执行创建/连接；此步仍不上传
scripts/ledger history remote --repository OWNER/BOOK --create --apply
scripts/ledger history sync
scripts/ledger history list
scripts/ledger history diff --commit COMMIT
```

新设备先 `history inspect --source URL`，再 `history clone --ledger NEW_PATH --source URL --expected-ledger-id ID --expected-commit SHA`；默认仅本地模式，扩展须在本机重新验证。具体模式和恢复范围见 [历史说明](references/history.md)。

## 支持范围

- 一个账本一种币种，不进行无依据的汇率换算。
- 内置 OCR 和扩展隔离执行支持 macOS；其他平台没有合格隔离器时拒绝执行扩展。核心账务不需要这些可选能力。
- XLSX/PDF 和未声明的银行布局通过宿主解析器或已验证转换器适配，不猜测任意文件结构。
- Git 快照包含账务、画像、能力及登记的扩展代码。来源附件、报告成品和本机授权不包含在恢复范围内。账务中的用户输入原文与路径完整保留；凭据及本机运行配置不进入快照。
- 不内置常驻调度服务。只有用户提出需求时，管家才使用宿主支持的调度与消息能力。
- GitHub 提供方流程使用模拟响应验证；没有创建、修改或上传真实远程仓库，也没有改动正式账本。

## 开发验证

旧 Python 兼容接口已移除，这是调用方需要迁移的变更：不再提供 `ledger_db`、`ledger_core.adapters.api`，`ledger_tool` 仅承担参数解析与命令分发，不再重导出业务函数。Python 调用方直接引用 `ledger_core.storage.documents`、`ledger_core.domain` 或对应的 `ledger_core.services` 模块；金额展示使用 `ledger_core.domain.money.format_money`，事件分类使用 `ledger_core.services.interpretation.classify_event_detailed` 返回的字典。CLI 和 HTTP 直接引用这些模块。OpenUI 生成规范为 version 2，JSON schema 从 `library.schema` 读取。

```sh
python3 -m unittest discover -s tests -v
python3 scripts/package_skill.py --validate-only
python3 scripts/package_skill.py /tmp/ledger-package
```

测试使用临时合成账本和本地 Git 远程，包含独立解压安装运行。HTTP 测试需本机监听权限；扩展测试需要 macOS 的实际隔离能力。标准 skill 元数据另使用 `skill-creator/scripts/quick_validate.py` 校验。

前端源码在 `frontend/openui/`，固定依赖与锁文件独立管理；构建结果在 `assets/openui/`，随 skill 分发。使用者不需要 npm。开发时在该目录运行：

```sh
OPENUI_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 npm ci --ignore-scripts
npm run build
npm test
```

浏览器测试使用隔离的无头 Chrome 和合成账本，检查金额、只读交互、注入防护、无网络请求、移动布局和错误降级。构建时更新资源摘要及第三方许可证；修改组件契约需同步更新 catalog 的 renderer 版本。不要直接修改打包 JS。

2026-10-18 已使用应用内浏览器和临时合成账本实际验收：收入/支出图表、独立收入明细、类型筛选、搜索与分页、日期选择、文本快照、无效源码保留旧版及修正后自动更新、自定义 HTML/SVG 交互、导入状态筛选。验收前后账本文件摘要一致。该记录不代表其他浏览器或全部移动设备均已覆盖。
