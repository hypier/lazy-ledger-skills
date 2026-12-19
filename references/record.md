# Record And Correct Transactions

Read [bookkeeping-rules.md](bookkeeping-rules.md) for field inference and [habits.md](habits.md) when defaults or usual amounts matter. Let the agent resolve natural-language meaning before selecting the write command; do not treat the parser's first proposal as authoritative.

## Choose The Write Path

| Input | Action |
|---|---|
| One or more understood events on the selected book, including different accounts and dates | One [request](request.md) with `action="record"` and `items` |
| Simple text needing parser rules | `record` request with `text` |
| A missing amount in an otherwise clear group of independent purchases or ordinary income | `record` with `save_clear=true` with all original lines |
| Follow-up amount or a correction to an unchanged ordinary row in the same receipt | `resume` with answers or corrections |
| Other mixed additions and edits, explicit relationships or a saved review step | One reviewed `proposal prepare` and one `proposal commit --receipt` |
| Hypothetical example or “这种账怎么记” without a write request | Explain the treatment; do not add a row |
| Parseable but worth checking | `preview`, then `record` |
| Missing amount without an active user-confirmed fixed-price rule | Ask for the amount |
| Type could change totals | Ask whether it is expense, income, refund, or own-account transfer |
| One receipt or one-purchase image | Extract visible fields and preserve source evidence in a reviewed proposal |
| Several visible rows or a long screenshot | Follow [image-batch-import.md](image-batch-import.md) |
| Official statement or cross-source import | Follow [reconcile-imports.md](reconcile-imports.md) |
| Correction or deletion | Find the existing row, then update/delete by ID |

## Work transfers

For “5 万里面 3 万是收入，2 万是走账”, an amount-only preview is safe.
It returns one draft with `needs_confirmation`. It cannot authorize a write.

```json
{"action":"preview","text":"5 万里面 3 万是收入，2 万是走账"}
```

Explain “这笔共 50,000 元，其中工作所得 30,000 元，暂未分配，另有 20,000 元代管待转。”
Check for the original by source ID, amount, time and both accounts. If the
match is unclear, ask which movement the user means. For a new movement,
confirm the date and both accounts. Require explicit `role="work"` on the
source account. Never infer roles or income shares from names or old rows.

With a confirmed new transfer, use the current record context and send one
item. These examples use synthetic account IDs, versions and tokens.

```json
{"action":"preview","target":"record","expected_revision":7,"context_token":"v7","original":"5 万里面 3 万是收入，2 万是走账","items":[{"type":"transfer","occurred_at":"2026-12-01T09:30:15+08:00","account":"work","to_account":"family","amount":"50000","splits":[{"id":"earn","kind":"income","amount":"30000"},{"id":"held","kind":"custody","amount":"20000"}]}]}
```

Check one row, both ends, date, total, parts, revision and token. For an
authorized save replace `action` with `record`, remove `target` and add a
unique `operation_id`. Preserve the rest exactly. Check `count=1` and
`added[0]` for the actual ID. Never use partial saving for a split.

For a matched bank row, preview with `target="update"`, `id`, guards and
`splits` only. Commit with `action="update"`, the same fields and a new
operation ID. Check `updated.id`, original time, source reference, both
accounts and parts. Do not create a second transfer. Only if the user
explicitly says “本人两万，宝宝一万” would the update look like this.

```json
{"action":"update","id":"tx-in","operation_id":"allocate-1","expected_revision":8,"context_token":"v8","splits":[{"id":"earn","kind":"income","amount":"20000","member_id":"本人"},{"id":"earn2","kind":"income","amount":"10000","member_id":"宝宝"},{"id":"held","kind":"custody","amount":"20000"}]}
```

Read `work_funds` and look for a matching actual payment across months.
Confirm the receiving account paid it, the full timestamp is no earlier than
the receipt, the pair is absent from `custody_settlements`, and both
`pending` and `custody_remaining` cover the amount. Use complete, current
`/api/view` rows. Refresh on missing or stale fields. Preview and commit
**only the additional link** on the existing payment.

