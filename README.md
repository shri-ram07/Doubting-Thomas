# Doubting Thomas

*Every "marked as done" corrective action is an unproven claim.*

After an industrial or medical-device incident, corrective actions are closed on the
owner's say-so. Nobody verifies the closure against evidence; nobody watches whether the
fix actually worked; recurrences are never linked back to the incident that was
supposedly fixed. Doubting Thomas is an agent that:

1. **Derives** what evidence would prove an action is done (an *evidence contract*),
2. **Finds** that evidence in enterprise systems (LMS, document control, ops data),
3. **Rejects** unsubstantiated closures, citing the exact records and gaps,
4. **Watches** outcome data for 30/60/90 days after verification and **reopens** the
   incident with a containment proposal the moment the data says the fix stopped working,
5. **Links** recurring incidents back to their "fixed" predecessor.

Built for **Google All Things Agentic 2026 — Fortified Enterprise Fleet track**.

## Stack (explicit, per hackathon rules)

- **Models:** Gemini 3.5 via **Vertex AI** — default `gemini-3.5-flash` for all six LLM
  boundaries, `gemini-embedding-001` for recurrence matching. Model ids are config
  (`MODEL_PLANNER`, `MODEL_INVESTIGATOR`, `MODEL_ADJUDICATOR`, `MODEL_JUDGE`,
  `MODEL_EMBEDDING`); verify the exact ids available in your project before the demo.
- **Framework:** **Google ADK (Python) 2.8.0** (pinned in `pyproject.toml`) — tool loop,
  callbacks (tool-call capture), usage metadata, OTel spans.
- **Google Cloud:** **Cloud Run** (one FastAPI service), **Firestore** (all state),
  **BigQuery** (three simulated enterprise datasets), **Cloud Tasks** (durable named
  jobs + future-scheduled checks), Cloud Trace + Secret Manager.

## Honest disclosures

- The three evidence systems (`plant_lms`, `plant_docs`, `plant_ops`) are **simulated
  BigQuery datasets** seeded by `scripts/seed_bigquery.py`. Real connectors would be
  adapters behind the same read-only tool signatures in `evidence/`.
- **Time is simulated** for the demo: effectiveness windows (day 30/60/90) are seeded
  into the future and run on demand via the "Simulate day-N check" button
  (`DEMO_MODE=true`); in normal mode the checks are scheduled with Cloud Tasks
  `schedule_time`. The MES hold on approval is a recorded simulated call.
- Every visible behavior in the demo is real: real Gemini calls through ADK, real
  BigQuery reads, real Firestore transactions, real Cloud Tasks deliveries.

## Deploy from scratch

```bash
# 0. prerequisites: gcloud CLI authenticated, a GCP project with billing
export PROJECT_ID=your-project

# 1. infrastructure (idempotent): APIs, Firestore, BQ datasets, queue, SA, IAM, secrets
./scripts/setup_gcp.sh

# 2. seed the evidence systems (phase 1 = the 6/3/5 training split)
pip install -e ".[dev]"           # python 3.12
export GOOGLE_CLOUD_PROJECT=$PROJECT_ID
python scripts/seed_bigquery.py --phase 1

# 3. set real secret values (job secret, slack webhook, ui password, model api key)
printf 'my-job-secret' | gcloud secrets versions add thomas-job-secret --data-file=-
printf 'your-gemini-api-key' | gcloud secrets create thomas-api-key --data-file=-

# 4. deploy to Cloud Run
#    Model boundary defaults to the Gemini Developer API key (secret thomas-api-key).
#    For Vertex AI instead: GOOGLE_GENAI_USE_VERTEXAI=true MODEL_LOCATION=global ./scripts/deploy.sh
#    Model ids are env-driven: export MODEL_PLANNER=... etc. to override the app defaults.
./scripts/deploy.sh

# 5. sanity: ADK spike + live evals (optional)
python scripts/adk_spike.py
RUN_GCP_TESTS=1 RUN_LLM_TESTS=1 pytest tests/store tests/evidence tests/agents

# 6. full E2E rehearsal (in-process, SYNC_JOBS=true)
python scripts/demo.py --reset
# or against the deployed service (real Cloud Tasks):
export ID_TOKEN=$(gcloud auth print-identity-token)
python scripts/demo.py --reset --base-url https://thomas-xxxx.run.app
```

