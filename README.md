# Night Watch

Competition service implementation for the ByteCity AI Hackathon problem.

## Run locally

Requires Python 3.10 or newer; there are no third-party packages.

```sh
python main.py
```

The service listens on `0.0.0.0:8000` by default. Set `PORT` to change the port. `GET /health` returns a readiness response. The grader endpoint `POST /decide` accepts one event JSON object and returns its status and JSON response.

## Deploy

The included Dockerfile can be used with a container host that provides a public HTTPS URL. Configure the host to pass its assigned port through `PORT`. Keep the process running for the full evaluation window. State is held in memory and is isolated by `session_id`.

## Design

- `night_watch/rules.py` contains natural-language rule parsing, compilation, and evaluation.
- `night_watch/night.py` contains per-night state, ordered event processing, ledger operations, and historical features.
- `night_watch/validation.py` contains event schema checks.
- `night_watch/service.py` contains the HTTP endpoints and session routing; `main.py` remains the executable entry point.
- Per-session ordered event buffer with the configured gap timeout, sequence/payload idempotency, and independent balances, rules, holds, and freezes.
- Money pipeline for incoming credits, frozen accounts, insufficient funds, rules, hold capacity, freezes, and held reservations.
- Rule-set replacement, priority order, default decision, stop/continue behavior, conditions and typed comparisons.
- Event history features are calculated from earlier accepted events using event timestamps.
- The English rule compiler follows the published phrase conventions and keyword meanings. It returns the documented compilation error if it cannot safely map a clause, rather than inventing an extra fraud signal.

## Problem statement page 4 coverage

The scenario page describes the system at a high level. Its code-level requirements map to this implementation as follows:

| Page 4 requirement | Implementation |
| --- | --- |
| One service with two grader endpoints | `GET /health` and `POST /decide` in `Handler` |
| Keep each simulated night separate | `Engine.sessions` stores a separate `Night` keyed by `session_id` |
| Put events in sequence and retain night history | `Night.submit`, `Night._pump`, and `Night.history` |
| Apply rules that change during the night | `RULES_UPDATE` replaces the compiled ruleset; history stays on the `Night` |
| Return each decision synchronously | The event handler waits for the event's ordered processing and returns its JSON result |
| Use synthetic night data without customer-specific assumptions | Account and customer state comes from each `SESSION_START`; the service does not call an external bank or data source |

Page 4 also lists requirements that cannot be completed by source code alone: the service must be deployed behind public HTTPS, stay available during evaluation, and be submitted with a repository and video. The container file supports deployment, but it does not create those external deliverables.

## Important scope note

This implementation has been checked against the supplied Night 0 practice trace, but not against the organizers' hidden grader. The rule language permits many alternate phrasings, and the natural-language compiler uses conventional phrase patterns rather than a full general-purpose language model. Review `night_watch/rules.py` before deployment and expand phrase coverage if you have additional organizer examples. The service code does not itself create a hosted endpoint, GitHub repository, or submission-form entry; those are separate deliverables in the problem statement.
