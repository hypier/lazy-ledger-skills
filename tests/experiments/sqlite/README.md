# Lazy Ledger SQLite 隔离实验

本目录基于第二轮 PR #3 的 `f4c4c6112a4460477e5bf9aef8ef3c50926e7314`。仅供工程验证，`.skillignore` 已排除 `tests/`。正式 CLI、JSON 仓库、公共层、技能和依赖均未改动。结论与测量见 [REPORT.md](REPORT.md)，逐轮数据见 [trials.jsonl](trials.jsonl)。

## 复现

在该基线加本目录的工作区根目录执行。使用带 sqlite3 的 Python 3.10+、本地 Git 和 POSIX 环境，实测版本见报告。不需要安装包或启动服务。

```sh
python3 -I -B tests/experiments/sqlite/lab.py test
python3 -I -B tests/experiments/sqlite/lab.py bench
```

第二条命令将进度写到标准错误，并将一行环境信息和 48 行分组结果写到标准输出。可重定向到新的文件复核。预期 5 轮共 240 个工作流，出现语义差异、Git 状态异常或缓存未命中会退出。测试中的一次 Git pending 提示来自故障注入。

- 入口只接受固定测试和计时任务。每次在本目录下新建 `.lab-*`，固定 HOME、临时目录、时区、账本与解释器，检查仓库内 `scripts/ledger which`，初始化合成账本后通过 `context` 读取并核对临时档案、能力、覆盖和令牌。Git 在临时 runtime 内，使用空全局配置、禁用系统配置和所有传输协议，只做本地手动快照。程序不调用模型或联网。正常结束自动清理。
- 每次测试用独立副本。计时只测两个请求，从 `context --task record|analyze|audit` 到一次业务命令。统一经过本仓库 `ledger_tool.main` 的参数解析、锁、计算、校验、输出及本地 Git。固定生成的 UUID、写入时间和 Git 日期便于逐项核对。相对日期分析仍使用机器日期，需在 2026 年 10 月结束后运行，跨日的时效性提示可能变化。
- 改前已在临时账本记录 JSON 行为。初始化后 schema 2、语义 2、修订 1，现金餐饮 11.32 元落账为修订 2，余额 −11.32 元，十月筛选汇总支出 11.32 元，月度净额 −11.32 元，体检 0 项，Git 留存两版，未同步。原有 `test_daily_record.py` 9 项通过。

## 实验边界和衔接

| 文件 | 职责 |
| --- | --- |
| `lab.py` | 仅合成输入、临时环境、上下文与 CLI 适配 |
| `store.py` | SQLite 入库、导回新 JSON、行变更、审计、快照故障恢复 |
| `projection.py` | 以分为单位维护账户流量和月支出，失效后走核心全量计算 |
| `regression.py` | 16 项回归，含子进程异常退出与旧格式兼容 |
| `measure.py` | 端到端计时、结果比对、查询计划、样本和资源计数 |

实验使用单线程、单命令作用域内的 `Adapter.bind()`，退出即恢复绑定。它保留核心的 `repository.save`、账务校验、变更生成、重复请求、提案与撤销、Git 身份检查及三文件快照。写入走完整的可移植历史路径，以获得核心的规范指纹检查。读取 `summary`、`list`、`checkup`、`month-check` 和上下文无需解码历史。仅 `list --month` 提前筛选日期，原有过滤、稳定排序、总数与截断逻辑照常执行。汇总和体检需要跨期对手、周期消费与全账余额，保留全量流水。其他组不需要增加接口或依赖。若改动 `repository.save`、`transaction.commit`、档案关联、语义或查询输出，须在新基线上重跑，当前测量不代表集成后的结果。

- `book` 保存流水顺序和其余元数据，`tx` 每笔一行，`audit` 每次变更一行。写入依照核心生成的前后值更新行并追加审计。恢复改写历史时完整重建。SQL 不对金额做浮点求和。档案和 runtime 继续是可读文件，SQL 事务同时记录待发布文档，恢复检查写前令牌，成功写入 Git 后才清除待办。中断后查看 `context.git.snapshot_pending`，使用实验内 `history save` 恢复。已提交业务只补快照，待办未清时阻止下一笔写入。
- `stats` 对变更前后行调用原有 `account_balances` 和 `counts_as` 处理现金与支出口径，增减整数分。账户修改、全量恢复或缓存失效时重建。触发器更新代数，缓存还绑定账本、修订、账户、币种、档案、runtime 和算法版本，另校验缓存正文。读请求发现失效会走原计算，不回写。显式 `store.rebuild` 或后续提交才重建。超大数及历史分以下精度保留核心路径。
- `store.import_json` 验证未分片或分片的当前 JSON 与配套文档。schema 1 先在合成副本上走核心迁移预览、备份、应用。转入前拒绝有待恢复日志、队列、坏分片或混币的输入。`store.export_json` 向新位置写出完整 JSON、档案和 runtime，实验用原仓库接口重新打开并续记。Git 仓库与设备本地配置不随三文件导出，实验单独拷贝合成 Git 历史用作对照。禁止将正式 CLI 指向实验数据库。

## 核对方式

同源合成账本含信用卡还款、两端转账、退款、垫款与部分归还、跨行核销、排除统计的支出、来源身份、成员字段、预算、规则及备注。对照默认 JSON 检查完整流水顺序、金额与取整、账户、统计、元数据、档案内容、能力、修订、操作回执、历史变更和各视图结果。绝对路径、与路径绑定的 token、Git 提交号分别核验后排除，撤销提案的摘要对各自原始提案和前一版本指纹单独核验。

回归额外覆盖同 ID 重试和异参冲突、过期修订、并发修改档案或 runtime、退回旧版本后续记、索引同时间排序和转入账户、无效批次回滚、损坏缓存、JSON 日志中断、SQL 事务提交前后及 Git 完成后强制退出、档案发布中断和 Git 不可用。跨存储操作以独立副本验证，没有双写、后台服务、正式迁移或自动切换。

## 复查原有回归与打包范围

下列命令在同一隔离环境运行与本实验有关的三份现有测试，再用临时目录名 `lazy-ledger` 满足原打包器的技能名检查。只验证清单，不生成发布包。

```sh
python3 -I -B - <<'PY'
from pathlib import Path
import shutil, sys, unittest

sys.path.insert(0, str(Path("tests/experiments/sqlite").resolve()))
import lab, package_skill

with lab.sandbox() as root:
    with lab.fixed_inputs("setup"):
        lab.fixture(root, 40)
    suite = unittest.TestSuite(
        unittest.defaultTestLoader.discover("tests", pattern=name)
        for name in ("test_daily_record.py", "test_checkup.py", "test_reporting_basis.py")
    )
    assert unittest.TextTestRunner().run(suite).wasSuccessful()
    stage = root / "lazy-ledger"
    stage.mkdir()
    for name in ("SKILL.md", ".skillignore"):
        shutil.copy2(name, stage / name)
    for name in ("scripts", "assets", "references", "tests/experiments/sqlite"):
        shutil.copytree(name, stage / name, ignore=shutil.ignore_patterns(".lab-*", "__pycache__"))
    name, files = package_skill.validate(stage)
    assert all(not f.startswith("tests/") for f in files)
    print(name, len(files), "packaged, 0 experimental files")
PY
```
