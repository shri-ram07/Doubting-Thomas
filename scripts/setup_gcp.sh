#!/usr/bin/env bash
# Idempotent GCP setup for Doubting Thomas.
# Usage: PROJECT_ID=my-project ./scripts/setup_gcp.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-us-central1}"
QUEUE="${QUEUE:-thomas-jobs}"
RUN_SA_NAME="${RUN_SA_NAME:-thomas-run}"
RUN_SA="${RUN_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "${PROJECT_ID}"

echo "== Enabling APIs =="
gcloud services enable \
  run.googleapis.com \
  firestore.googleapis.com \
  bigquery.googleapis.com \
  cloudtasks.googleapis.com \
  aiplatform.googleapis.com \
  secretmanager.googleapis.com \
  cloudtrace.googleapis.com \
  cloudbuild.googleapis.com

echo "== Firestore (Native mode, default database) =="
if ! gcloud firestore databases describe --database="(default)" >/dev/null 2>&1; then
  gcloud firestore databases create --database="(default)" --location="${REGION}" --type=firestore-native
fi

echo "== BigQuery datasets =="
for ds in plant_lms plant_docs plant_ops; do
  bq --project_id="${PROJECT_ID}" mk --dataset --force=true "${PROJECT_ID}:${ds}" >/dev/null
done

echo "== Cloud Tasks queue =="
if ! gcloud tasks queues describe "${QUEUE}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud tasks queues create "${QUEUE}" --location="${REGION}" \
    --max-dispatches-per-second=2 --max-concurrent-dispatches=4 --max-attempts=3 \
    --min-backoff=10s
else
  gcloud tasks queues update "${QUEUE}" --location="${REGION}" \
    --max-dispatches-per-second=2 --max-concurrent-dispatches=4 --max-attempts=3 \
    --min-backoff=10s
fi

echo "== Runtime service account =="
if ! gcloud iam service-accounts describe "${RUN_SA}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${RUN_SA_NAME}" --display-name="Doubting Thomas runtime"
fi
for role in roles/datastore.user roles/bigquery.jobUser roles/cloudtasks.enqueuer \
            roles/aiplatform.user roles/secretmanager.secretAccessor roles/cloudtrace.agent \
            roles/iam.serviceAccountTokenCreator; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${RUN_SA}" --role="${role}" --condition=None >/dev/null
done
# Cloud Tasks attaches an OIDC token (as RUN_SA) to each enqueued task; the enqueuing
# caller (RUN_SA itself) must be able to actAs RUN_SA to do that.
gcloud iam service-accounts add-iam-policy-binding "${RUN_SA}" \
  --member="serviceAccount:${RUN_SA}" --role="roles/iam.serviceAccountUser" >/dev/null

echo "== Cloud Run invoker (needed when org policy blocks --allow-unauthenticated) =="
if gcloud run services describe thomas --region="${REGION}" >/dev/null 2>&1; then
  gcloud run services add-iam-policy-binding thomas --region="${REGION}" \
    --member="serviceAccount:${RUN_SA}" --role="roles/run.invoker" >/dev/null
fi
for ds in plant_lms plant_docs plant_ops; do
  bq add-iam-policy-binding --member="serviceAccount:${RUN_SA}" \
    --role="roles/bigquery.dataViewer" "${PROJECT_ID}:${ds}" >/dev/null
done

echo "== Secrets (created empty if missing; set values yourself) =="
for s in thomas-job-secret thomas-slack-webhook thomas-ui-password; do
  if ! gcloud secrets describe "${s}" >/dev/null 2>&1; then
    printf "CHANGE-ME" | gcloud secrets create "${s}" --data-file=-
  fi
done

echo "Done. Next: python scripts/seed_bigquery.py --phase 1  then  ./scripts/deploy.sh"
