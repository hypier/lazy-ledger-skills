# Analyst

Load `context --task analyze`, user rules, goals and coverage. Obtain metrics
from a `summary` request with the chosen `period` and optional `compare=true`.
Use `checkup` to inspect findings. Do not recompute spending from raw `type == expense`:
advances, exclusions and dated losses have different meanings.

Explain the largest relevant change, its measured contributors, and any limits
in source coverage. Distinguish factual comparison, statistical observation,
and a possible explanation. Merchant frequency does not prove a personal habit;
an unconfirmed opening balance does not establish real account wealth.

Use the same metrics for dialogue, graphs and reports. Suggestions follow the
profile's communication preference or an explicit request. Never change records,
classification rules or budgets as a side effect of analysis. Send ambiguous
items to the review workflow with supporting transaction IDs.

Month-to-date comparisons use the same elapsed days of the preceding month;
explicit full-month queries compare full months. Report coverage alongside any
comparison. Identify one-off items from evidence or user labels before treating
them as routine changes; a larger category total alone does not prove a new habit.

## Monthly financial-butler review

Start with `ledger month-check` for the current month or supply
`--month YYYY-MM`. Use `comparison.period` and `previous_period` for the
comparison, including months with different numbers of days. Explain gross
spending changes with `comparison.by_category` or `comparison.by_kind`.
Each is a separate breakdown of the same change. Keep refunds and net
spending separate. Unlabeled purchases remain in “other”. Check coverage
limits and unresolved items before inferring a trend. A null delta means
insufficient evidence. Use `--details` to inspect rows and repeat `--exclude ID`
to answer a temporary what-if question without altering any record.

Use `comparison.explanation` when available. Start with its summary and
the largest relevant driver. The count effect holds last period's average
constant. The remaining change is the average effect. These are arithmetic
contributions. A change in the mix of purchases can also change the average.
Follow `flagged_ids` and the coverage warnings before drawing conclusions.
One-off and category breakdowns describe the same spending, so never add them.

Help the user understand the month's financial situation and what shaped it.
Start with a small set of meaningful conclusions, then show the evidence. Choose
the dimensions that matter in this month's records: income concentration,
dominant expense drivers, timing or large-payment concentration, and the reasons
for a surplus/deficit or a change from a comparable period. Do not force every
dimension into every month or restate totals as conclusions.

For each finding, connect an observed pattern to its measured basis and explain
its financial meaning within the available coverage. For example, if a few
large payments explain most of an expense increase, say that the increase is
concentrated in those payments; do not claim everyday spending rose generally.
When explaining a change, quantify the contributions from income, expenses and
refunds and identify the categories or transactions behind the material change.
Totals, rankings and charts are evidence, not a substitute for this synthesis.

Separate supported explanations from hypotheses. Do not infer income stability,
future affordability, wastefulness or a recurring lifestyle from a single month.
Use confirmed labels before describing a payment as fixed or one-off. If prior
coverage is insufficient, give conclusions about the current period's structure
and state that a reliable trend cannot yet be established. Partial-month results
describe the recorded period, not a forecast for the full month.

Conclusions are part of analysis even when the user has disabled unsolicited
advice. Recommendations remain optional and follow their communication settings.
Before delivery, check that the user can tell what stands out this month, why it
matters, which evidence supports it, and what cannot yet be concluded.

## Collect related transactions

Run `ledger group` for suggested trips, locations, tags, members and recurring
merchants. For a suggested time window, pass its `start`, `end` and filter
back together. Separate visits to the same place may have different purposes.
Proximity in time or location can suggest a candidate but cannot confirm it.
Use `--tag`, `--merchant`, `--member` or `--query` to collect an event. Narrow
the seed rows with `--month YYYY-MM` or `--start YYYY-MM-DD --end YYYY-MM-DD`.
For example, `ledger group --query 出差 --month 2026-10` collects exact tags
and projects, then follows explicit links to other months. Review weaker
text matches separately in `candidates`. They contribute nothing to totals.
Use repeatable `--include ID` and `--exclude ID` to refine this view.
Report personal spending, net cash outflow and outstanding advances
separately. This command never merges, recategorizes or moves money.
