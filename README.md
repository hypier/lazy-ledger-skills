# Lazy Ledger · SQLite 隔离开发版

当前入口只用于本机合成验收。运行完整工作台需要同一工作树已集成
`ledger_core` 的数据库、写入、解析、资金、查询与备份模块。入口测试可以单独运行。

## 启动

在仓库根目录使用受信任的本机终端。以下示例只创建一个新空库。所有命令都显式指定
位于私有临时目录下的数据库，不读取环境中的账本位置。请勿传入个人数据。

```sh
scratch=$(mktemp -d /tmp/ledger-demo.XXXXXXXX)
export HOME="$scratch" TMPDIR="$scratch"
db="$scratch/demo.sqlite"
scripts/ledger init --db "$db" --book-id demo
scripts/ledger query --db "$db" --view accounts
scripts/ledger serve --db "$db" --port 0
```

打开终端打印的本机 `/app` 地址，用 Ctrl+C 停止。服务仅接受回环地址。
同源检查、页面内容安全策略和请求大小限制始终生效。页面不需要 AI。

| 任务 | 页面操作 |
|---|---|
| 收支、退款、账户划转 | 「记一笔」选性质和真实账户。转账填两端。进入「流水 → 编辑」可更正、拆分、核销或删除单笔。保存删除回执编号，在「更多 → 撤销操作 / 恢复」预览恢复 |
| 导入与对账 | 「更多 → 导入账单」选文件、来源、发卡方和账户映射。核对控制数及取消行，逐行关联或另记。证据冲突时整批不写 |
| 账户与成员 | 「账户」可设置成员、账户类型、用途、持有人、默认户和期初。用「确认余额」选择单户或组合，核对详情查看当日差额 |
| 工作款 | 「工作资金」查看代管、已核及待核。新单在「成员与工作款分配」逐份填用途、金额和关联。代付退款填写原出款编号与原代付份。已入账出款从流水中选择原单核销 |
| 统计与预算 | 「统计」按月份查看收支、分类和成员。「预算」设置总额或分类额度，月份留空为模板。退款单列，预算看毛支出 |

写入须检查预览中的分配、差额和摘要，再确认保存。修改任何内容后重新预览。
页面不接受直写。只有受信任的本地操作者可用 [CLI 单步模式](references/request.md)。
详情见[运行边界](references/runtime.md)、[账单解析](references/reconcile-imports.md)和[备份恢复](references/history.md)。

## 隔离回归

在前述临时环境内运行。WebKit 项需 macOS 和本地 Swift 编译器，其他平台省略环境开关。
入口测试使用测试内的解析、写入与查询替身，检查请求、同源限制、回执和页面交互。
真实账务、并发和恢复需要集成后单独验收。

```sh
RUN_ENTRY_WEBKIT=1 python3 -IB tests/test_sqlite_entry.py -v
node --test tests/test_sqlite_entry_forms.mjs
```

页面源码位于 `frontend/openui/src`。仓库包含浏览器资源与 `assets/openui/build.json`
摘要。常规构建需要工作树内已有锁定版本依赖，在 `frontend/openui` 运行 `node build.mjs`。
