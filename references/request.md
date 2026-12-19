# Local business requests

Use an initialized ledger selected by the caller. Check `scripts/ledger which`
when the instance is unclear. Keep the ledger, profile, statements and tool
results local. The service accepts structured fields and never accepts SQL,
a ledger path in the payload or an import filename.

## One call

Pass the object on stdin to `scripts/ledger request`. Prefer stdin for private
data. `--input` also accepts a JSON string. Generate a distinct operation ID
for each authorized write, including each correction or follow-up. The examples
show alternative requests.

```json
{"action":"record","operation_id":"example-1","original":"昨天微信零钱打车36，今天现金午饭28","items":[{"date":"昨天","note":"打车","amount":36,"category":"交通","method":"wechat","account":"acc_wechat","type":"expense"},{"date":"今天","note":"午饭","amount":28,"category":"餐饮","method":"cash","type":"expense"}]}
```

```json
{"action":"transactions","period":"last_month","category":"交通","keyword":"打车","page":1,"page_size":25}
```

```json
{"action":"checkup","month":"2025-11"}
```

For a host with `scripts` on its Python import path, use the same boundary.

```python
from ledger_core.services.business import execute, RequestError

def run(selected_book, request):
    params = dict(request)
    try:
        return execute(selected_book, params.pop("action", None), params)
    except RequestError as error:
        return error.payload
```

The service acquires the lock for writes, checks the selected ledger identity,
schema, profile and runtime, applies confirmed rules, validates the entire
change and saves once. A fresh local record can bind its context inside that
lock. If the request depends on a previous view, send its guards. A direct
caller implementing an interactive client should use `require_context=True`.

## Versioned requests

All HTTP mutations and every non-record write need the following fields.
The working UI can reuse `GET /api/view`. New reads also return a
`revision` and `write_token`. For CLI review use `context --task record` for
the guard pair and inspect the appropriate specialist context and profile.

| Request field | Source |
|---|---|
| `operation_id` | A fresh nonblank string of at most 100 characters |
| `expected_revision` | Integer `revision` from that view |
| `context_token` | `write_token` from the same view, bound to path, content, profile and runtime |

Retry the **identical** request, including the original guards, after uncertain
delivery. A replay returns the original operation ID and revision. It may omit
balances or snapshot status. A new operation using an obsolete view fails.
Refresh and review the facts before resubmission. Never switch books to retry.
HTTP also accepts `request_id` or `write_token` as aliases for the corresponding
request fields. Supply only one spelling per field.

## Actions and HTTP

The existing loopback server uses JSON objects and the workbench Host, Origin
and fetch-site checks. HTTP selects the action by route. Omit `action` in the
body and pass a path ID only in the URL. Results and errors are top-level objects.

