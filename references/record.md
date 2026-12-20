# 记账和纠错

先查询目标和当前版本，再用[统一请求](request.md)。同批实际事件一次提交。
金额用正十进制字符串，保留用户给出的时区和秒以下位数。仅日期就用
`occurred_at="2032-11-01"`、`date_only=true`，禁止补正午。多金额、用途或
账户含糊时先核对。内部转账和还款本金必须有真实两端，手续费另列。

明确标注 `source="manual"` 的普通收支省略 account_id 时，优先使用已确认的商户规则，
其次才用在用的家庭默认户。缺少来源标记的旧请求沿用原规则，不自动指定默认户。
显式传 null 表示未指定，须说明该笔未计入账户余额。导入、工作款、退款、转账均不套用
家庭默认户。普通内部转账只有一份 neutral 时可用 edit 同步更正原单与分项金额。

`edit/link/split/settle` 用条目内的 `tx_id` 定位。已有出款补核销只改分配。
普通编辑只提交更改过的流水字段，保留已有分配和凭证。补充凭证单独用 `link`，
不要在 `edit` 中重发 `allocations` 或 `refs`。
更正旧关联要提供完整 `previous_allocations`、新 `allocations` 和 `evidence`，
分项去掉 tx_id，先预览再确认。不可清空引用绕过依赖。
同一 expense 分项保留 part 编号时，省略 recognized_on 继承原确认日，显式 null 改回
付款日。调整日期前逐月核对 stats_delta.budgets。清空可选字段传 null，未修改的字段省略。

单删使用 `action="delete"` 和顶层 `tx_id`。恢复以新操作编号发起 `action="undo"`，
顶层 `target_op_id` 填删除回执编号。检查 `blocking_op_ids`，按依赖逆序处理。
不得重导已删除原单、覆盖凭证、重复撤销或撤销迁移基点。
后续有效操作即使把同一字段改回旧值，也须先处理。撤销涉及金额、账户或凭证变化时，
还需核对可能重复的流水。

## 走账

`record` 或 `import` 的普通 `income`、`expense` 条目可加 `pass_through`，用正十进制字符串填
走账金额（元）。等于原额时整笔走账，小于原额时只把余款计入家庭收支。不要同时传
`allocations`、`excluded_from_totals`、`work_source` 或 `work_receipt`。

例如从一个账户转出 300 元走账，另一个账户收到 500 元，其中 300 元是走账。
两笔分别填实际账户、日期和原额，都加 `"pass_through":"300.00"`。收入计 200 元，
支出计 0 元，无需配对。走账分项为 `neutral`，不增加代管余额。

更正没有关联、工作来源或另定确认日的简单收支和走账，用 `action="split"`，条目只传
`tx_id` 和 `pass_through`。传 `"0"` 可恢复普通收支。保留原流水及凭证，不重记。

## Work allocations

仅在需要跟踪代管、核销或维护已有分配时使用。普通报销按[收付规则](bookkeeping-rules.md)记录。
每笔真实资金移动只录一次。手动分配时每份提交
`part`、`kind` 和正整数 `cents`，总和等于原额。只在确认后填写 member_id。

- 工作户转家庭户用 transfer，外部公司直入用 income。明确 work_source，
  excluded_from_totals 为 1，拆成 earned 与 custody。仅所得计家庭收入。
- 代付用 expense，pay 指向 custody 的 parent_tx 和 parent_part。个人同付另列
  expense 份，含个人份时原单 excluded_from_totals 为 0。
- 原路退公司用 expense，退工作户用 transfer，均用 return 指向原 custody。
- 商家退款用 refund 和 original_id。代付退款用 pay_refund 指回原 pay，
  个人退款用 refund 指回原 expense。纯代付退款排除普通收支。退款恢复额度，
  禁止提前使用，跨月按实际发生日统计。同日先后仅凭事实填 day_order。
