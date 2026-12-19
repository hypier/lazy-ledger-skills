# 预算

用 budget 视图查询要核对的月份。设置时走[统一请求](request.md)，
`action="budget"` 的条目包含 month、category、cents 或十进制 amount。
空月份表示模板，空分类表示总额，同月仅覆盖相同分类模板。
支出按家庭消费分配的毛额汇总，父类只计一次，退款单列。
核对 limit、spent 和 remaining。负剩余额为超支，零值不能视为缺失。
