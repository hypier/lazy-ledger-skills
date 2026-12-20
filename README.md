# Lazy Ledger · SQLite

CLI、同源网页和技能共用 SQLite 读写接口。日常账本放在子模块 `book/` 的 `book.sqlite`，
与代码同一目录，并由独立私有仓库管理。旧版迁移和性能验收使用[离线合成工具](tools/migration_v2.md)，不随技能包分发。

克隆本仓库后执行 `git submodule update --init`，再把 `book` 目录权限收成仅本人可访问。

## 启动

日常使用省略 `--db`，先运行 `scripts/ledger which` 核对库路径、编号和修订。
合成验收仍在仓库根目录使用受信任的本机终端。以下示例只创建一个新空库。隔离命令都显式指定
位于私有临时目录下的数据库，不读取环境中的账本位置。请勿把个人数据传入隔离验收。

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

日常按实际收付日记账。出差时记支出，收款时选「报销到账」，自动归入「报销收入」，无需找原单或分摊到其他月份。
混合收付默认记全额。明确的[走账](references/record.md#走账)可以标整笔或指定金额，
只影响账户余额，不计家庭收支，也不产生待核销款。已有普通流水可用「编辑 → 走账与分项」更正。

| 任务 | 页面操作 |
|---|---|
| 收支、退款、账户划转 | 「记一笔」选性质和真实账户。转账填两端。进入「流水 → 编辑」可更正、补充凭证、拆分或删除单笔。保存删除回执编号，在「更多 → 撤销操作 / 恢复」预览恢复 |
| 导入与对账 | 「更多 → 导入账单」选 CSV 或 TSV 文件、来源、发卡方和账户映射。核对控制数及取消行，逐行关联或另记。证据冲突时整批不写 |
| 账户与成员 | 「账户」可设置成员、账户类型、用途、持有人、默认户和期初。用「确认余额」选择单户或组合，核对详情查看当日差额 |
| 代管款（可选） | 需要跟踪待转余额时，按[分配与核销](references/record.md#work-allocations)处理。「工作资金」保留已有代管及核销明细 |
| 收支趋势 | 「总览」展示每日支出趋势和支出分类。「统计 → 按日期」可切换支出、收入、退款，趋势和分类一起更新。点图下的金额或分类查看对应流水，点「全部」展开分类。预算、余额和还款可在下方展开 |
| 个人月报 | 「统计 → 查看月报」展示所选月的结余、预算进度、整月趋势和全部分类。点选日期看当天收支和退款，点近 12 个月趋势中的月份对照收入分类。下方可查成员分摊、预算明细、当前余额与还款计划 |
| 月度对比 | 「统计 → 按月份」对比截至所选月的近 12 个月收支，点月份查看收入分类。无记录的月份以「—」标注 |
| 分类与预算 | 「统计」可按分类查看收入或支出占比，也可按成员查看收支。「预算」设置总额或分类额度，月份留空为模板。退款单列，预算看毛支出 |

写入须检查预览中的分配、差额和摘要，再确认保存。修改任何内容后重新预览。
页面不接受直写。只有受信任的本地操作者可用 [CLI 单步模式](references/request.md)。
详情见[运行边界](references/runtime.md)、[账单解析](references/reconcile-imports.md)和[备份恢复](references/history.md)。

## 隔离回归

在前述临时环境内按改动范围选择检查。日常记账改动用合成库验证预览、确认和查询。
改动网页表单或报表时，运行对应的 SQLite 前端测试。

```sh
python3 -IB -m unittest discover -s tests -p 'test_sqlite_entry.py' -k same_preview_confirm_and_query
(cd frontend/openui && npm test)
```

需要核对桌面和手机的实际操作与落盘回执时，在装有 Swift 的 macOS 上运行
`RUN_ENTRY_WEBKIT=1 python3 -IB -m unittest discover -s tests -p 'test_sqlite_entry.py' -k webkit`。
发布时另查 `python3 -IB scripts/package_skill.py --validate-only` 和 `tests/test_installed_skill.py`。
迁移测试需要本地固定基线 Git 对象。

页面源码位于 `frontend/openui/src`。仓库保留工作台的 JS、CSS 和完整构建摘要
`assets/openui/build.json`，可直接运行和打包。使用锁定版本的依赖，在
`frontend/openui` 运行 `node build.mjs` 可重建全部资源。旧版渲染器的
`renderer.js`、`renderer.css` 和 `validate.cjs` 仅在本地生成，不随工作台分发。
请将构建产物与同版本的 Python 查询接口一起验收。发布前核对本机 `which` 的选库、身份和版本。
