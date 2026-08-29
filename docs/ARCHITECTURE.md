# Architecture (short form)

Full rationale and contracts: [BLUEPRINT.md](BLUEPRINT.md). Diagram: [architecture.mmd](architecture.mmd).

## One service, five modules

A single FastAPI service on **Cloud Run** contains everything:

| Module | Responsibility | May import |
|---|---|---|
| `app/` | HTTP only: UI routes (Jinja2 forms) and Cloud Tasks job routes (OIDC / `X-Job-Secret`) | workflows, store, domain |
| `workflows/` | Deterministic orchestration W1–W6; **the only write path** besides `app/` forms | agents, evidence, store, domain, infra |
| `agents/` | **The only module that touches ADK / google.genai.** Six typed LLM boundaries | evidence (as tools), domain models |
| `evidence/` | Read-only parameterized BigQuery queries (3 simulated enterprise datasets) | — |
| `store/` | Firestore behind a 6-method interface (+ in-memory fake for tests) | domain |
| `domain/` | Pure: entities, the transition table, citation integrity, effectiveness rule, cosine recurrence | nothing with IO |
| `infra/` | Thin adapters: Cloud Tasks (with `SYNC_JOBS` inline switch), Slack, clock, OTel | — |

## The core loop (W3, verify a claim)

1. UI claim → run doc `verification_runs/{claim_id}` (QUEUED) → Cloud Task `verify-{claim_id}`.
2. Job route → `workflows/verify.py`: claim the run in a version-checked transaction
   (duplicate delivery = no-op; stale RUNNING = restart from scratch).
3. Investigators run **in parallel**, one per contract requirement, each with its own
   read-only toolset; every tool call is captured `{agent, tool, args, record_ids, ms}`.
4. Deterministic verification of agent output: schema (retry once) → **citation
   integrity** (a cited `record_id` that was never fetched drops the finding and taints
   the report) → deterministic INCONCLUSIVE if any report FAILED/TAINTED/UNDETERMINED →
   otherwise the tool-less **adjudicator** decides → **policy guard** (VERIFIED with an
   unsatisfied requirement is downgraded, `ADJUDICATOR_DISAGREEMENT`).
5. One transaction writes the completed run + action transition; events (with citations
   and token usage) land on the incident timeline; Slack is notified.
6. All actions VERIFIED → incident WATCHING → effectiveness checks at day 30/60/90
   (Cloud Tasks `schedule_time`; the demo simulates them on demand). A failed check
   reopens the incident, drafts containment, and waits for a human approval; approval
   places a (simulated) MES hold. New incidents are embedded and checked for recurrence
   against previously "fixed" ones.

## Invariants

- Control flow is code; LLMs only return validated Pydantic objects.
- No agent tool can write; all writes go through `domain/transitions.transition()`
  inside version-checked Firestore transactions.
- Firestore is the only state; every agent call uses a fresh in-memory ADK session.
- Every background job is idempotent on a document id with a deterministic task name.
- Every failure path lands in a defined state (FAILED report, INCONCLUSIVE verdict,
  CONTRACT_FAILED, SKIPPED check) — never a crash that corrupts state, never a
  swallowed exception.
