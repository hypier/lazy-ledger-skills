# V2 离线迁移与验收

只在当前开发树和专用临时根运行。需要本地 Git 对象 `24e434b23d48e7820399e3696805aece0744e465`。旧版计算从该对象提取 Python 代码到临时目录，禁用缺对象时的远端获取。工具不随日常程序发行。原生入口只读显式指定的隔离快照，没有默认发现、同步、切换或覆盖命令。

## 原生旧账入口

用隔离的只读源目录和独立私有临时根。使用物理绝对路径，禁用网络和同步。所有输入文件须为普通单链接文件，不能经符号链接。下面的 `L` 为原生旧账 JSON 路径，`M` 为独立确认清单 JSON 路径，`H`、`MH` 分别为两者预先核准的原始字节 SHA-256 小写十六进制。`T` 为私有可写临时目录，`D` 为其中尚不存在的候选库。示例使用 Bash 或 zsh。

```sh
src=(--ledger "$L" --sha256 "$H" --manifest "$M" --manifest-sha256 "$MH")
python3 -IB tools/migrate_v2.py "${src[@]}" --preflight --scratch "$T"
python3 -IB tools/migrate_v2.py "${src[@]}" --database "$D"
python3 -IB tools/check_v2.py   "${src[@]}" --database "$D" --scratch "$T"
```

逐步执行，任一步非零即停止。预检只在内存转换并与旧侧逐项比较，未调用写内核。正式迁移使用内核验证和私有暂存，成功才发布无覆盖的新库。最后单独验收七视图、九表和恢复。验收失败须隔离原候选，工具不会删除或覆盖已存在的文件。程序调用为 `migrate_v2.migrate(L, H, D, manifest=M, manifest_sha256=MH)`、`check_v2.oracle(L, H, T, manifest=M, manifest_sha256=MH)` 和 `check_v2.verify(L, H, D, T, manifest=M, manifest_sha256=MH)`。单独调用 oracle 不读取候选库。

### 快照和确认清单

直接传旧版 `lazy-ledger-docs`、`store_version=1`、`schema_version=2` 的原始主文件。禁止改标签或包装成测试包。主文件名为 `book.json` 时，配套目录是同级 `book-runtime/`，只检查 `pending.json` 是否存在、读取 `user-profile.md` 的唯一标记区块、`runtime.json` 和主文件声明的 `change-history/<SHA256>.json`。发现待恢复事务即拒绝。内嵌历史直接按主账摘要绑定，不启用旧版加载器、扩展、锁、恢复或历史同步。

确认清单是单独的 UTF-8 JSON，结构示例如下。摘要占位符需替换为核准值。完整合成输入的生成逻辑见 `tests/test_sqlite_migration_native.py` 的 `example`。

```json
{
  "version": 1,
  "snapshot": {
    "source_commit": "24e434b23d48e7820399e3696805aece0744e465",
    "ledger_id": "old-book", "revision": 1,
    "ledger_sha256": "<H>", "profile_sha256": "<profile digest>", "runtime_sha256": "<runtime digest>"
  },
  "book_id": "candidate", "tz": "Asia/Shanghai",
  "confirmed": {
    "accounts": {"H": {"role": "household", "owner_id": null}},
    "members": {}, "member_ids": {}, "rows": {}, "work_sources": {}
  }
}
```