| Action | HTTP | Fields and result |
|---|---|---|
| `workbench` | GET /api/view | Paginated page data, pending entries and the guards. Reuse rows only with matching `X-Ledger-Version` and `rows_month`. |
| `preview` | POST /api/record/preview | Use `text` for a draft. For a [structured preview](record.md#work-transfers) send `target` (`record`, `update` or `update_account` for role), version guards and proposed fields including any target ID. Omit `operation_id`. Check `saved=false`, version and returned `rows` or `account`. |
| `record` | POST /api/record | `items` and optional `original`, or `text`. Returns `added`, `count`, `batch_totals` and affected `balances`. |
| `resume` | POST /api/record/resume | `resume_operation` is the prior receipt ID. Use one-based `answers` and/or `corrections`. Check `pending`, `corrected`, `skipped_lines` and `saved_lines`. |
| `update` | PATCH /api/transactions/{id} | Supply the guards and just the changed fields. Send `id` locally. The protected response has `updated` and `balances`. |
| `delete` | DELETE /api/transactions/{id} | Send `id` locally and `confirm=true`. An empty body is rejected. Returns `deleted` and affected `balances`. |
| `undo` | POST /api/undo | `target_operation_id` identifies the successful receipt. Use a new operation ID. Preview first when needed. Only `apply=true` saves the reversal. Changed targets are blocked. |
| `import` | POST /api/import | Preview UTF-8 CSV or TSV in `content`. Check `errors`, `mismatches`, `review`, `dispositions`, `source_total` and `ready`. Apply only a reviewed, ready plan with the same inputs plus `preview_token` and `apply=true`. |
| `rules`, `set_rule` | GET or POST /api/rules | POST requires `confirm=true`, `phrase` and the explicitly authorized fields among `category`, `amount`, `merchant`, `account`, `type`, `method`. For an existing rule use PATCH /api/rules/{id} with confirmation. |
| `set_budget` | POST /api/budgets | `amount` and optional `month`, `category`. |
| `delete_budget`, `delete_rule` | DELETE /api/budgets/{id} or /api/rules/{id} | Requires `confirm=true` and the current guards. |
| `set_category` | POST /api/categories or PATCH /api/categories/{old_name} | Use `name`, optional `parent` and `icon`. Supply the old name as `id` in a local rename. |
| `bill`, `save_bill` | GET /api/bill or POST /api/bills | `month` selects a report. Send `body` and optional `title` to save an authorized letter. |
| `add_account`, `update_account` | POST /api/accounts or PATCH /api/accounts/{id} | Use existing account fields and optional explicit `role` (`work` or `household`). Only set `default` on explicit instruction. |
| `transactions` | GET /api/transactions | Filter by `period`, `category`, `keyword` or `id`. The result includes `rows`, `total`, `page`, `pages` and `page_size`. |
| `accounts` | GET /api/accounts | `accounts`, positive liabilities and assets in `totals`, `totals.net_assets` and `unknown_openings`. |
| `work_funds` | GET /api/work-funds | Optional `month` and inclusive `as_of` select income and closing balances. Read `work_accounts`, `by_income_member`, `custody`, `pending`, `household_balance` and `available`. |
| `summary` | GET /api/summary | `month=YYYY-MM&compare=1&yoy=1` returns `totals`, `comparison` and `yoy`. Percent changes use 10 for 10%. Null means no valid comparison. Use the returned period boundaries. Legacy-only HTTP parameters keep the original response with insights. |
| `group` | POST /api/group | Read-only grouping with `query`, `include`, `exclude` and period filters. |
| `checkup`, `month_check` | GET /api/checkup or /api/month-check | Basic check by default. Use `deep=1` for deeper checks or `details=1` for expanded evidence. |
| `overview`, `todos` | GET /api/overview or /api/todos | Current overview or outstanding items. |

For a recording, supply an explicit direction when needed. Use exact account
IDs for transfers and repayments. A payment channel alone may leave the funding
account uncertain. Resolve ambiguous matches before retrying. Keep an unknown
account unassigned when appropriate. A confirmed fixed-price rule may fill
an omitted amount. An explicit null is for an unresolved line.

For independent purchases or ordinary income lacking only amounts, retain all
positions and the complete `original` text, use `amount=null` on missing lines
and set `save_clear=true`. An answer can be `{"line":2,"amount":18}` or an
explicit `{"line":2,"skip":true}`. Corrections may change amount or category
on unchanged ordinary receipt rows. Use a [coordinated proposal](runtime.md)
for linked corrections. Account and rule changes need explicit corrections.
See [record.md](record.md) for detailed safeguards.

For imports, provide `expected_count` and `expected_total` when supported by
the statement. Optional `provider`, `account`, `links` mapping source line to
transaction ID, `distinct` line numbers and `confirmed_image` follow the
[reconciliation workflow](reconcile-imports.md). Review every source. Use
the existing file-based importer for original non-UTF-8 statement bytes or
files exceeding the HTTP body limit.

## Receipts and recovery

A successful write includes `operation_id`, `revision` and `history`.
Local Git defaults to a durable queue. `queued` means the business write is
saved and the Git snapshot may still be running. `background_history=false`
waits for the local snapshot attempt. `recorded` confirms local Git completion.
`disabled` means no Git snapshot. Read `snapshot_pending` or
`context.git.snapshot_pending` after interruption. On `pending`, retry only
`history save`. Recovery drains revisions in order. These results never imply
a remote upload. Existing explicit synchronization preferences still apply.

A failed CLI request writes JSON on stderr and exits 2. HTTP returns 400 for
invalid fields or missing confirmation, 403 for an invalid origin, and 409 for
`stale_revision`, `operation_id_conflict`, `stale_import_preview` or
`likely_duplicate`. Confirm a genuine duplicate separately with fresh guards
and `allow_duplicate=true` for that single item. An import or undo preview has
`saved=false`. Do not report it as a completed change.

## Compatibility

Use the routes above for new clients. Earlier versions of the local page may
still be open. The old workbench paths and flat transaction forms forward to
the same actions. They cannot omit guards. Refresh an old page before writing,
especially a budget. A conflicting operation ID requires inspection of the
original receipt before any retry. Use one text input or explicit items.
The original summary query shape still serves clients that consume full
insights. Use `period` or `yoy` for the compact projection.

The public `checkup`, `group` and `month-check` commands forward to the service.
The old `doctor` spelling only projects the integrity section of a deep check
for scripts that consume flat issue codes. Legacy flag commands retain their
receipt fields, parser options, local flag fingerprints and output formatting.
New clients should send `request` and preserve the original guards on retry.
