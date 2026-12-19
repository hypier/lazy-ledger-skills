# V2 离线合成验收

只在当前开发树和专用临时根运行。需要本地 Git 对象 `24e434b23d48e7820399e3696805aece0744e465`。旧版计算从该对象提取 Python 代码到临时目录，禁用缺对象时的远端获取。工具不随日常程序发行。没有真实材料入口、切换或覆盖命令。

## 复跑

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

A/C 未合入时，磁盘测试可通过环境变量 `SQLITE_MIGRATION_SCHEMA` 指定临时根内从冻结稿唯一 SQL 块原样提取的文件。此时仅测试模块模拟接口，验证冻结 DDL、映射、核验流程和故障检出。缺少 DDL 时磁盘测试跳过。合入后测试自动选择实际内核，需另验 B 的实际重新导入与 C 的各业务视图。

以下命令在 A/C 合入后执行，每次使用新根。首条只生成合成包并打印其 SHA-256。

```sh
digest=$(python3 -I -B tests/test_sqlite_migration_fixture.py "$root/demo.json")
python3 -I -B tools/migrate_v2.py --package "$root/demo.json" --sha256 "$digest" --database "$root/new.db"
python3 -I -B tools/check_v2.py --package "$root/demo.json" --sha256 "$digest" --database "$root/new.db" --scratch "$root"
```

`migrate_v2.migrate(package, sha256, destination)` 校验后将全列字典、初始观察和迁移回执交给 `write.load_initial`，要求返回 1。任何失败均弃用该候选，不得在原路径重试。`check_v2.verify(package, sha256, database, scratch)` 用旧版独立生成预期，经 A 只读连接及 C 的 `read_sql` 逐键核对，并用 `query` 核验七视图、分页和月度分类预算，另做完整性与外键检查、同包再迁、A 备份恢复和重导字节比较。业务行按主键排序。工具仅输出成功计数或脱敏错误，退出码非零即未放行。

## 输入与确认

文件是 UTF-8 的 `lazy-ledger-v2-synthetic-1` 对象。完整示例见 `tests/test_sqlite_migration_fixture.py` 的 `package()` 和 `external()`。字段包括新 `book_id`、`tz`、旧 `ledger`、结构化 `profile`、`runtime`、`history` 和 `confirmed`。分片使用摘要到原文字符串的映射，内嵌日志使用空映射。旧操作和分片不写入新操作表。

- `confirmed.accounts` 逐户给出角色、已确认的持有人 ID 或空值、可选核对组。`members` 和 `member_ids` 分别是成员字典与旧值映射。`scopes` 固化组成员，两种余额共存时单独提供 `cash_scope`。仅明确授权 `preferences=true` 时合并旧偏好。
- `issuer_domains[旧单ID][provider]` 明示发行方。先按旧行确定 `bank/<issuer>` 或 `credit/<issuer>`，再将凭证归到 `merge` 确认的平台主单。弱派生号只留档。导入行去向、源方向合计、覆盖期和原单对照保留在本地回执。
- `work_sources` 将来源键映射到工作户 ID 或外部主体的空户值。`rows` 按原单确认 `time`、`day_order`、`work_source`、外部退回 `return`、有据的独立往来 `neutral` 或 `refund`。退款逐份列原付款份号、金额和成员。普通余量份号为 `main`，代付份为 `pay/0` 等，按旧链接从零编号。原收入拆分保留原 ID。
- `changes` 逐项列确认过的变动，格式为变动类型、冒号及旧 ID。支持 `role`、`archive`、`day`、`merge`、`external`、`refund`。缺项或多项均阻断。私有回执保存修正前后以及逐月原始、旧调整、新确认口径。未解决的时间、归属、来源、控制数或资金链冲突必须先在合成源侧处理。

## 旧版性能对照

同机 Darwin 27.0.0 arm64，Python 3.14.2，固定基线业务接口 `business.execute`，禁联网和 Git 同步。每项 20 次，毫秒，最近秩分位数。使用 `benchmark_v2.rows(5000)` 和 `request(action)` 复用同规模输入，单户五个月，2032 年 11 月命中 1,000 笔，写入为 12 月新增 317 分支出。

| 请求 | 冷进程 p50 | 冷进程 p95 | 常驻 p50 | 常驻 p95 |
|---|---:|---:|---:|---:|
| 月汇总 | 124.568 | 126.974 | 26.643 | 27.237 |
| 单笔写入 | 188.740 | 199.834 | 97.414 | 107.352 |

冷进程含 Python 启停、驱动和导入，常驻复用进程并丢弃一次预热。两者均含加载、业务处理和结果 JSON 编码，每次取同一合成种子的全新副本，事后检查落盘笔数。制备、复制、事后检查不计时。未清操作系统缓存，未计网络、HTTP、前端和 Git 快照。这一组数字只描述旧版。
