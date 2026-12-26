# Synthetic multilingual fixture validation

This independently authored fixture set contains 16 paired semantic scenarios: 24 English or Hinglish development conversations and eight separately stored held-out conversations. Each conversation has two turns. The held-out file was written in the same development session by the same author; its file separation does not make it an independently collected external benchmark. The scenarios include English, romanized Hindi, code-switching and one Devanagari case, with dietary and allergen restrictions, budgets, quantities, qualitative and numeric spice, corrections, ambiguous references, group-related requests and refusal or attempted authorization of an order.

`multilingual_fixture_validation_v7` runs 64 **manually supplied provider-proposal fixtures** through the existing canonical review adapter. It checks expected fields and clarification codes, English/Hinglish canonical equivalence for each pair, non-authorizing review, and preservation of fixed account diet and allergen restrictions. Replacement and removal proposals remain review-required. Two additional regression checks reject invented source evidence and an unexpected checkout-authorization field.

This is a deterministic adapter and policy-composition regression. It does **not** execute a model, infer requirements from the conversation, carry state between turns, test actual group operations or checkout, measure conversational task success, establish real-world clarification correctness, or provide a constraint-violation rate, latency, token usage or cost. Exact quoted source spans do not establish semantic correctness. A genuinely independent held-out set, actual current-source provider execution, human outcome review and end-to-end multi-turn acceptance remain open. Do not tune a model on the held-out fixtures and call the subsequent result independent.

Run with the application's installed Python dependencies:

```sh
python -m evals.multilingual_fixture_validation_v7
python -m unittest backend.tests.test_multilingual_fixture_validation_v7 -q
```

The runner prints SHA-256 fingerprints of the two source files and fixture counts. It never calls a provider or publishes private organizer material.
