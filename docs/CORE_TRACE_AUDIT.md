# 0.5.5 — read-only physical/accounting audit of Core trace schema v1

The existing optional shadow setting `core_replay_enabled` also enables the audit.
No schema version change, extra grants, Core changes, SQL writes from the audit,
or reconfiguration of the heat pump. Existing archive collector continues unchanged.
The archive DDL now explicitly declares the same collation as Core's production
source (`utf8mb4_unicode_ci`). Existing corrected archive tables need no DDL.

## What is actually checked

Independent arithmetic against each successful optimizer call's own bound
inputs and flows, not a call to Core's optimizer. Compare UTC grid, corrected
HP/native load, PV and prices; load/PV balances, charge/discharge efficiency,
SOC continuity/conservation, power and import limits, required SOC, buy/sale
windows and positive export prices; compute the recorded objective independently
from energy purchases, sales, degradation and sale margin. A 15-minute interval
is required. Zero readings and negative prices are valid input where appropriate.
Individual checks use 1e-5 tolerance, horizon total accumulates per-slot allowance.
Below-reserve initial SOC is not artificially raised. Unrecognized or missing
contracts are explicitly incomplete, not coerced into zeros. An integrity or
SQL error never yields a pass.

Based on Core source cd36ee6a3e78599d42c1128ff9b351d2063b9f11
(planner_dispatch_service.py, planner_policy_service.py,
planner_diagnostics_service.py). Older evidence does not establish exact build
identity; results apply only to this arithmetic/schema contract.

The source can record multiple successful optimizer calls, including unselected
alternatives. A successful call is not proof of final selection. The audit
deliberately does not label the cheapest or last attempt as the published plan.
`CHECKS_PASSED` means these particular checks passed for all recorded successful
calls with sufficient evidence; not full validation, optimality, realized savings,
PPD execution or counterfactual simulation. Does not verify every policy constraint
(e.g. volume contracts, discretionary grid-feed/sale valuation eligibility).
Core's objective includes modeled degradation and margin; it is not the meter bill.

All counts are read-only status aggregates. No payload, IDs, prices, forecasts,
or per-slot household values are exposed by the new API status or logged.
A bounded keyset scan uses two archive entries per minute (five-second
cooperative batch budget, one entry may overrun; normal database timeout applies).
The start boundary excludes most later arrivals; count mismatch triggers another
cycle. Late insertions within the boundary may require the next cycle. An empty
archive retries every minute; completed cycles repeat after 24 hours.
Results are held only in RAM, not written to the immutable archive. Restart
starts a fresh cycle. The first 244-entry cycle normally takes about 122 minutes
plus SQL retries; no readiness or savings claim before the audit completes.

## Next stages

1. Explicit Core build/options identity and reference to selected final optimizer
   result, including finalized PPD flows. Requires a separate Core change.
2. Immutable closed-slot actuals / forecast identity with UTC alignment and
   explicit missing-data quality (separate SQL approval if new tables/grants).
3. Re-run matched baseline and challenger on identical as-issued inputs and
   actuals; compare bill cost, SOC, comfort, and infeasible cases. Remain shadow.