### Reaching the UI when the service is private

`deploy.sh` asks for `--allow-unauthenticated`, but an org policy can refuse the `allUsers`
binding (it does on the project this was built against) — gcloud warns and deploys anyway, and
the service then answers **403** to unauthenticated requests. That is fine; nothing needs to be
public. Grant yourself `roles/run.invoker` and tunnel:

```bash
gcloud components install cloud-run-proxy    # one-time; needs an elevated shell on Windows
gcloud run services proxy thomas --region us-central1 --port 8080   # then open localhost:8080
```

Scripts hitting the service directly need `ID_TOKEN=$(gcloud auth print-identity-token)`, which
`scripts/demo.py` reads. Cloud Tasks is unaffected — it authenticates with an OIDC token as
`thomas-run@`.

### Replaying the demo against the deployed service

Jobs are enqueued under deterministic task names (`contract-ACT-0417-1-1` and friends) so a
retried POST can't run a workflow twice. Cloud Tasks remembers a completed task's name for about
an hour, which is correct in production but bites the demo: `demo.py --reset` wipes Firestore and
then recreates the *same* names, so a second remote run inside that hour is silently dropped —
the enqueue logs `already enqueued; no-op`, no task dispatches, and the script times out waiting
for a contract.

Either wait out the hour, or roll the queue (env var only, no rebuild):

```bash
gcloud tasks queues create thomas-jobs-3 --location=us-central1   --max-dispatches-per-second=2 --max-concurrent-dispatches=4 --max-attempts=3 --min-backoff=10s
gcloud run services update thomas --region=us-central1 --update-env-vars TASKS_QUEUE=thomas-jobs-3
```

Never `purge` a queue to clear this: purging extends the name-dedup window from 1 hour to 9 days.
In-process runs (`demo.py` with no `--base-url`) are unaffected — they bypass Cloud Tasks.

## The demo scenario

`INC-0417`: luer connector disconnections on product P-2201 ("Cardio-Set 12", line L3);
root cause: worn torque driver + night-shift operators skipping torque verification.
Action `ACT-0417-1` retrains the L3 night shift on SOP-117 rev C; `ACT-0417-2` revises
SOP-117 to add the 0.45 N·m torque-verification step.

Phase-1 data: of 14 night-shift operators, 6 have rev C training, 3 only superseded
rev B, 5 none. Clicking **Mark complete** on ACT-0417-1 triggers verification and comes
back **REJECTED**, naming all 8 non-compliant operators with record citations. Seed
phase 2 (`--phase 2`), reclaim → **VERIFIED**. ACT-0417-2 verifies against the actual
rev C text → incident **WATCHING**. Day-30 check **PASS** (≈8/10k vs baseline 12/10k);
day-60 **FAIL** (≈13/10k) → incident **REOPENED**, containment proposal awaiting
approval → approve → **HOLD_PLACED** + Slack. Creating `INC-0442` with a semantically
similar description links it back to INC-0417 as a recurrence.

## Development

```bash
pip install -e ".[dev]"
pytest                      # 218 unit + workflow tests, no network, no credentials
uvicorn app.main:app        # local UI; SYNC_JOBS=true runs jobs inline
```

`RUN_GCP_TESTS=1` adds Firestore/BigQuery integration tests; `RUN_LLM_TESTS=1` adds the
live agent evals (E1–E5, including the prompt-injection check E5).

## Repository map

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (short) and
[docs/BLUEPRINT.md](docs/BLUEPRINT.md) (full design, contracts, state machines).

## Known limitations

Two investigator domains (training, documents); a single configurable improvement-ratio
rule rather than SPC; single tenant; simulated evidence systems and clock as disclosed
above.
