# 账本结构与口径

单库由 meta、accounts、transactions、allocations、source_refs、operations、
budgets、merchant_rules 和 balance_observations 组成。只能通过运行接口读写。
数据库金额、控制数和差额为整数分，录入 amount 为十进制字符串。

查询返回 revision 和 data。列表含 rows、分页前 total。transactions 含原单、分配与凭证。
summary 按分配统计 totals、counts、members 与分类毛支出。members 区分普通未标注
untagged 和工作未分配 unassigned。accounts 返回含期初及收支的账面余额，排除工作户计算
家庭合计。work_funds 区分当期所得和截止日累计已核、待核及自有余额。
budget 返回按月和分类的有效额度。reconcile 返回每个范围的 latest 和 history。

确认余额用 reconcile 动作，条目含规范 JSON 字符串 scope_key、observed_on 和有符号
整数 cents。单户范围为 `["account",["H"]]`，合核为 `["group",["H","K"]]`，
账户编号排序去重。确认值减同日同范围账面值为差额。同日后写优先，撤销可回落。
仅记录确认事实，不能反写期初、改余额或添加虚构流水。
