#!/usr/bin/env bash
# Deploy Doubting Thomas to Cloud Run.
# Usage: PROJECT_ID=my-project ./scripts/deploy.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-thomas}"
RUN_SA="${RUN_SA:-thomas-run@${PROJECT_ID}.iam.gserviceaccount.com}"

gcloud config set project "${PROJECT_ID}"

gcloud run deploy "${SERVICE}" \
  --source . \
  --region "${REGION}" \
  --service-account "${RUN_SA}" \
  --timeout 900 \
  --max-instances 3 \
  --memory 1Gi \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION},GOOGLE_CLOUD_MODEL_LOCATION=${MODEL_LOCATION:-${REGION}},GOOGLE_GENAI_USE_VERTEXAI=true,SYNC_JOBS=false,DEMO_MODE=true,TASKS_QUEUE=${QUEUE:-thomas-jobs},TASKS_SERVICE_ACCOUNT=${RUN_SA},ENABLE_TRACING=true" \
  --set-secrets "JOB_SECRET=thomas-job-secret:latest,SLACK_WEBHOOK_URL=thomas-slack-webhook:latest,UI_PASSWORD=thomas-ui-password:latest"

SERVICE_URL="$(gcloud run services describe "${SERVICE}" --region "${REGION}" --format 'value(status.url)')"
echo "Service URL: ${SERVICE_URL}"

# The service must know its own URL (OIDC audience + task targets).
gcloud run services update "${SERVICE}" --region "${REGION}" \
  --update-env-vars "SERVICE_URL=${SERVICE_URL}"

echo "Deployed. UI: ${SERVICE_URL}  (set UI_USER env var too if you want basic auth)"
