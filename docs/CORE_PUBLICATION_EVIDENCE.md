# Published optimizer evidence — EMS-GPT HP 0.5.6 (shadow)

Optional additive Core 0.41.7 trace schema-v1 fields. Compatible with the
existing archive and older Core versions: no new table, grants, SQL migration,
source-column changes, or HP actuation.

After independent audit of successful solver calls, verify Core's publication
link: matching run ID, published result row count, expected horizon, accepted
VALIDATE stage, a unique sequence of an OK call, matching stage and SHA-256 over
canonical JSON of the sequence, stage, optimizer_inputs and optimizer_result.
An invalid link is neither a guessed result nor a physical pass. The selected
call has its own outcome even when a different alternative failed arithmetic
checks. A valid hash is not itself a physical/cost pass.

Legacy traces without the marker are LEGACY_UNBOUND. Do not reconstruct
selection from cost, row similarity or latest call. This is expected for old
archives, not evidence of corruption. Missing numeric/flow evidence remains
incomplete and corruption remains an integrity error.

Core's reported source/solver SHA-256 (including V2's separately loaded native kernel) and version fields are checked for shape
and backend consistency; DECLARED_FINGERPRINT does not independently prove
binary provenance, image/dependency identity, or authenticity. No raw evidence
is displayed in WebUI. Cycle schedules and RAM-only counters are unchanged;
new arrivals outside the scan boundary are audited in a future cycle. Install
Core first and allow naturally published new traces before HP's initial scan.

Full economic replay remains NOT_VALIDATED: the marker binds to the solver used
for publication, not every rounded field copied to the database, separate PPD
execution, immutable closed actuals, bill cost or counterfactual model outputs.
