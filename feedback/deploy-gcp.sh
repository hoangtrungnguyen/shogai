#!/usr/bin/env bash
# Deploy the Shōgai feedback service to Google Cloud (TSK-009.10). Idempotent: run it again after a change, or after
# it stopped to ask for something, and it carries on from where things are.
#
#   ./feedback/deploy-gcp.sh --dry-run                      print every command and run none (no gcloud call at all)
#   ./feedback/deploy-gcp.sh                                 create what is missing, build, deploy
#   ./feedback/deploy-gcp.sh --billing-account 0X0X0X-…     also link this billing account to the project (you pick it)
#   ./feedback/deploy-gcp.sh --project ID                   another project id than shogai-feedback
#   ./feedback/deploy-gcp.sh --budget 130000VND             the budget in your billing account's currency (else 5USD)
#
# 1. Project shogai-feedback, or shogai-feedback-<random> if that id is taken (remembered in feedback/.gcp-project).
# 2. Billing: unless the project has a billing account, it lists yours and stops; you pick one.
# 3. APIs: Cloud Run, Firestore, Artifact Registry, Cloud Build (and IAM and Billing Budgets, which steps 5 and 8 use).
# 4. Firestore in Native mode, in asia-southeast1, with the composite indexes the admin page's queries need (the
#    emulator the tests use never asks for one; store.py names the queries).
# 5. Service accounts: feedback-run@ runs both services with roles/datastore.user only; feedback-build@ builds.
# 6. The image, built by Cloud Build into Artifact Registry, tagged with the git commit:
#    asia-southeast1-docker.pkg.dev/<project>/shogai/feedback:<commit>
# 7. Cloud Run: shogai-feedback (ingest, public, at most 1 instance so its rate limit holds, 256 MiB) and
#    shogai-feedback-admin (the admin page, no public access: open it with ./feedback/admin.sh).
# 8. A budget of US$5 on the project, with e-mail alerts at 50% and 100%.
# 9. The ingest URL, and its /health answer.
# Every command names its project: gcloud's current project and quota project are neither used nor changed (no call
# is billed to them: they may belong to another app, or be deleted); the budget names this project as its own.
set -euo pipefail
export CLOUDSDK_BILLING_QUOTA_PROJECT=LEGACY

HERE="$(cd "$(dirname "$0")" && pwd)"
REGION=asia-southeast1
REPO=shogai
INGEST=shogai-feedback
ADMIN=shogai-feedback-admin
DRY=0 PROJECT="" BILLING="" BUDGET=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --project) PROJECT="$2"; shift ;;
    --billing-account) BILLING="$2"; shift ;;
    --budget) BUDGET="$2"; shift ;;
    -h | --help) sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$PROJECT" ] || PROJECT="$(cat "$HERE/.gcp-project" 2> /dev/null || echo shogai-feedback)"

step() { printf '\n== %s\n' "$*"; }
show() { printf '+'; printf ' %q' "$@"; printf '\n'; }
# run COMMAND...: print it, then run it (not in a dry run).
run() { show "$@"; [ "$DRY" = 1 ] || "$@"; }
run_quiet() { show "$@"; [ "$DRY" = 1 ] || "$@" > /dev/null; }
# exists COMMAND...: a read-only lookup that succeeds when the thing is there. A dry run prints it and assumes not.
exists() {
  if [ "$DRY" = 1 ]; then printf '?'; printf ' %q' "$@"; printf '   # a dry run assumes: not there yet\n'; return 1; fi
  "$@" > /dev/null 2>&1
}
# retry COMMAND...: a new service account takes a few seconds to be usable in IAM bindings.
retry() {
  local tries=0
  until "$@"; do
    tries=$((tries + 1))
    [ "$tries" -lt 6 ] || return 1
    echo "  (not ready yet; trying again in 5 s)"
    sleep 5
  done
}

if [ "$DRY" = 1 ]; then
  echo "Dry run: the commands a first deploy runs, in order. Lines starting with ? are read-only lookups."
else
  command -v gcloud > /dev/null || { echo "gcloud is not installed." >&2; exit 1; }
  echo "Signed in to gcloud as $(gcloud config get-value account 2> /dev/null)."
