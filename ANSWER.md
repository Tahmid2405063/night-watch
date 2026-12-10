# Night Watch — P-03 answer

## Correct outcome for the transfer (sequence 6)

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
}
```

## Why

Evaluate the events by their event time (`ts`) and sequence, not by delivery/receipt time. The two failed logins occurred at 22:40 and 23:03. The SIM swap occurred at 23:05. The transfer occurred at 23:20, so both failures fall within its preceding 45-minute window, and the SIM swap was 15 minutes earlier.

At sequence 5, the ruleset is replaced with R-ATO-02 and R-ATO-03. At sequence 6:

- **R-ATO-02 does not match:** the payee is new and the SIM swap is recent, but the amount is below 50,000 Taka and there were no outgoing payments in the preceding 10 minutes. Its final OR condition is false.
- **R-ATO-03 matches:** at least two failed logins occurred in the preceding 45 minutes, and the SIM swap was within 60 minutes. The rule says to hold for analysts and continue checking. There are no later rules, so the final decision is `HOLD`.

The 15,000-Taka transfer is held, not posted: `80,000 - 15,000 = 65,000` available balance. No freeze action applies.

## Delivery-order note

Sequences 3 and 4 arrive out of order: the 23:05 SIM swap (seq 4) is delivered before the 23:03 failed login (seq 3). The engine must still use the event timestamps/history to count the seq 3 failure for seq 6. Receipt timestamps do not define the 45-minute rule window. Cache a response by `(session_id, seq)` so a duplicate receives the original response even after the ruleset changes.

## Night-level score field

The supplied trace records `saved_reference = -22500.0` and `saved_if_answered = -22500.0`. Those fields are already equal; this trace does not indicate a change to the supplied saved-Taka total.
