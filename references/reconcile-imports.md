# 账单导入与核对

使用受信任的本机输入。以下为虚构文件示例，输入只支持 CSV 或 TSV，来源可取 wechat、alipay、bank、credit 或 normalized。

```sh
scripts/ledger parse --db "$db" --stdin --format csv --provider bank --issuer demo --account-id H --source-tz Asia/Shanghai < "$scratch/statement.csv"
```

也可用 `--accounts '{"card":"H"}'` 指定来源名称到有效账户编号的映射。网页仅上传文件字节，
`POST /api/parse?provider=bank&format=csv`，Content-Type 为 application/octet-stream。
可在 X-Ledger-Options 传 URL 编码的 JSON 对象，字段限 issuer、account_id、accounts、
source_tz。上传在隔离目录内暂存，解析结束即清理。单次请求上限 5,000,000 字节。

发卡方键必须由操作者明确提供。银行和卡号域分别为 bank/发卡方 与 credit/发卡方。
保留流水号前导零、原始时间、仅日期标志和行号。解析不会保存，失败先检查格式和来源。

把解析结果的 `items`、`controls`、64 位小写十六进制 `file_hash` 原样放入
`action="import"` 的[预览请求](request.md)。不能丢弃正整数 row、source_type、
source_cancelled、凭证或空控制数。缺控制数注明「仅核行」，核对源笔数及各方向金额。
逐行核对新增、已存在、补证、源端取消、待核和已确认跳过。

相似记录由人逐行决定 `link_to` 或 `distinct_from`。已删除命中须明确跳过该行
（`skip=true`）或先撤销删除。强凭证冲突不能靠另记解除。任何变更都要重新预览，
未决或控制数不符整批不写。保存后查询账户、成员、工作款和统计，复核来源与差额。
