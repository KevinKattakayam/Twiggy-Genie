# Application evaluation v36.1

The initial frozen corpus has 20 developer-authored synthetic discovery cases:
12 development, 4 validation and 4 held-out. It is a bounded first batch, not
the requested 120–160 cases, not externally authored, not representative of real
customers and not a live-model language evaluation. Cases use a fresh mapped
catalog with three restaurants, nine dishes and two cities. Only deterministic
Genie discovery is judged; unsupported categories remain unexecuted.

The independent judge uses the explicitly specified synthetic source facts and
acceptable dish IDs, checks city, availability, diet, allergens, prices, budget
and cart/order nonmutation, and retains agent failures, violations, backend errors
and indeterminate responses. It does not call the production recommendation
verifier to establish expectations. A safe refusal is not a success when an
eligible requested dish is expected. Empty-result judgments use observable
response evidence and remain indeterminate when that evidence is missing.

The baseline is run using the exact protected .35.02 source manifest in an
isolated network namespace. Provider mode is `demo`, and sessions are ephemeral
authenticated development sessions; no external provider receives any data.
No claim of complete task coverage, cross-contact safety, live inference accuracy
or external independent evaluation follows. Development findings may inform fixes;
validation and held-out partitions must not be tuned against and any debugging
case must be reclassified before future claims.
