# Selective recomputation: bounded read-only feasibility slice

> Historical revision .38 snapshot: later bounded multi-candidate and city recommendation work is documented in FEATURE_PRESERVATION_27.md. Current authorization still requires independent revalidation.

The meal Intent Assurance Graph remains an evidence-only reconstruction; its
transitive traversal does not itself authorize reuse. Existing proposal and
checkout invalidation remains conservative. The recommendation recomputation
endpoint reloads owner, policy, cart and catalog from SQLite in a read
transaction. The prior recommendation context and cache are session-local and
are lost on restart.

The supported optimization covers exactly one previously verified candidate,
with an empty cart and no request draft. A full recomputation must already have
run in the same session. Its feasibility result may be reused only after an
unrelated catalog fact change if an exact projection is unchanged. The
projection retains the complete user and order policy, intent revision, all
restaurant fields and order, all dish identities and order, the complete selected
dish, candidate and graph identity, and quantity and kind. Catalog identities
must be unique and the evidence graph must validate. Any missing or changed
projected dependency, changed request, expired context, changed candidate,
nonempty cart, ambiguous identity, or unavailable cache triggers a full
recomputation. Reused results remain stale, nonselectable and confer no
permission. They are not a current search, a ranking, a basket, or an approval.
A catalog change followed by reversal may restore the same fingerprint; this
slice does not establish revision history and must not be used to preserve or
restore a proposal, checkout or other authorization.

The comparison option `force_full=True` bypasses this cache and runs the prior
full candidate logic against the current transaction. This is independent of
the cache selection but shares the application allocation verifier and
commerce policy; it is not an independent domain oracle. There is no claim of
full dependency completeness outside the stated slice, or of improved latency.
Session-local evidence cannot be reconstructed after restart; obtain a fresh
search. A future slice must establish explicit dependencies for multiple
candidates and ranking, actual revision histories and concurrent catalog
updates, and retain conservative action revalidation.