- 清单摘要绑定来源版本、同一快照的旧账 ID、修订、各材料摘要、新账 ID、账本时区和逐项确认。新旧 ID 须不同。摘要证明字节一致，来源真实性依赖独立核准的清单。工具不替操作者作确认。主文件和清单不接受重复键。
- 若经核准的旧快照原本就没有档案或运行清单，分别将 profile_sha256 或 runtime_sha256 显式写为 null。工具会验证对应文件确实不存在并使用固定旧版对该情形的内存默认值，不生成文件。已登记摘要的文件缺失、文件存在却标为 null、缺已引用的历史分片均拒绝。没有旧导入批次的独立文件行可只保留凭证，单列为 unbatched_rows，不宣称整份账单完整。
- `confirmed` 沿用下文各项语义。全量账户须列出角色和持有人，空值表示没有已确认的持有人。历史改名只认经核实的同一账户 ID 的前后像或 `account_aliases[旧名称] = 账户ID`。仅在缺失时用 `original_ids[退款ID] = 原支出ID` 补确证的原单。与原值或来源行明确关系冲突即拒绝。普通合并只处理经确认的卡支出和平台主单，未提供合并时保留原交易。
- 只有日期的原始凭证保持日期精度。来源行须匹配金额与标识，平台消费和卡入账并存时不用卡入账时刻替代消费时刻。缺少明确来源的中午、午夜、整分钟等用 `rows[旧单ID].time` 给出有据的原始 ISO 值。无时差的时间按清单的账本时区解释，不支持冲突的来源时区、歧义本地时刻或推算日期。
- 余额范围从已确认的 `account`、`scopes` 或 `observations["i:j"]` 获取，i 是 imports 从 1 起的序号，j 为该批 observations 从 1 起的序号。示例 `{"3:1":{"confirmed_cash_balance":["H"]}}`。若两种金额并存，须分别列明 `reported_balance`、`confirmed_cash_balance` 的实际账户集合。同范围同日多次记录必须能由原始 recorded_at 唯一排序。
- `issuer_domains` 给银行和信用卡凭证逐单绑定发行方，不能拿付款户推定。normalized 与 csv 的通用号不建强号，仅文件摘要与正行号识别重放。每个原始文件行只能有一个主单。已登记的批次须有文件摘要、来源、笔数、金额、覆盖期和可复核的逐行去向。逐行证据可来自旧 reconciliation 或 dispositions。若缺逐行去向，须有独立核实的 `confirmed.statements[文件摘要]` 列表，每项含 line、state 和可选的旧单 id。不能从笔数相等推出全部为 new。
- 需要原件补核时，`snapshot.statement_sha256` 列出已登记批次的原文件摘要，原始字节放在确认清单同级 `statements/<SHA256>`。仅用固定旧版解析器读取已验摘要的字节。候选方向、金额等须有原始证据，不能从新分类反推。取消行按旧控制数计入，不生成新交易。工具不推测缺失的原件行、未知处置或发行方。
- 旧侧从固定 Git 对象和原档案直接复算，`oracle(...)["receipt"]["original_v2"]` 保留原始笔数、旧账户余额、逐月旧口径与预算、工作款链及旧可用余额。basis、corrections 和 statements 分列确认影响与目标口径。回执及 Python 返回值包含私有业务信息，禁止直接打印。命令行只输出计数和固定错误码。
- 预检可返回 `checks` 分项计数和 `coverage` 已识别批次、材料齐全批次、可定位行及已过基础核验的流水数。身份、摘要或结构失败会先停止。常见检查包括 `snapshot`、`source_identity`、`profile_digest`、`history_binding`、`statement_dispositions`、`statement_evidence`、`row_owner`、`time_evidence`、`source_time_conflict`、`issuer`、`refund_original`、`work_source`、`scope_accounts`。覆盖计数不能代替完整验收。

### 新版匹配器如何使用历史删除凭证

匹配器另查初始化回执。文件摘要和正行号、平台交易号、已核实发行方的银行或卡流水号，
任一命中都会阻止重记。发行方由 `confirmed.issuer_domains[已删旧单ID][来源]` 给出。
没有批次或行号时仍保留可核实证据，标为 `unbatched`，缺少的定位字段保持 null。
`coverage.historical_deletions` 统计删除凭证，非零的 `unbatched_deletions` 为其中的子集。
旧回执只有计数或凭证不足时，按[导入核对流程](../references/reconcile-imports.md)人工复核。

## 合成复跑

在仓库根目录使用独立子 shell，先设置临时根。macOS 用物理路径避开 `/tmp` 的符号链接。

```sh
root=$(mktemp -d /tmp/v2-synthetic.XXXXXXXX)
root=$(cd "$root" && pwd -P)
export HOME="$root" TMPDIR="$root/" XDG_CONFIG_HOME="$root" XDG_DATA_HOME="$root"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_ALLOW_PROTOCOL=''
unset LAZY_LEDGER_FILE LAZY_LEDGER_HOME PYTHONPATH
python3 -I -B tests/test_sqlite_migration.py -v
python3 -I -B tools/benchmark_v2.py --scratch "$root" --size 5000 --trials 20
```

每次使用新根，首条只生成合成包并打印其 SHA-256。

```sh
digest=$(python3 -I -B tests/test_sqlite_migration_fixture.py "$root/demo.json")
python3 -I -B tools/migrate_v2.py --package "$root/demo.json" --sha256 "$digest" --database "$root/new.db"
python3 -I -B tools/check_v2.py --package "$root/demo.json" --sha256 "$digest" --database "$root/new.db" --scratch "$root"
```

`migrate_v2.migrate(package, sha256, destination)` 校验后将全列字典、初始观察和迁移回执交给 `write.load_initial`，要求返回 1。任何失败均弃用该候选，不得在原路径重试。`check_v2.verify(package, sha256, database, scratch)` 用旧版独立生成预期，经 A 只读连接及 C 的 `read_fixed_sql` 完整读取后逐键核对，并用 `query` 核验七视图、分页和月度分类预算，另做完整性与外键检查、同包再迁、A 备份恢复和重导字节比较。业务行按主键排序。工具仅输出成功计数或脱敏错误，退出码非零即未放行。

