# 统一请求与回执

CLI 用 `scripts/ledger write --db "$db" --stdin`。同源网页把同一个 JSON 对象发给
`POST /api/write`。AI 只用受控预览与确认接口。账本编号由可信主机提供，版本取当前查询值。
操作编号按新操作生成，下面仅为虚构样例。

```json
{"book_id":"demo","op_id":"sample-1","expected_revision":7,"action":"record","mode":"preview","dry_run":true,"items":[{"kind":"expense","amount":"3.17","occurred_at":"2032-11-01","date_only":true,"account_id":"H","source":"manual","excluded_from_totals":0}]}
```

| 模式 | 要求 |
|---|---|
| preview | `dry_run=true`，省略 confirm 和 result_hash。核对规范行、冲突、逐行处置、余额、分配和统计变化 |
| confirm | 只有预览无冲突且取得摘要后才可确认。保留原始请求、操作编号和版本，仅改为 `mode="confirm"`、`dry_run=false`，添加 `confirm=true` 和预览返回的 `result_hash` |
| direct | 仅受信任的本机 CLI 同时指定 `--direct`、`mode="direct"`、`dry_run=false`。可省摘要，传入则核验。仍需账本编号、版本、幂等和逐项授权。删除、解除关联和撤销始终预览确认 |

动作包括 `record/edit/delete/import/link/split/settle/undo/account/budget/rule/settings/reconcile`。
删除只带顶层 `tx_id`，撤销只带顶层 `target_op_id`。其余使用 `items`，导入还要传
`controls` 和 `file_hash`。客户端不能提供 SQL、路径、表名、逆操作或越权开关。

以回执的 `saved`、`replayed`、`op_id`、`revision` 为准。检查 `rows`、`balance_delta`、
`allocation_delta`、`stats_delta`、`dispositions`、`conflicts` 和 `result_hash`。
配置撤销须逐项核对 `config_changes` 中的 table、key 以及撤销前后的 before、after。
其中 null 表示该项不存在。同批导入逐行处理冲突时沿用原操作编号，重新预览整个批次，
以免同批候选编号发生变化。缺失历史凭证的警告见[导入核对](reconcile-imports.md)。
`result_hash_required`、`result_mismatch`、`stale_revision` 要求重读后重新预览。
`op_id_conflict` 需查原操作。超时只重发同一确认包。重放命中旧回执时核对当前状态，
避免把已经删除或撤销的流水描述为新增。错误回执保留机器码与相关行号、候选及依赖编号。
