# Record And Correct Transactions

Read [bookkeeping-rules.md](bookkeeping-rules.md) for field inference and [habits.md](habits.md) when defaults or usual amounts matter. Let the agent resolve natural-language meaning before selecting the write command; do not treat the parser's first proposal as authoritative.

## Choose The Write Path

| Input | Action |
|---|---|
| One or more understood events on the selected book, including different accounts and dates | One [request](request.md) with `action="record"` and `items` |
| Simple text needing parser rules | `record --json --text` |
| A missing amount in an otherwise clear group of independent purchases or ordinary income | `record --save-clear` with all original lines |
| Follow-up amount or a correction to an unchanged ordinary row in the same receipt | `record --resume-operation` with answers or corrections |
| Other mixed additions and edits, explicit relationships or a saved review step | One reviewed `proposal prepare` and one `proposal commit --receipt` |
| Hypothetical example or “这种账怎么记” without a write request | Explain the treatment; do not add a row |
| Parseable but worth checking | `parse --text`, then add |
| Missing amount without an active user-confirmed fixed-price rule | Ask for the amount |
| Type could change totals | Ask whether it is expense, income, refund, or own-account transfer |
| One receipt or one-purchase image | Extract visible fields and `add --source image` |
| Several visible rows or a long screenshot | Follow [image-batch-import.md](image-batch-import.md) |
| Official statement or cross-source import | Follow [reconcile-imports.md](reconcile-imports.md) |
| Correction or deletion | Find the existing row, then update/delete by ID |

## Add Or Preview With The Legacy CLI

For the versioned `record --items` command, read `revision` and `write_token` from the same
`context --task record` response. Use a fresh request ID. Apply the current
explicit facts before consulting active scoped rules. Pass only the events
the user has authorized, one per array element. The core validates them and
keeps `--original` as operation evidence without reinterpreting its numbers.

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" record --json --background-history \
  --expected-revision "$REVISION" --context-token "$WRITE_TOKEN" --operation-id "$REQUEST_ID" \
  --save-clear --original "早餐12，打车36，咖啡忘了多少钱" \
  --items '[{"type":"expense","amount":12,"category":"餐饮","note":"早餐"},{"type":"expense","amount":36,"category":"交通","note":"打车"},{"type":"expense","amount":null,"category":"咖啡茶饮","note":"咖啡"}]'
```

Report two saved items totaling 48 and ask for the coffee price. Only use
`--save-clear` when at least one item is complete and the remaining independent
items lack only the amount. Keep totals, splits, transfers, reimbursements,
advances, refunds and uncertain directions together for review. A rejected
request saves no rows. Submit a confirmed duplicate separately.

For “咖啡18，刚才的车费改成32”, read a fresh `context --task record`.
Verify the pending coffee in `pending_entries` and the ride in the successful
receipt. Keep its original `REQUEST_ID`, use the new revision and token, and
choose a new `NEXT_ID`. Line numbers are one-based positions in the original
batch, including missing rows. Check `saved_lines` alongside `added`.

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" record --json --background-history \
  --expected-revision "$REVISION" --context-token "$WRITE_TOKEN" --operation-id "$NEXT_ID" \
  --resume-operation "$REQUEST_ID" --answers '[{"line":3,"amount":18}]' \
  --corrections '[{"line":2,"amount":32}]'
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
expected back. Use the explicit relationship flags below for an existing
refund or reimbursement link.

For a simple parser-assisted entry, use the same safeguards.

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" record --json \
  --text "昨天微信 星巴克 38" \
  --expected-revision "$REVISION" --context-token "$WRITE_TOKEN" \
  --operation-id "$REQUEST_ID" --background-history
```

Several lines or semicolon-separated items can be passed in one `--text` value. Prefer paid amount when the input also shows an original price. For a sentence containing quantity and total, pass the understood total explicitly rather than relying on positional number parsing.

Use `parse` when a proposal should be inspected without writing:

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" parse \
  --text "原价45 实付38 星巴克"
```

Useful overrides include `--type`, `--category`, `--merchant`, `--method`, `--account`, `--to-account`, `--date`, `--occurred-at`, `--tags`, `--source`, `--confidence`, and `--attachment`. Use `--related-id` and `--relation refund|reimbursement|repayment|split` for explicit links between rows. Use `--remember` only when the user asks to save a merchant rule.

If `add` exits with `likely_duplicate`, show the candidate and ask whether both are real. Use `--allow-duplicate` only after confirmation.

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

When correcting a just-recorded row, locate it with the conversation context or `find`, then update only the requested field. Do not turn that correction into a permanent merchant preference unless the user says to remember the rule.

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

Find the target first:

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" find \
  --text "昨天星巴克"
```

`find --text` is a lookup, so an amount is optional. Give whatever is known — merchant, date, or amount — and candidates are scored on the signals present.

When one target is clear, keep its ID and update only requested fields:

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" update \
  --id tx_20260707_ab12cd34 \
  --category 咖啡茶饮
```

Use `--occurred-at` to add an exact time without replacing the transaction. Add `--remember` when a category update should also save a merchant preference; ordinary corrections remain scoped to the row.

If several rows match, list concise candidates and ask which one. Delete only after the target is unambiguous:

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" delete \
  --id tx_20260707_ab12cd34 \
  --yes
```

## Accounts And Transfers

Use specific accounts when known. A payment channel is not necessarily the balance-bearing account; see [reconcile-imports.md](reconcile-imports.md) for imported payment data.

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" account list \
  --json

"$LEDGER_SKILL_DIR/scripts/ledger" account add \
  --name 招商银行储蓄卡 \
  --type bank \
  --opening 12000
```

Own-account movement and credit-card repayment are `transfer` rows with both source and destination accounts. Balance is opening balance plus income/refund/transfer-in minus expense/transfer-out.

## Budgets

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" budget set \
  --month 2026-08 \
  --category 餐饮 \
  --amount 2000
```

Omit `--month` to create a reusable monthly template. A month-specific budget overrides the template for that category.

## After A Write

Check `added` or `transactions`, the affected `balances` (including both
transfer accounts), `month` or `months`, `revision` and `history.state`.
When they match, reply directly. Fetch more data only for missing facts,
discrepancies or further work. A `replayed` result confirms the earlier
operation and may omit live balances and snapshot status. A `queued` snapshot
is still being prepared locally. For `history.state == pending`, the financial write is saved.
Retry only `history save`.

Reply briefly with the number of events and amounts by direction, plus any
missing facts or material exceptions. Keep IDs, evidence, budgets and account
balances available on request. Use the successful receipt to locate “刚才那笔”
even when it was backdated. Check the current row before correcting it.
