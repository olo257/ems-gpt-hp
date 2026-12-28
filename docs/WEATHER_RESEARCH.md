# Weather / defrost research prototype (target 0.5.0, NOT a release)

Pinned reference: olo257/ems-gpt-hp main
`6c7bc03fe36aa3acce70b6d9871f68dfa5fc8147` (0.4.12).
All additions are offline. No production schema, scheduler, model selection,
forecast API, existing stored batches, Core, HA options or actuation changes.

## Components and contract

- A: unchanged `hourly.issue` 48h / 15-minute electricity model.
- B: causal weather-vintage ridge, archive receipt <= forecast origin.
- B-matched: same training rows as C, with expected duty feature omitted.
- C: B-matched + estimated defrost duty in 3°C / 10%-RH bins with >=24
  known past quarters. Both fit inclusive CO electrical power, multiply by
  0.25h for energy. No additive defrost charge, no guessed missing zeros.
  Known negative *net* water proxy is not gross defrost/recovery heat.
- D: wrapper for existing accepted `Hybrid`, conditional on independently
  forecast heat and supply; checks availability, validation end and domain.
  Does NOT produce a full 48h CO load forecast. No measured future thermal
  load/supply or frequency in demand forecast. No default extrapolation.

`WeatherArchive` holds append-only snapshots in a separate SQLite research
file. Identity includes provider, model/run id, issue and receipt UTC;
same bytes are idempotent and conflicting same-identity payloads are rejected.
SQLite update/delete/replace triggers protect the API against unintended
mutation, not a privileged database administrator from DDL. Each immutable
snapshot has a SHA-256 digest and ordered UTC 15-minute data grid. Require
48h coverage at issue, reject stale NWP issue (>12h default) and future
receipt. Do not mix providers or runs in one forecast. Temperatures °C,
relative humidity %, irradiance W/m² (not PV power!), wind m/s (convert
HeishaMon/HA km/h if needed); provider integration must explicitly document
interpolation/aggregation and source units. An actual provider adapter has
NOT been implemented; source issue/publication time and receipt must be
captured, not backfilled using observed future weather or fabricated timestamps.

Observation includes availability time (when finalized/actually recovered),
not merely measurement time. Earlier training origins cannot use late-recovered
inputs; labels must be available no later than current origin. A source
adapter must prove original availability or keep dated availability evidence;
old historical records of unknown availability cannot be treated as known
in backtesting real issued production forecasts. Resolve conflicting versions
explicitly without silently overwriting. B requires 14 days of history and
at least 7 archived historic issue dates with matured labels; complete 24h
context. C additionally requires local empirical duty data. Missing forecasts
remain null; no automatic fallback/zero substitution in the prototype.

## Reproduce

From repository root:

```bash
OPENBLAS_NUM_THREADS=1 python -m unittest discover -s tests -p test_weather_research.py -v
OPENBLAS_NUM_THREADS=1 python -m benchmarks.weather_research --output weather_results.json
OPENBLAS_NUM_THREADS=1 python -m benchmarks.weather_economics --output economics_results.json
```

Economic script requires scipy (research-only, not a new HP runtime dependency).
Synthetic weather and stochastic defrost 40d, two weather-error scenarios and
a severe missing-data scenario. Six mutually disjoint 48h evaluation windows
per case, 1,152 target slots before missingness. These are not empirical
provider forecast errors; no inference about actual savings.
A/B and B-matched/C scores use pairwise common targets and coverage, not
missing forecasts interpreted as zero. Latencies are local x86 measurements,
not native ARM64 guarantees. Synthetic cost LP holds external inputs constant,
15 kWh / 5 kW battery, 15% floor, 50% initial/terminal SOC, 95% each-way
efficiency and +0.59 PLN/kWh markup; independent 48h schedules with fixed
battery replay, synthetic PV/RCE/other loads. Neither PPD nor actual Core
optimization nor device controls or continuous SOC across the separate
windows are represented. Oracle only knows future HP as benchmark;
forecasts never receive it.

## Production prerequisites (separate approval)

1. Diagnose current SQL recovery error, restore valid accessible 15-minute
   history and document availability. Determine whether stale room telemetry
   is missing source reports, held HA state or an overly rigid freshness rule;
   never inject invented readings or rewrite published forecast batches.
2. Select a forecast provider with verifiable vintage/receipt semantics;
   archive forecasts starting now, shadow-only. Dedicated schema + grants
   and retention; proposed 90 days minimum, validate DB impact. Add separate
   weather writer with timeouts, retries and idempotence; collector independent.
3. Append forecast variants as separately identified immutable batches;
   compare A/B/C on matched origins, real horizons, cold fronts, humidity,
   defrost and missing data. At least 40 days ideally across changing weather;
   verify 192 slots, UTC/DST, model IDs, data quality and availability.
4. Informational WebUI panel: archive availability/staleness, MAE/WAPE and
   signed bias by horizon, common coverage, defrost known vs unknown, model
   acceptance, issue ID and run latency. No control toggle.
5. Replay observed PV/RCE/HP and non-HP consumption on pinned Core version,
   identical planner options and battery constraints. Quantify cost, minimum
   and final SOC, import during SELL, reliability and runtime/RAM on Pi 5 ARM64.
6. Only after independent holdout and safety review consider choosing B when
   reliable; A only if present and accepted, Core's explicit existing fallback
   if no eligible forecast. Freeze policy and evaluate out of sample before
   any automated change. C is exploratory until incremental benefit proved;
   D requires a separate causal thermal/supply forecast and coverage gate.
