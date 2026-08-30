#!/usr/bin/env bash
# Deploy Doubting Thomas to Cloud Run.
# Usage: PROJECT_ID=my-project ./scripts/deploy.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-thomas}"
RUN_SA="${RUN_SA:-thomas-run@${PROJECT_ID}.iam.gserviceaccount.com}"

# --set-env-vars replaces the whole set, so every var the running service needs must be
# listed here. UI_USER in particular: dropping it silently disables the UI's basic auth,
# and the service is reachable by allUsers.

gcloud config set project "${PROJECT_ID}"

# Model boundary: Gemini Developer API key (default) or Vertex AI. Model ids come from
# the environment so nothing is pinned in code; unset ones keep the app defaults.
USE_VERTEXAI="${GOOGLE_GENAI_USE_VERTEXAI:-false}"
KEY_SECRET=""
if [[ "${USE_VERTEXAI}" != "true" ]]; then
  KEY_SECRET=",GOOGLE_API_KEY=${API_KEY_SECRET:-thomas-api-key}:latest"
fi
MODEL_ENV=""
for var in MODEL_PLANNER MODEL_INVESTIGATOR MODEL_ADJUDICATOR MODEL_JUDGE MODEL_EMBEDDING; do
  if [[ -n "${!var:-}" ]]; then
    MODEL_ENV="${MODEL_ENV},${var}=${!var}"
  fi
done

gcloud run deploy "${SERVICE}" \
  --source . \
  --region "${REGION}" \
  --service-account "${RUN_SA}" \
  --timeout 900 \
  --max-instances 3 \
  --memory 1Gi \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION},GOOGLE_CLOUD_MODEL_LOCATION=${MODEL_LOCATION:-${REGION}},GOOGLE_GENAI_USE_VERTEXAI=${USE_VERTEXAI},SYNC_JOBS=false,DEMO_MODE=true,TASKS_QUEUE=${QUEUE:-thomas-jobs},TASKS_SERVICE_ACCOUNT=${RUN_SA},ENABLE_TRACING=true,UI_USER=${UI_USER:-judge}${MODEL_ENV}" \
  --set-secrets "JOB_SECRET=thomas-job-secret:latest,SLACK_WEBHOOK_URL=thomas-slack-webhook:latest,UI_PASSWORD=thomas-ui-password:latest${KEY_SECRET}"

SERVICE_URL="$(gcloud run services describe "${SERVICE}" --region "${REGION}" --format 'value(status.url)')"
echo "Service URL: ${SERVICE_URL}"

# The service must know its own URL (OIDC audience + task targets).
gcloud run services update "${SERVICE}" --region "${REGION}" \
  --update-env-vars "SERVICE_URL=${SERVICE_URL}"

echo "Deployed. UI: ${SERVICE_URL}  (login ${UI_USER:-judge} / thomas-ui-password secret)"
