#!/usr/bin/env bash
# Deploy RahiSaathi to Cloud Run. Run from Cloud Shell inside the cloned repo:
#   ./deploy.sh <PROJECT_ID> [REGION]
set -euo pipefail
PROJECT="${1:?usage: ./deploy.sh PROJECT_ID [REGION]}"
REGION="${2:-us-central1}"
SERVICE=rahisaathi

gcloud config set project "$PROJECT"
gcloud services enable aiplatform.googleapis.com run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

# Dedicated runtime identity with only what the app needs: calling Gemini on the Agent Platform.
SA="rahisaathi-run@${PROJECT}.iam.gserviceaccount.com"
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || gcloud iam service-accounts create rahisaathi-run --display-name "RahiSaathi Cloud Run"
gcloud projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:${SA}" --role roles/aiplatform.user --condition=None >/dev/null

# New projects: Cloud Build runs as the default compute service account, which may lack access to the uploaded
# source, Artifact Registry and logs. Grant it the standard builder role (idempotent).
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format 'value(projectNumber)')"
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
gcloud projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:${BUILD_SA}" --role roles/cloudbuild.builds.builder --condition=None >/dev/null
echo "Granted Cloud Build builder role to ${BUILD_SA}; waiting 30s for IAM to propagate..."
sleep 30

# Single instance keeps the in-memory demo state consistent; WebSockets need the long timeout + affinity.
gcloud run deploy "$SERVICE" --source . --region "$REGION" --allow-unauthenticated \
  --service-account "$SA" --min-instances 1 --max-instances 1 --concurrency 80 --timeout 3600 --session-affinity \
  --cpu 1 --memory 512Mi \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT},GOOGLE_CLOUD_LOCATION=${REGION},GOOGLE_GENAI_USE_VERTEXAI=true"

echo
echo "Rider app: $(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')"
echo "Hub console: $(gcloud run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')/hub"
