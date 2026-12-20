# 本机运行边界

使用本技能目录内的 `scripts/ledger which` 核对库路径、编号和修订。日常命令省略
`--db`。程序打开技能目录下子模块 `book/book.sqlite`。`book` 目录和账本文件限本人访问。
仅打开已有库，拒绝链接、其他路径和环境变量回退。账本与代码放在同一目录，升级代码时保留 `book` 子模块。

隔离测试用 `--db` 指定系统临时区内的私有绝对路径，后缀为 .sqlite、.sqlite3 或 .db。
初始化和恢复仅允许全新隔离目标。禁止探测个人文件、热拷数据库、联网同步或把数据库写权限交给 AI。

只读查询使用 `query --view`，可选 `--start`、`--end`、`--account-id`、`--member-id`、
`--category`、`--offset`、`--limit`。日期含起日、不含止日。`--db` 放在子命令之后。
以下示例查询合成账本中 2032 年 12 月前十天的餐饮支出明细，`$db` 由主机绑定。

```sh
scripts/ledger query --db "$db" --view transactions --start 2032-12-01 --end 2032-12-11 --basis expense --exact-category 餐饮 --limit 20
```

复杂分析用 `scripts/ledger sql --stdin --with-revision`，从标准输入传入
单条受限 SELECT。联表时给同名列加不同的 `AS` 别名。返回的 `revision` 与 `data`
行数组来自同一只读快照，空结果也有版本。省略 `--with-revision` 时仍只返回行数组。
跨查询或翻页时核对每次 `query` 和 `sql` 的版本，同一账本的版本不同就重读参与比较的结果。

临时 SQL 在 SQLite 执行进度和取行时检查 5 秒时限，最多返回 10,000 行、
5,000,000 字节 UTF-8 JSON（含版本外层，不含末尾换行）。超限整次失败，不返回部分结果。
遇到 `query_timeout` 先缩小区间或简化联表，遇到 `query_row_limit` 或 `query_byte_limit`
先聚合或精简字段，必要时按稳定的唯一顺序分页。不要整表拉取回执或凭证。

只读分析不用 `--report`。用户要求导出时用 `query --view summary --report demo.json`，
只传文件名，内核在专用 reports 目录独占发布。

流水默认按收付日查询。统计下钻使用 `query --view transactions` 加 `--basis`，
可选 income、expense、refund、net 或 net_expense，分别对应收入、支出、退款、结余、
净支出。按图中单个分类查看用 `--exact-category`，按预算分类含子类用 `--category`。
两者互斥。网页同源查询使用 basis、exact_category。详见[账本结构](ledger-schema.md)。

首次导出由 CLI 在库旁创建用户独占的 reports 或 backups 目录。已有目录须属于当前用户，
组和其他用户无访问权限。目录链接、已有同名报表和非私有目录都会被拒绝。

服务由 `serve --port 0` 启动。固定网页从 `GET /api/session` 读取身份和版本，
`GET /api/query` 读取视图。同源 POST 只支持 `/api/parse` 和 `/api/write`。
业务拒绝时 HTTP 返回 400，CLI 返回退出码 2，均需检查回执中的 conflicts。
禁止通过 HTTP 传数据库位置、执行 SQL、指定输出路径、恢复或开启直写。
受信任的启动器应隔离文件系统权限，仅给 AI 查询和预览确认能力。
