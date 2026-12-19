# 账本结构与口径

单库由 meta、accounts、transactions、allocations、source_refs、operations、
budgets、merchant_rules 和 balance_observations 组成。只能通过运行接口读写。
数据库金额、控制数和差额为整数分，录入 amount 为十进制字符串。

查询返回 revision 和 data。列表含 rows、分页前 total。transactions 含原单、分配与凭证。
summary 按分配统计 totals、counts、members 和 daily。categories 与 category_counts
按收入、支出、退款分别列直接分类及笔数，空分类归入「未分类」。每份金额只归一类，
工作所得扣减在收入中列负数。budgets 的父分类包含子分类，不能把各级相加作为支出。
members 区分普通未标注
untagged 和工作未分配 unassigned。accounts 返回含期初及收支的账面余额，排除工作户计算
家庭合计。work_funds 区分当期所得和截止日累计已核、待核及自有余额。
budget 返回按月和分类的有效额度。reconcile 返回每个范围的 latest 和 history。

transactions 的 day 始终是收付日。支出分项可带不早于收付日的 recognized_on，
影响统计和预算月份，不挪动现金。按统计口径查明细时，report_days 和 report_cents
只反映符合条件的分项。原单的 cents、allocations 与 refs 仍完整返回。
同一笔分多天确认时，日笔数之和可能大于月笔数。accounts 的 unknown_count 是
未指定账户的流水笔数，相关金额不计入任何账户余额。

来源证据随 operations 一起备份。source_refs 只关联现存交易。初始化回执的
historical_deletions 留存迁移前的删除凭证，导入回执的 transfer_sides 记录
银行凭证域、流水号及源方向。恢复会校验凭证结构。旧回执缺明细时依照
[导入核对流程](reconcile-imports.md)处理，不能由计数还原凭证。

确认余额用 reconcile 动作，条目含规范 JSON 字符串 scope_key、observed_on 和有符号
整数 cents。单户范围为 `["account",["H"]]`，合核为 `["group",["H","K"]]`，
账户编号排序去重。确认值减同日同范围账面值为差额。同日后写优先，撤销可回落。
仅记录确认事实，不能反写期初、改余额或添加虚构流水。
