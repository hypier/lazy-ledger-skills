# Optional local bookkeeping application

Use this workflow when the user chooses a full website for recording or browsing
their ledger. Text-only environments continue using Markdown and the core CLI.
The application ships with the skill and needs Python 3.9+ and a browser with
JavaScript; it requires no npm install, model API, cloud deployment or separate
database. It reads and writes the same selected ledger as chat.

## Choose the surface

Explicit user choice takes priority. Otherwise inspect the host's actual tools:

| Host capability | Recording | Query output |
| --- | --- | --- |
| Text only | Chat → core → Markdown receipt | Markdown |
| HTML/OpenUI display | Chat → core → small read-only web receipt | Read-only webpage with Markdown fallback |
| User chooses full application and local serving is supported | Bundled form → authenticated local API → core | Live application |

`context.capabilities.presentation.web_app.available` describes installed assets,
not host permissions or browser connectivity. Do not infer a write bridge from
HTML support. This release does not enable embedded write actions or relax the
generated-report sandbox. A host browser panel may open the full application URL;
it is not an iframe embedded in generated HTML.

## Open, reuse and close

Resolve the ledger as usual and load current context/profile. Initialize a new
ledger through the existing setup workflow first; starting the website never
creates or migrates one. Use the installed `scripts/ledger` entry point:

If the host defaults to an older Python, select an already available Python 3.9+
with `LAZY_PYTHON` for these commands; do not change the user's system interpreter.

```sh
ledger app status
ledger app
# For a normal system browser:
ledger app --open
ledger app stop
```

`app`/`app start` runs in the foreground and prints one JSON result with `url`,
`ledger` and `reused`. Retain the host's process/session handle. Port 0 (default)
selects a free loopback port. Open the exact returned URL with the host's browser
tool or `--open`. The URL fragment carries a private session token; do not publish
it or paste it into reports. A second start reuses the service for that ledger.
`app status` reports running/stopped; `app stop`, the page's close-service button,
or Ctrl+C stops it. Closing the tab alone does not stop the service. Stop owned
preview/test processes when finished; keep an explicitly requested working app
running while the user needs it.

If the host cannot keep a local process alive or reach its loopback URL, explain
briefly and use the Markdown flow. Never expose the service on a public or LAN
address to work around that limitation. A responsive layout does not provide
cross-device phone access. The old `serve` and `open` alias remain compatibility
report/API entries; use `app` for the maintained website.

## Behavior and boundaries

- Quick entry supports expense, income and transfers. Accounts may be unassigned
  for ordinary income/spending; transfers require two distinct existing accounts.
  Manage accounts/categories and complex refunds or advances through chat.
- Query by date, type, category, account and text; inspect row details and pages.
  Overview totals/categories refer to the date range, independently of row filters.
  Account balances cover all current ledger entries and show opening-balance gaps.
- Ordinary records can be edited or deleted; linked refunds/advances require the
  established coordinated correction workflow in chat. The latest website action
  can be undone when no subsequent change to its affected rows prevents it.
- Each mutation carries the page's complete ledger/profile/runtime context and a
  stable operation ID. Conflicts retain input. A network interruption offers an
  exact retry; never recreate the same action with a new ID to resolve uncertainty.
- The page polls for external changes. It refreshes when idle and preserves active
  input when dirty. An outdated edit must be reopened and checked against the
  latest record; refreshing the overview does not silently rebase that edit.
- This page shows current data at its displayed update time. Archived reports stay
  frozen. New website writes become visible to chat on its next context load.
- AI interpretation/analysis remains in the host chat. Do not claim that the site
  invokes the host model or that its forms require an AI subscription.

Application files live in `assets/app/`; `ledger_app.py` serves only allowlisted
assets and authenticated, same-origin APIs. Runtime session tokens and prepared
request files stay under the ledger runtime `work/`, outside portable Git snapshots
and the skill distribution. All business writes reuse the shared core.
