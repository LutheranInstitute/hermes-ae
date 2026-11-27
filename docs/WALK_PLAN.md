# walk_plan · Asimov walks the page, after a human holds

```text
HUMAN://ROOT → ae viewport_dom → ae walk_plan → ASIMOV_WALKER.play(plan) → human hold ≥ 900 ms → APPROVED receipt → walk
```

```json
{"op": "walk_plan", "endpoint": "http://127.0.0.1:9222", "match": "asimov-walker", "goal": "Crear mi primer GitHub"}
{"op": "walk_plan", "digest": {"dom": {"...": "viewport_dom output"}}, "goal": "..."}
{"op": "walk_plan", "url": "https://lutheraninstitute.github.io/asimov-walker/", "goal": "..."}
{"op": "walk_plan", "action": "seal", "plan": {"...": "plan with edited texts"}}
{"op": "walk_plan", "action": "record", "plan": {}, "decision": {"...": "ASIMOV_WALKER.receipts() decision"}}
```

`scripts/walk_plan.py` is the same module as the standalone Hermes plugin
[`hermes-asimov-walker`](https://github.com/LutheranInstitute/asimov-walker/tree/main/hermes).
Plans chain into the unified ae ledger (`WALK://PLAN`, `WALK://SEAL`, `WALK://DECISION`)
unless `HERMES_WALKER_LEDGER` is set. Format, seal, and page side:
[ae.walk/0.1](https://github.com/LutheranInstitute/asimov-walker/blob/main/docs/WALK_PLAN.md).

Read-only: no clicks, no typing, no network writes, no model calls; screen only, never a real robot.
*El agente propone. El humano comprueba y decide.*
