# 确认规则与成员

先区分一次纠正和长期授权。频率、商户别名、相同金额或账户余额均不能自动设定规则。
明确授权后，走[统一预览确认](request.md)，并检查受影响字段。每项 `rule` 要有
`match_key` 与逐条 `confirm=true`，只带获准的 merchant、aliases、category、
account_id、fixed_cents、method、kind、enabled 或 expires_on。锁价必须单独确认。
到期日按账本当地日含当天，失效、过期或已删除的规则不能补缺。
删除配置须在对应条目中同时写 `delete=true` 与 `confirm=true`，再确认整次预览。

`settings` 可更新 members、categories、display 字典及 default_account_id。
先核对当前内容，保留无关项。`account` 使用 id、name、type、role、owner_id、
recon_group、opening_cents、opening_confirmed、archived，可显式指定 default。
持有人和流水归属分别确认。修改设置与记账共用版本、日志及撤销，不编辑档案或缓存。
