# Reconcile Multi-Source Imports

Use this workflow for official WeChat/Alipay exports, bank statements, credit-card statements, or any request to check duplicates across sources. For long screenshots, use [image-batch-import.md](image-batch-import.md) to produce the reviewed rows, then apply the matching model below.

For an imported work transfer retain one source transaction ID and one
cash row with its original accounts and timestamp. After reconciling, use
the [work transfer update](record.md#work-transfers) on that ID. Preserve
the same source reference on reimport and verify the disposition is
`existing`. Never expand the statement into separate income or custody
rows, infer historical shares, or re-record existing outgoing payments.

## Built-in plan and commit

Start with `context --task import`. For supported WeChat/Alipay CSV exports or
normalized CSV/TSV, run `import prepare --input statement.csv`. Use `--provider
bank` for normalized bank data, `--account ACCOUNT` only when known, and
`--expected-count` / `--expected-total` for explicit source control totals.
The latter is the sum of parsed positive row amounts, not net spending.

Built-in bank CSV uses `交易日期,摘要,支出金额,收入金额,余额,流水号` with
exactly one positive debit/credit per row. Credit CSV uses
`消费日期,交易说明,入账金额,交易性质,交易号`; supported event labels are
消费/退款/还款, with repayment requiring two confirmed accounts. These are
explicit supported layouts, not a claim to parse every bank export. XLSX/PDF
and other layouts use a verified host parser or registered converter to produce
normalized candidates; reject unknown headers rather than guess.

The plan lists new/existing/linked/excluded rows, ambiguities, parse failures and
control-total mismatches. It preserves file hash, original cells, source line,
transaction ID and field evidence. `ready: false` cannot commit. Unknown statuses
and expense rows marked refunded need review; they are not silently converted
into refund income. Unsupported XLSX/PDF layouts require an appropriate parser
or a validated converter; this is not a universal bank-format parser.

Same-source transaction IDs prevent repeated imports; distinct authoritative
IDs preserve real repeat purchases. A cross-source candidate needs explicit
linkage: `--links links.json` maps source line strings to existing transaction
IDs. Or use `--distinct LINE` for a confirmed separate purchase. Neither choice
is inferred from equal amounts alone. Source discrepancies must be resolved or
an explicitly scoped new source prepared before proceeding.

Save the returned JSON plan and run `import commit --input plan.json`. It binds
the ledger/profile/runtime context and performs one validated core commit.
Repeating the same ready proposal is idempotent; preparing the same imported
file creates no new transactions. The plan is also saved under
`work/imports/<file_hash>.json`. Coverage states whether totals were checked;
even reconciled file totals do not prove the whole ledger is complete.

Images still use the macOS OCR workflow and visible row confirmation, followed
by normalized candidate input. Never claim OCR works on unsupported platforms.

## Authority Model

Match evidence in this order:

1. Exact authoritative reference: transaction ID, merchant order ID, bank statement reference, or credit statement reference.
2. Exact timestamp, amount, type, and merchant.
3. Same or adjacent posting day, amount, type, and normalized merchant, with manual review.

Date and amount alone are never enough to delete a row. Distinct authoritative references can represent real repeated purchases, even when date, amount, and merchant are identical.

Common evidence fields:

- WeChat: `wechat_transaction_id`, `wechat_merchant_order_id`, `wechat_payment_method`.
- Bank: `bank_statement_ref`, `bank_statement_summary`, `bank_counterparty`, `bank_balance`.
- Credit card: `credit_statement_ref`, `credit_statement_month`, `credit_statement_post_date`, `credit_statement_description`.
- Derived rows: `derived_ref` plus a note explaining the derivation.

Preserve source text and attachment paths. Keep transaction time in `occurred_at`; keep posting date in source cells or a registered optional field.

## Account And Channel Reconciliation

- `account` is the actual balance-bearing account. Prefer a specifically named bank/card account from the source.
- `payment_channel` describes the route (`wechat`, `alipay`, `paypal`, and so on) and does not replace `account`.
- If an official payment export names a bank card, update the existing payment row to that account instead of adding a second bank expense.
- Credit-card consumption reduces the credit account. Repayment is a `transfer` into that credit account, not income or expense.
- Credit-card opening balance must be derived from the earliest validated statement and checked against every closing balance.

## Workflow

1. Inspect the source with a structured parser appropriate to the file type. Never parse XLSX or PDF with ad hoc line splitting when a real parser is available.
2. Validate statement row counts, charges, refunds, repayments, and opening/closing balances before touching the ledger.
3. Run the read-only audit:

```bash
"$LEDGER_SKILL_DIR/scripts/ledger" audit \
  --json
```

4. Build deterministic source references. Match each source row to at most one ledger row and each ledger row to at most one source row.
5. Run a semantic classification pass before import: consult the habit portrait and merchant preferences, normalize merchant/description text, and assign the most specific configured category. `其他` is allowed only when evidence is insufficient. Group only materially ambiguous type/account/category decisions for user confirmation. A screenshot still requires explicit table confirmation; an official statement import may proceed when the user's request already authorizes it and source validation is complete.
6. Inspect the `import prepare` plan, including original evidence and exclusions. Its proposal is validated on a copy and bound to the ledger/profile/runtime version.
7. Save the exact ready plan and use `import commit --input plan.json`. Changed context invalidates it; repeated submission returns the receipt.
8. Run `audit --json`, `checkup --deep --json` and the relevant period summary after a large import. Review findings are persisted automatically. Refresh observations explicitly if needed.

## Duplicate Decisions

- Same authoritative reference on two rows: confirmed duplicate evidence; merge source metadata into the retained row before removing anything.
- Matching rows from disjoint sources: candidate for the same purchase. Merge only when exact time, account, merchant, or other source context corroborates it; then attach both sources to the retained row.
- Distinct references from the same source: source-confirmed distinct unless other evidence proves duplication.
- Same merchant/amount but different exact times: usually distinct.
- `expense` plus `refund`: preserve both; they are not duplicates.
- Repeated statement lines with no time: preserve when the statement contains separate rows and its totals reconcile.

Use `--allow-duplicate` only on a reviewed import that intentionally contains a valid repeated purchase or expense/refund pair. Never use it to bypass an unreviewed whole-file collision.

## Stop Conditions

Do not write when statement totals fail, partial source linkage cannot be resolved deterministically, an account choice changes financial meaning, or a duplicate collision cannot be resolved from available evidence. Report the exact unresolved rows and ask for direction.
