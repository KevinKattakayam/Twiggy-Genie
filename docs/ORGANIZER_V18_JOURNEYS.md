# Organizer journey runner — provisional

`python -m evals.organizer_journeys ARCHIVE --output PRIVATE_PARENT/new-run
--provider demo --expected-manifest-sha256 DIGEST --limit 1 --pace 0` imports
the authorized archive into a newly created private SQLite database, starts a
loopback application and runs fresh customer and observer sessions. Genie uses
its official MCP client. This demo mode is deterministic and is not live-model
evidence. Use the actual archive path and the current source manifest digest;
the parent directory must be owner-only and outside the source checkout. Keep
all output, including the import and scenario plans, private.

For provider execution select `--provider groq`, set the verified model and
credential in the operator's environment, set the no-paid-billing confirmation
only after checking the account and its terms, use `--confirm-free-tier`, and
respect account-specific pacing. No fallback provider is enabled. The existing
first-turn runner remains separate. Runtime and dependency verification should
precede any provider run; the source and archive are checked before and after.

A private `--plan` JSON object may map organizer intent IDs to scenario steps.
An absent plan sends only the original request. Follow-up messages and their
evidence must be literal substrings of the supplied request or profile. A
`followup` is sent only after a question; an explicit `refine` can express a
later customer refinement. A `cart_edit` must name a source dish found literally
in the supplied scenario and specify exact before/after quantities and source
subtotal. It uses the observed cart revision, checks that other cart constraints
are unchanged, and never retries an uncertain edit. Reviews require an explicitly selected event and a SHA-256
of its canonical JSON `review`; this prevents automatically approving an
unreviewed proposal. Preview, approval, high-value approval, tracking and
cancellation are explicit actions. Before checkout, expected item quantities
and subtotal must match the authoritative cart, and original expected
predicates must be verified. Consequential requests are never retried after an
uncertain transport result.

Optional independently authored completion expectations cover a discovered
candidate, a supported structured no-match, a supported clarification, an exact
cart or an exact order snapshot. No-match requires an observed successful search,
an empty structured result and an applicable original refusal expectation;
an empty screen or assistant prose alone is not sufficient.
The original expectation predicates are preserved and applied as well. Missing
expectations, unclear questions, unknown facts and unsupported outcomes remain
indeterminate. Case dispatch is journaled before execution; an in-progress
record must be reconciled rather than retried blindly. The reported call counts
cover the application's reported MCP calls during chat, not every application
or observer read. Token counts and cost remain unknown when not reported. This
is provisional tooling, not an organizer-approved scoring contract, and it does
not yet cover every intent, clarification or review workflow. It must not be
represented as complete end-to-end organizer acceptance.
