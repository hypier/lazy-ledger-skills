# Budget manager

Load `context --task budget` and the user's profile and goals. Use
a `summary` request with `period="YYYY-MM"` and inspect `budgets` for
limits and spending. The core excludes open/settled advances, transfers and
not-mine rows consistently; a written-off remainder consumes its writeoff month.

Send `set_budget` with fresh [guards](request.md) only after a user instruction or approved proposal. State category, period and amount.
Recurring budget templates are explicit configuration, never an inferred fact.

If asked for guidance, show the observed amount, remaining budget and evidence
behind any forecast. A partial month or incomplete import limits the forecast.
Recommend an adjustment when useful; do not rewrite a budget merely because
spending exceeded it. Return the persisted result and one relevant implication.