```json
{"action":"preview","target":"update","id":"tx-out","expected_revision":9,"context_token":"v9","custody_settlements":[{"incoming_id":"tx-in","split_id":"held","amount":"8000"}]}
```

If the payment really occurred and is missing, preview one `record` item
with the link instead. Use the actual date and amount, an `expense` for
a payment to another person or a `transfer` back to a work account.

```json
{"action":"preview","target":"record","expected_revision":10,"context_token":"v10","items":[{"type":"transfer","account":"family","to_account":"work","occurred_at":"2027-01-04T15:20:00+08:00","amount":"12000","custody_settlements":[{"incoming_id":"tx-in","split_id":"held","amount":"12000"}]}]}
```

Retry identical writes with their original operation IDs. After each save
check the returned row and the fresh outstanding amount as of the payment
date. Undo linked settlements first if an authorized correction requires
changing an allocation. Never manufacture a payment from a future plan.

## Record and preview

Pass one JSON object on stdin to `scripts/ledger request`. The examples below
use synthetic tokens, operation IDs and revisions. Use the current
`context --task record` guard pair for reviewed writes. Send one item for
each authorized event and retain `original` as evidence.

```json
{"action":"record","operation_id":"batch-1","expected_revision":8,"context_token":"current-token","save_clear":true,"original":"早餐12，打车36，咖啡忘了多少钱","items":[{"type":"expense","amount":12,"category":"餐饮","note":"早餐"},{"type":"expense","amount":36,"category":"交通","note":"打车"},{"type":"expense","amount":null,"category":"咖啡茶饮","note":"咖啡"}]}
```

Report two saved items totaling 48 and ask for the coffee price. Only use
`save_clear=true` when at least one item is complete and the remaining independent
items lack only the amount. Keep totals, splits, transfers, reimbursements,
advances, refunds and uncertain directions together for review. A rejected
request saves no rows. Submit a confirmed duplicate separately.

For “咖啡18，刚才的车费改成32”, read a fresh `context --task record`.
Verify the pending coffee in `pending_entries` and the ride in the successful
receipt. Keep its original `operation_id`, use the new revision and token, and
choose a new operation ID. Line numbers are one-based positions in the original
batch, including missing rows. Check `saved_lines` alongside `added`.

```json
{"action":"resume","resume_operation":"batch-1","operation_id":"follow-up-1","expected_revision":9,"context_token":"refreshed-token","answers":[{"line":3,"amount":18}],"corrections":[{"line":2,"amount":32}]}
```

This adds one item, updates one, and reports 62 in `batch_totals.expense`.
Omit either array if unused. Leave unanswered lines out. Use
`{"line":3,"skip":true}` only when the user explicitly discards that item.
Check `pending`, `corrected` and `skipped_lines`. A skip alone has no month
or balance change. Use the receipt that added a row when correcting its amount
or category. If the row has changed, is linked, or is imported, inspect its
current state and use a reviewed correction. Never select a target by recency
alone. If the user changes the date or account of a pending row, resolve those
facts separately before writing.

Each item needs `amount` and `type` (expense, income, refund or transfer).
Optional fields are `date` or `occurred_at`, `account`, `to_account`, `method`,
`category`, `merchant`, `note`, `tags`, `confidence`, `advance` and
`excluded_from_totals`. Use both account IDs for own transfers and credit
card repayments. Ask if either is missing. Use `advance: "open"` for money
expected back. Use a reviewed proposal for an explicit refund or reimbursement link.

For a text preview, inspect `rows` and resolve any `needs_account` or missing
amount before saving. A card suffix must identify a single account. Include
both ends of a withdrawal. Keep quantity and total separate by submitting an
explicit item with the paid amount when necessary.

```json
{"action":"preview","text":"原价45 实付38 星巴克"}
```

```json
{"action":"record","text":"原价45 实付38 星巴克","operation_id":"coffee-1","expected_revision":10,"context_token":"preview-token"}
```

