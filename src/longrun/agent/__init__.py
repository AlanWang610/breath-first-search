"""The scope 8 planning loop as explicit code. No graph-workflow framework (scope 4.2).

Control flow is known in advance, so the loop is a loop. The LLM is called at fixed points
with structured outputs: parse intent, write the one-line comparison beside a close call,
draft tier-4 extractions, propose preference updates. It is never handed the whole tool bag
to sequence freely, it never chooses among routes, and it never draws them.

The loop never pauses to ask the runner anything (ADR 0067): a close call is settled by the
tier key and recorded on the sheet.

Planned modules:
    loop.py          the ten steps of scope 8.1, with the 5-round iteration cap
    intent.py        request -> structured constraints and per-run preference overrides
    tradeoffs.py     one-line comparisons beside the close calls the loop settled
    profile_updates.py  proposed field/value from a conversational statement, confirmed
                     before saving; stated always overrides inferred
    budget.py        latency target, external API and imagery caps, ray-cast degradation
    prompts/         prompt text, versioned alongside the schemas they produce
"""