fi

step "1. Project $PROJECT"
if exists gcloud projects describe "$PROJECT"; then
  echo "Using project $PROJECT (it exists and you can open it)."
elif [ "$DRY" = 1 ]; then
  run gcloud projects create "$PROJECT" --name="Shogai feedback"
  echo "#   (if that id is taken, it creates shogai-feedback-<6 random hex digits> instead)"
else
  show gcloud projects create "$PROJECT" --name="Shogai feedback"
  if out="$(gcloud projects create "$PROJECT" --name="Shogai feedback" 2>&1)"; then
    echo "$out"
  else
    echo "$out" >&2
    # Project ids are global: only when this one belongs to someone else, take another. Any other error stops here.
    grep -qiE 'already in use|already exists|ALREADY_EXISTS' <<< "$out" || exit 1
    PROJECT="shogai-feedback-$(openssl rand -hex 3)"
    echo "That id is taken; trying $PROJECT."
    run gcloud projects create "$PROJECT" --name="Shogai feedback"
  fi
fi
[ "$DRY" = 1 ] || echo "$PROJECT" > "$HERE/.gcp-project"

step "2. Billing"
linked=""
if [ "$DRY" = 1 ]; then
  exists gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)' || true
else
  linked="$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)' 2> /dev/null || true)"
fi
case "$linked" in
  True | true) echo "Billing is linked." ;;
  *)
    if [ -n "$BILLING" ]; then
      run gcloud billing projects link "$PROJECT" --billing-account="$BILLING"
    elif [ "$DRY" = 1 ]; then
      BILLING=BILLING_ACCOUNT_ID
      run gcloud billing projects link "$PROJECT" --billing-account="$BILLING"
      echo "#   (a real run lists your billing accounts and stops here until you pick one with --billing-account)"
    else
      echo "Project $PROJECT has no billing account yet. Yours:"
      gcloud billing accounts list --filter=open=true --format='table(name.basename():label=ID,displayName:label=NAME)'
      echo "Pick one and run this again with --billing-account ID (or link it in the Cloud console)."
      exit 3
    fi
    ;;
esac
if [ -z "$BILLING" ]; then
  BILLING="$(gcloud billing projects describe "$PROJECT" --format='value(billingAccountName.basename())')"
fi

step "3. APIs"
run gcloud services enable run.googleapis.com firestore.googleapis.com artifactregistry.googleapis.com \
  cloudbuild.googleapis.com iam.googleapis.com billingbudgets.googleapis.com --project="$PROJECT"

step "4. Firestore (Native mode, $REGION)"
if exists gcloud firestore databases describe --database='(default)' --project="$PROJECT"; then
  echo "The database exists."
else
  run gcloud firestore databases create --database='(default)' --location="$REGION" --type=firestore-native \
    --project="$PROJECT"
fi
# index COLLECTION FIELD...: a composite index, ascending on each field; one that exists already is kept. It waits until
# the index is built (a few minutes the first time).
index() {
  local group="$1" cmd out field
  shift
  cmd=(gcloud firestore indexes composite create --collection-group="$group" --query-scope=COLLECTION)
  for field in "$@"; do cmd+=(--field-config="field-path=$field,order=ascending"); done
  cmd+=(--database='(default)' --project="$PROJECT")
  show "${cmd[@]}"
  [ "$DRY" = 0 ] || return 0
  if ! out="$("${cmd[@]}" 2>&1)"; then
    grep -qiE 'already exists|ALREADY_EXISTS' <<< "$out" && { echo "  (the index exists)"; return 0; }
    echo "$out" >&2
    return 1
  fi
}
index ratings app_version rating  # average rating by app version
index usage week total_errors total_jobs total_model_calls total_pages  # the weekly sums

step "5. Service accounts"
RUN_SA="feedback-run@$PROJECT.iam.gserviceaccount.com"
BUILD_SA="feedback-build@$PROJECT.iam.gserviceaccount.com"
exists gcloud iam service-accounts describe "$RUN_SA" --project="$PROJECT" \
  || run gcloud iam service-accounts create feedback-run --display-name="Feedback service (Cloud Run)" \
    --project="$PROJECT"
