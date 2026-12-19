# 本机运行边界

使用工作树内的 `scripts/ledger`。可信主机显式绑定 `--db`，仅支持系统临时目录
`/tmp` 或 macOS 临时区内当前用户独占的私有目录，后缀为 .sqlite、.sqlite3 或 .db。
拒绝相对路径、链接、日常数据目录和已有恢复目标。禁止探测个人文件、热拷数据库、
使用环境回退、联网同步或把数据库写权限交给 AI。

只读查询使用 `query --view`，可选 `--start`、`--end`、`--account-id`、`--member-id`、
`--category`、`--offset`、`--limit`。日期含起日、不含止日。复杂只读分析使用
`sql --stdin`，由内核独占只读连接执行受限单条 SELECT。报表用
`query --view summary --report demo.json`，只传文件名，内核在专用 reports 目录独占发布。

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