If `record` reports `likely_duplicate`, show the candidates. Only after
confirmation send `allow_duplicate=true` with guards on that single event.

Take the revision from the current `context --task record` and read its profile.
Use one unique request ID per authorized write. Retry identical input with that
same ID. A stale revision requires a fresh context and review.

For a reviewed proposal involving edits or explicit relationships,
follow [runtime.md](runtime.md) to prepare one request with an operation per
event and the original evidence. Check possible duplicates before preparing.
Keep both accounts on each transfer. Inspect the preview, including every
normalized row and the context revision, profile and runtime tokens, then run
`proposal commit --input <saved-proposal.json> --receipt`. Retry only that
same saved proposal. Use the normal record path for habit matching, automatic
refund linking and advance settlement.

When correcting a just-recorded row, locate it with the conversation context or `transactions`, then update only the requested field. Do not turn that correction into a permanent merchant preference unless the user says to remember the rule.

If the explanation suggests a recurring practice, follow [habits.md](habits.md)
to propose a scoped habit. Keep the current correction separate from permission
to remember it. A clear “以后都这样记” authorizes saving that rule; “这次这样记”
does not. Check existing confirmed and pending notes before suggesting it again.

## One Receipt Or Image

- Record only fields visible in the source.
- Paid amount wins over original/list price.
- Preserve exact date and time when visible.
- Keep a truncated merchant name truncated and lower `confidence`.
- Do not attach a temporary chat-cache thumbnail path.
- If the image contains multiple rows, stop and use the batch screenshot workflow.

## Correct Or Delete

Locate the target by its receipt or a filtered request. Narrow multiple candidates
before acting. Use the returned ID, revision and write token. The following
writes illustrate separate choices on the same version. Delete only after
explicit confirmation. A correction gives no authority to create a rule.

```json
{"action":"transactions","period":"yesterday","keyword":"星巴克","details":true}
```

```json
{"action":"update","id":"tx_example","category":"咖啡茶饮","operation_id":"edit-1","expected_revision":11,"context_token":"query-token"}
```

```json
{"action":"delete","id":"tx_example","confirm":true,"operation_id":"remove-1","expected_revision":11,"context_token":"query-token"}
```

For a targeted undo, use `action="undo"` with `target_operation_id` from
the original receipt. Inspect the preview, then use `apply=true` only when
authorized, with current guards and a fresh operation ID.

## Accounts And Transfers

Use specific accounts when known. A payment channel is not necessarily the balance-bearing account; see [reconcile-imports.md](reconcile-imports.md) for imported payment data.

```json
{"action":"accounts"}
```

```json
{"action":"add_account","name":"示例储蓄卡","type":"bank","opening":12000,"operation_id":"account-1","expected_revision":12,"context_token":"accounts-token"}
```

Own-account movement and credit-card repayment are `transfer` rows with both source and destination accounts. Balance is opening balance plus income/refund/transfer-in minus expense/transfer-out.

## Budgets

```json
{"action":"set_budget","month":"2026-08","category":"餐饮","amount":2000,"operation_id":"budget-1","expected_revision":13,"context_token":"budget-token"}
```

Omit `month` for a reusable monthly template. A month-specific budget overrides
the template for that category. Check `saved` and the returned `budget`.

## After A Write

Check `added` or `transactions`, the affected `balances` (including both
transfer accounts), `batch_totals`, `revision` and `history.state`.
When they match, reply directly. Fetch more data only for missing facts,
discrepancies or further work. A `replayed` result confirms the earlier
operation and may omit live balances and snapshot status. A `queued` snapshot
is still being prepared locally. For `history.state == pending`, the financial write is saved.
Retry only `history save`.

Reply briefly with the number of events and amounts by direction, plus any
missing facts or material exceptions. Keep IDs, evidence, budgets and account
balances available on request. Use the successful receipt to locate “刚才那笔”
even when it was backdated. Check the current row before correcting it.