exists gcloud iam service-accounts describe "$BUILD_SA" --project="$PROJECT" \
  || run gcloud iam service-accounts create feedback-build --display-name="Feedback image (Cloud Build)" \
    --project="$PROJECT"
retry run_quiet gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$RUN_SA" \
  --role=roles/datastore.user --condition=None
for role in roles/artifactregistry.writer roles/logging.logWriter roles/storage.objectViewer; do
  retry run_quiet gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$BUILD_SA" \
    --role="$role" --condition=None
done

step "6. Image"
exists gcloud artifacts repositories describe "$REPO" --location="$REGION" --project="$PROJECT" \
  || run gcloud artifacts repositories create "$REPO" --repository-format=docker --location="$REGION" \
    --description="Shogai images" --project="$PROJECT"
TAG="$(git -C "$HERE" rev-parse --short=12 HEAD)"
[ -z "$(git -C "$HERE" status --porcelain -- .)" ] || TAG="$TAG-dirty-$(date +%Y%m%d%H%M%S)"  # uncommitted changes
IMAGE="$REGION-docker.pkg.dev/$PROJECT/$REPO/feedback:$TAG"
if exists gcloud artifacts docker images describe "$IMAGE" --project="$PROJECT"; then
  echo "$IMAGE is built."
else
  cd "$HERE"  # the build's source: this folder, less what .gcloudignore leaves out
  run gcloud builds submit . --config=cloudbuild.yaml --substitutions="_IMAGE=$IMAGE" \
    --service-account="projects/$PROJECT/serviceAccounts/$BUILD_SA" --project="$PROJECT"
fi

step "7. Cloud Run"
common=(--image="$IMAGE" --region="$REGION" --project="$PROJECT" --service-account="$RUN_SA" --max-instances=1
  --memory=256Mi --cpu=1 --concurrency=20 --timeout=30 --quiet)
run gcloud run deploy "$INGEST" "${common[@]}" --allow-unauthenticated \
  --set-env-vars="SHOGAI_FEEDBACK_ROLE=ingest,SHOGAI_FEEDBACK_PROJECT=$PROJECT,SHOGAI_FEEDBACK_TRUST_FORWARDED=true"
run gcloud run deploy "$ADMIN" "${common[@]}" --no-allow-unauthenticated \
  --set-env-vars="SHOGAI_FEEDBACK_ROLE=admin,SHOGAI_FEEDBACK_PROJECT=$PROJECT"

step "8. Budget"
amount="$BUDGET"
if [ -z "$amount" ]; then
  currency=USD
  [ "$DRY" = 1 ] || currency="$(gcloud billing accounts describe "$BILLING" --format='value(currencyCode)')"
  [ "$currency" = USD ] && amount=5USD
fi
if [ -z "$amount" ]; then
  echo "Your billing account bills in $currency: run this again with --budget <about US\$5 in $currency>$currency."
elif [ "$DRY" = 0 ] && [ -n "$(gcloud billing budgets list --billing-account="$BILLING" --billing-project="$PROJECT" \
  --filter="displayName=shogai-feedback" --format='value(name)' 2> /dev/null)" ]; then
  echo "The budget exists."
else
  [ "$DRY" = 0 ] || exists gcloud billing budgets list --billing-account="$BILLING" --billing-project="$PROJECT" \
    --filter="displayName=shogai-feedback" --format='value(name)' || true
  run gcloud billing budgets create --billing-account="$BILLING" --billing-project="$PROJECT" \
    --display-name=shogai-feedback --budget-amount="$amount" --filter-projects="projects/$PROJECT" \
    --threshold-rule=percent=0.5 --threshold-rule=percent=1.0
fi

step "9. Ingest URL"
if [ "$DRY" = 1 ]; then
  show gcloud run services describe "$INGEST" --region="$REGION" --project="$PROJECT" --format='value(status.url)'
  echo "#   (a real run prints the https://…run.app URL here and checks its /health)"
else
  url="$(gcloud run services describe "$INGEST" --region="$REGION" --project="$PROJECT" --format='value(status.url)')"
  echo "Ingest URL: $url"
  curl -fsS --retry 3 "$url/health" && echo
  echo "Admin page: ./feedback/admin.sh"
fi
