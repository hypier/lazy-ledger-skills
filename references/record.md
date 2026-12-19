# 记账和纠错

先查询目标和当前版本，再用[统一请求](request.md)。同批实际事件一次提交。
金额用正十进制字符串，保留用户给出的时区和秒以下位数。仅日期就用
`occurred_at="2032-11-01"`、`date_only=true`，禁止补正午。多金额、用途或
账户含糊时先核对。内部转账和还款本金必须有真实两端，手续费另列。

`edit/link/split/settle` 用条目内的 `tx_id` 定位。已有出款补核销只改分配。
普通编辑只提交更改过的流水字段，保留已有分配和凭证。补充凭证单独用 `link`，
不要在 `edit` 中重发 `allocations` 或 `refs`。
更正旧关联要提供完整 `previous_allocations`、新 `allocations` 和 `evidence`，
分项去掉 tx_id，先预览再确认。不可清空引用绕过依赖。

单删使用 `action="delete"` 和顶层 `tx_id`。恢复以新操作编号发起 `action="undo"`，
顶层 `target_op_id` 填删除回执编号。检查 `blocking_op_ids`，按依赖逆序处理。
不得重导已删除原单、覆盖凭证、重复撤销或撤销迁移基点。

## Work allocations

每笔真实资金移动只录一次。普通未拆收支由内核生成同类份。手动分配时每份提交
`part`、`kind` 和正整数 `cents`，总和等于原额。只在确认后填写 member_id。

- 工作户转家庭户用 transfer，外部公司直入用 income。明确 work_source，
  excluded_from_totals 为 1，拆成 earned 与 custody。仅所得计家庭收入。
- 代付用 expense，pay 指向 custody 的 parent_tx 和 parent_part。个人同付另列
  expense 份，含个人份时原单 excluded_from_totals 为 0。
- 原路退公司用 expense，退工作户用 transfer，均用 return 指向原 custody。
- 商家退款用 refund 和 original_id。代付退款用 pay_refund 指回原 pay，
  个人退款用 refund 指回原 expense。纯代付退款排除普通收支。退款恢复额度，
  禁止提前使用，跨月按实际发生日统计。同日先后仅凭事实填 day_order。
