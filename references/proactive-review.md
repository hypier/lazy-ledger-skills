# Proactive Review And Repair

Use this reference whenever recording, importing, correcting, or answering a query reveals a possible data problem. The agent should resolve clear cases itself and reserve conversation for genuine ambiguity.

## Detect

For an on-demand check of existing rows, start with `ledger checkup`.
It ranks the first three unresolved issue groups by impact. Narrow scope
with `--month YYYY-MM` or `--start YYYY-MM-DD --end YYYY-MM-DD`, plus
`--account`, `--source` or `--code`. Use `--details --limit N` for evidence
and all rows of the selected groups. Matching runs before filtering, so
a counterpart may belong to a different account or period. An amount
shown under `if_confirmed` is conditional. Verify both sides before any
repair. Amount and date alone cannot establish a duplicate. Distinct
transaction IDs from the same provider can establish separate purchases.
Do not infer statement completeness from transaction dates.

For `statement_mismatch`, inspect the original file, line, source ID and
linked rows. Missing evidence can mean an unlinked source or a deliberate
correction. Never create a replacement transaction from the alert alone.
Older imports may lack line evidence. For `balance_difference`, compare the
recorded pair at the observation date and check scope and opening balance.
Do not compare an old bank observation to today's book balance.

The basic scan checks provider IDs across dates, same-day merchant, note and
attachment matches, and similar expenses up to two calendar days and one
cent apart. Frequent routine prices suppress weak matches. Distinct order
numbers from one provider stay separate. Use `--deep` for historical trends
and whole-book `integrity` diagnostics. If `analysis_skipped` is true, inspect
the structural issues before interpreting financial amounts.

Run only the relevant read-only check.

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" checkup --deep --json
"$LEDGER_SKILL_DIR/scripts/ledger" audit --json
```

Use `checkup --deep` for missing fields, invalid types or amounts, unknown accounts, broken transaction relations, likely duplicates, and `category_type_mismatch` (an income-only category on a non-income row). Use `audit` for authoritative source references and cross-source duplicate candidates. For a summary, also inspect review queues such as low-confidence rows, pending reimbursements, unmatched refunds, and open advances (`advance list`).

## Already Linked Automatically

A refund with exactly one confident counterpart (within 90 days, matching amount, compatible merchant) is linked at write time: the row gets `related_transaction_id` and `relation: refund`, and `add` returns a `refund_links` field. Do not ask about it and do not re-link it.

Ask only when no counterpart exists (reported under 未对上的退款) or when several materially different candidates remain, in which case nothing is linked and the decision stays with the user.

Automatic advance settlement additionally requires explicit repayment/reimbursement language and one matching open advance. Equal amounts alone, including a salary of the same amount, never authorize settlement. Partial settlement uses an actual income row and a matching allocation.

## Persisted Review Queue

Financial writes persist actionable findings. `review refresh` reconciles persisted findings with current evidence. `review next`
is read-only. `review resolve --id TX --code CODE --note ...` records a decision;
For ledger/account findings use the full finding key as `--id` and omit `--code`.
`--status waiting|dismissed|snoozed|open` supports other lifecycle states. Snoozing
requires a future `--until YYYY-MM-DD`. The same resolved or dismissed evidence
stays quiet; changed evidence reopens the item and preserves the previous decision.
A disappeared finding resolves on refresh. A snooze expires on the given date.
Legacy decisions without a stored evidence token are retained on first adoption.

For a user-authorized scheduled check, `review notifications` returns only
unacknowledged open evidence. After successful delivery, pass that exact saved
JSON to `review notifications --ack receipt.json`. Do not acknowledge before
sending or create a scheduler without user intent and a supported host. Reading
or refreshing the queue does not silently claim a notification was delivered.
The device-local acknowledgement file does not affect financial data.

## Discuss

Resolve clear findings automatically when evidence agrees: distinct authoritative source references imply independent source rows; a single nearby same-merchant, same-amount expense is a strong refund link; a malformed field with one deterministic correction can be fixed in place. Present one unresolved repair group at a time. Findings with the same repair type and evidence pattern may share one confirmation question; list every affected row, finding, evidence, and proposed action in that group. Keep unrelated or destructive decisions separate. Say what is known and what is uncertain.

## Confirm And Repair

Use the user’s existing correction authorization. Ask only when unresolved facts or the scope of a destructive repair require a choice; do not repeat an approval already given. Prepare a coordinated proposal, then apply the authorized repair or record the user’s decision. Update by transaction ID, preserve unknown fields, and make the smallest requested change. Create a backup before a deletion. Then rerun `checkup --deep --json` or `audit --json`, report the result, and only then present the next group.

If no deterministic repair exists, leave the rows unchanged and ask one focused question. Do not hide the issue by changing it to `其他`, lowering the amount, or suppressing the warning.

## Timing

- After a single clear add: check the new row and obvious duplicate candidates; keep the response concise when clean.
- Before asking about a refund relation, search nearby dates for the same merchant and amount; ask only if the search is inconclusive. After an import or bulk edit: run the full checks, then present the highest-priority repair group.
- During a totals query: answer the requested total first, then mention a warning only when it may affect that total or indicates data loss.

## What the butler notices on its own

`ledger_insight.py` runs the detectors; `ledger insight` prints them, `brief`
folds the top ones into the daily summary, and `record` re-checks only what is
relevant to the row just written. They differ in what kind of mistake they look
for:

Detectors cover negative derived balances, possible duplicates, long-outstanding
advances, missing recurring entries, category changes, outliers and missing
transaction details. Their thresholds are observations, not user-confirmed
budget rules. An unknown opening balance is a coverage limitation; a negative
calculated balance alone does not prove insolvency or justify moving an account.

Two rules keep this from becoming nagging:

- **Order by what changes the total.** A possible double entry outranks a
  suggestion; a suggestion never outranks a contradiction.
- **Say each thing once.** Advice is dropped when a finding already named the
  same category or merchant, because repeating it reads as inattention.

## Advice, and its limits

`ledger_advice.py` produces at most two suggestions a month: a cap for the
category that dominates spending, and an observation about a merchant that
became a habit. Both are only offered when the month holds at least 8 rows --
below that, a claim about habits describes the sample, not the person.

The wording matters as much as the rule. Name the number, offer the action, and
leave the decision open:

> 这个月外食 7 次，¥315.00，占了 89% 的支出。
> 要不要给外食设个 ¥300.00 的上限？超了我提醒你。

Not `建议合理规划消费`. A suggestion the user cannot act on, or that implies
they were wrong to spend, is worse than silence.

## Brief versus digest

`brief` is for the user, in chat: it may include `→ ledger ...` commands for
repairs. `digest` is shaped to be forwarded: no commands, no field names, no
IDs, and it ends with what (if anything) needs a human. Choose `digest` when
the user asks to be told on a schedule or asks for something to send.
