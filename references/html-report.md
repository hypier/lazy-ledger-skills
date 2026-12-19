# Local ledger, report output and HTTP API

`ledger open` opens the live local ledger at `/app`. The fixed React pages
in `frontend/openui/src/workbench.jsx` ship as built assets with the skill.
All five tabs work without AI. 总览 shows recent transactions and outstanding
items. 流水 supports lookup, entry, corrections and confirmed deletion.
账户 shows current book assets, liabilities and monthly budgets. Expand
核对详情 to check observations and dates against calculated balances.
统计 compares comparable periods and charts daily amounts, transaction types,
categories and accounts. Select an amount to open the underlying transactions.
体检 includes evidence, grouping and the reconciliation queue.

Only an explicit click on 在本机解读 requests an already available browser
model. It receives the month, currency and four totals (income, expense, refund
and net). If the check takes longer than three seconds or a model is unavailable,
the page keeps working without a model or download.

Use the fixed entry for everyday lookup and edits. Generate custom OpenUI or
HTML reports for specific questions. Both use the same accounting core.
Use [present.md](present.md) to choose an output that helps the current task.

`report build --start YYYY-MM-DD --end YYYY-MM-DD --format html` renders the
same verified report package as Markdown/JSON. `--archive` saves the artifact,
source snapshot and renderer version. The page is read-only, responsive, fully
escaped and contains no JavaScript or client-side financial calculations.
Account balances are the current snapshot's balances, not period-end balances.

`report compose --openui ...` or `--html-source ...` renders an AI-designed
page from a frozen snapshot. It embeds selected data, renderer and textual fallback
in one HTML file; see [generative-ui.md](generative-ui.md). The compatibility server
continues to serve static reports; OpenUI snapshots need no server or HTTP API.

Compatibility entry points:

- `render --output report.html`: a static report over recorded dates.
- `bill render --month YYYY-MM`: a monthly report beside the ledger, named
  `<stem>-bill-YYYY-MM.html`; saved narrative is labelled for rechecking.
- `serve` starts the localhost service. `/app` opens the live ledger.
  `/` and `/settings` show a read-only report; `/bill/YYYY-MM` renders a month.
- The existing JSON HTTP transaction/account/budget API remains available to
  trusted local clients and calls the same services as the CLI. The report page
  has no editing controls. `/api/health` checks service health; `/api/ledger`
  reads the current ledger. Health does not prove a browser has refreshed.

Bind to a loopback address. `ledger open` and `serve --open` open the live
ledger and run until stopped. The first JSON line gives the actual URL.
The application queries a paginated projection at `/api/workbench`, current
balances at `/api/accounts`, basic checks at `/api/checkup` and period comparisons
at `/api/summary` with `compare=1&yoy=1`. Legacy summary parameters still return
the full analysis.
Its same-origin write endpoints use the existing core commands. Creation
and transaction edits send a revision, context token and operation ID.
Budget writes also check the revision under the ledger lock.
Both transaction DELETE routes require `confirm=true`, an operation ID and
the matching revision and context token. For undo, refresh the guards and use
the original receipt ID as `target_operation_id` with a fresh operation ID.
See [request.md](request.md) for details on confirmation, retries and snapshots.

Generate one-off visualizations from the minimal `report data` projection using
the workflow in [generative-ui.md](generative-ui.md). Do not pass full private
report JSON into UI generation.
Keep their data snapshot, period and coverage; do not place a second accounting
engine in the view. Custom executable renderers require host isolation and
verification. A reusable template is optional and should be introduced only
for a demonstrated recurring need. Historical report files remain intact.
