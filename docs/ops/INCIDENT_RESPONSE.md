# Incident Response

## Immediate rule

If market truth, account truth, order truth, or risk state is uncertain: **do not create new exposure**.

## Sequence

1. Halt new intents.
2. Record incident timestamp/class.
3. Snapshot logs/config/market/account state.
4. Query authoritative venue state.
5. Reconcile open orders and positions.
6. Decide whether controlled reduction is safer than waiting.
7. Repair/root-cause in a separate bounded task.
8. Run regression/fault-injection tests.
9. Write incident receipt/postmortem.
10. Resume only after the relevant promotion gate is restored.
