# Record And Correct Transactions

Read [bookkeeping-rules.md](bookkeeping-rules.md) for field inference and [habits.md](habits.md) when defaults or usual amounts matter. Let the agent resolve natural-language meaning before selecting the write command; do not treat the parser's first proposal as authoritative.

## Choose The Write Path

| Input | Action |
|---|---|
| A request to record one or several clear actual events | `record --json --text` or `add --text` in one call |
| Mixed events requiring different overrides per row | One reviewed `proposal prepare` and one `proposal commit --receipt` |
| Hypothetical example or “这种账怎么记” without a write request | Explain the treatment; do not add a row |
| Parseable but worth checking | `parse --text`, then add |
| Missing amount without an active user-confirmed fixed-price rule | Ask for the amount |
| Type could change totals | Ask whether it is expense, income, refund, or own-account transfer |
| One receipt or one-purchase image | Extract visible fields and `add --source image` |
| Several visible rows or a long screenshot | Follow [image-batch-import.md](image-batch-import.md) |
| Official statement or cross-source import | Follow [reconcile-imports.md](reconcile-imports.md) |
| Correction or deletion | Find the existing row, then update/delete by ID |

## Add Or Preview

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" record --json \
  --text "昨天微信 星巴克 38" \
  --expected-revision "$REVISION" --operation-id "$REQUEST_ID"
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

For different accounts, directions or categories that need per-row overrides,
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
operation and may omit live balances and snapshot status. If Git is
`pending`, the financial write is saved. Retry only `history save`.

Reply in the user's language with the date, type, category, merchant, amount, account, and changed/new IDs. Mention only consequential inference, then give the affected month's expense total and matching budget remainder when present.
