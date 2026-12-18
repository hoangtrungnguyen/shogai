#!/usr/bin/env bash
# Open the feedback service's admin page. It has no public access: `gcloud run services proxy` signs your requests
# in as you (the Google account gcloud uses), on http://localhost:8092. Stop it with Ctrl-C.
#
#   ./feedback/admin.sh [--project ID] [--port 8092] [--no-open]
set -euo pipefail
export CLOUDSDK_BILLING_QUOTA_PROJECT=LEGACY  # never bill calls to gcloud's configured project (as deploy-gcp.sh)

HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="" PORT="${SHOGAI_FEEDBACK_ADMIN_PORT:-8092}" OPEN=1
while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="$2"; shift ;;
    --port) PORT="$2"; shift ;;
    --no-open) OPEN=0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$PROJECT" ] || PROJECT="$(cat "$HERE/.gcp-project" 2> /dev/null || echo shogai-feedback)"

echo "Admin page of $PROJECT: http://localhost:$PORT (Ctrl-C to stop)"
[ "$OPEN" = 0 ] || ( sleep 4 && open "http://localhost:$PORT" 2> /dev/null ) &
exec gcloud run services proxy shogai-feedback-admin --project="$PROJECT" --region=asia-southeast1 --port="$PORT"