## 输入与确认

文件是 UTF-8 的 `lazy-ledger-v2-synthetic-1` 对象。完整示例见 `tests/test_sqlite_migration_fixture.py` 的 `package()` 和 `external()`。字段包括新 `book_id`、`tz`、旧 `ledger`、结构化 `profile`、`runtime`、`history` 和 `confirmed`。分片使用摘要到原文字符串的映射，内嵌日志使用空映射。旧操作和分片不写入新操作表。

- `confirmed.accounts` 逐户给出角色、已确认的持有人 ID 或空值、可选核对组。`members` 和 `member_ids` 分别是成员字典与旧值映射。`scopes` 固化组成员，两种余额共存时单独提供 `cash_scope`。仅明确授权 `preferences=true` 时合并旧偏好。
- `issuer_domains[旧单ID][provider]` 明示发行方。先按旧行确定 `bank/<issuer>` 或 `credit/<issuer>`，再将凭证归到 `merge` 确认的平台主单。弱派生号只留档。导入行去向、源方向合计、覆盖期和原单对照保留在本地回执。
- `work_sources` 将来源键映射到工作户 ID 或外部主体的空户值。`rows` 按原单确认 `time`、`day_order`、`work_source`、外部退回 `return`、有据的独立往来 `neutral` 或 `refund`。退款逐份列原付款份号、金额和成员。普通余量份号为 `main`，代付份为 `pay/0` 等，按旧链接从零编号。原收入拆分保留原 ID。
- `changes` 逐项列确认过的变动，格式为变动类型、冒号及旧 ID。支持 `role`、`archive`、`day`、`merge`、`external`、`refund`。缺项或多项均阻断。私有回执保存修正前后以及逐月原始、旧调整、新确认口径。未解决的时间、归属、来源、控制数或资金链冲突必须先在合成源侧处理。

## 同机性能对照

Darwin 27.0.0 arm64、Python 3.14.2、SQLite 3.51.3。旧版取固定基线的 `business.execute`，
新版取 `query.query` 和经过授权的单步 `write.write`。两者禁用联网及历史同步，
均从 `benchmark_v2.rows(5000)` 生成单户五个月的同一批合成记录。2032 年 11 月汇总命中
1,000 笔，写入为 12 月新增 317 分支出。每格 20 次，最近秩分位数，单位毫秒。

| 请求 | 版本 | 冷进程 p50 | 冷进程 p95 | 常驻 p50 | 常驻 p95 |
|---|---|---:|---:|---:|---:|
| 月汇总 | 旧版 | 128.471 | 130.519 | 27.086 | 27.405 |
| 月汇总 | SQLite | 69.754 | 71.144 | 3.583 | 3.752 |
| 单笔写入 | 旧版 | 182.025 | 184.695 | 95.180 | 99.213 |
| 单笔写入 | SQLite | 68.293 | 69.282 | 1.221 | 1.458 |

冷进程计 Python 启停、驱动和导入。常驻复用进程，丢弃一次预热，SQLite 每次仍重新开关连接。
均计加载、业务处理和结果 JSON 编码。每次用同一合成种子的全新副本，SQLite 种子已关闭并完成检查点。
制备、复制、事后落盘检查不计时。未清操作系统缓存，未计 HTTP、浏览器、网络和 Git 快照。
本次月汇总冷进程和常驻 p95 分别下降约 45%、86%，写入下降约 62%、99%。结果仅适用于该合成工作负载。

```sh
python3 -I -B tests/benchmark_sqlite_days.py "$root"
python3 -I -B tests/benchmark_sqlite_recognition.py "$root"
```

逐日探针用同一 5,000 笔样本，核对逐日合计与月汇总一致。每项预热 1 次后测 20 次。
单月一次回环 HTTP 的 p50/p95 为 3.515/3.698 毫秒。顺序执行 30 天汇总并复用
一个只读连接为 6.032/6.075 毫秒。按 v5 三路并发请求 30 天的回环 HTTP 为
23.542/26.188 毫秒，包含每次请求处理、连接开关和传输，未计页面渲染。

另测跨月损失识别，各 40 次。普通现金日期使用 tx_day，跨月分配的 recognized_on 分支
仍扫描 allocations。1,000 至 10,000 份的虚拟机步数从约 3,100 增至 30,100。
10,000 份复用连接为 0.209/0.218 毫秒，重开连接为 0.503/0.529 毫秒。此处重开连接
没有启动新进程。冻结结构未增加索引，长时间跨度的逐日读取仍有重复扫描成本。
