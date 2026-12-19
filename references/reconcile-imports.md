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

## 核对特殊凭证

- 同时有支出、收入金额列时，`source_type` 保留原资金方向。还款本金用 transfer，
  明确两端后再确认。单列手续费、服务费按实际费用处理，消费退款用 refund。
- 同行转出、转入的流水号可以不同。确认同一笔再关联，真实两笔选择另记。
  已确认的转账两侧银行号和来源方向可在导入回执 `transfer_sides` 中核对。
- 没有平台交易号或已被其他平台交易占用的商户单号只作定位，随行号保留在回执 `locators` 中。
  同一原件可按文件摘要和物理行号核对。跨文件同号须结合商户和原件判断。
- `deleted_match` 且 `blocking_op_ids=["init"]` 表示迁移前已删。可明确跳过，
  不能撤销初始化。核对同一文件行、平台交易号或已确认发行方的银行及卡流水号。
  手工记账和补证也不能重新占用已删交易的强凭证。
- 回执中 `historical_deletions_unverified` 是缺失删除明细或未能确认发行方的
  历史记录数。`historical_deletion_rows` 列出本次与未定域旧号相同的行。
  即使没有具体行号，也应对照核准的原账和历史凭证人工复核。向用户说明缺口，
  逐次预览确认，禁止直接写入。
