# Local ledger, report output and HTTP API

`ledger open` opens the live local OpenUI ledger at `/app`. The layout is
defined in `frontend/openui/src/workbench.openui` and bundled with the skill.
The five tabs are 总览、流水、月度报表、账户、对账. The monthly report uses a single
selected month and provides daily, transaction type, category, and account
charts. Select a plotted amount to open the corresponding transactions. The page
shows the reported balance and its date alongside the calculated balance.
The 账户 tab also exposes monthly budgets.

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
- `serve`: starts the localhost service. `/app` opens the live OpenUI ledger.
  `/` and `/settings` show a read-only report; `/bill/YYYY-MM` renders a month.
- The existing JSON HTTP transaction/account/budget API remains available to
  trusted local clients and calls the same services as the CLI. The report page
  has no editing controls. `/api/health` checks service health; `/api/ledger`
  reads the current ledger. Health does not prove a browser has refreshed.

Bind to a loopback address. `ledger open` and `serve --open` open the live
ledger and run until stopped. The first JSON line gives the actual URL.
The application queries a paginated projection at `/api/workbench`.
Its same-origin write endpoints use the existing core commands. Creation
requires a revision and operation ID. Transaction edits and budget writes
also check the revision under the ledger lock.

Generate one-off visualizations from the minimal `report data` projection using
the workflow in [generative-ui.md](generative-ui.md). Do not pass full private
report JSON into UI generation.
Keep their data snapshot, period and coverage; do not place a second accounting
engine in the view. Custom executable renderers require host isolation and
verification. A reusable template is optional and should be introduced only
for a demonstrated recurring need. Historical report files remain intact.
