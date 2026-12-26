# Shōgai feedback service

Where Shōgai apps send feedback to their developer, once their user allows it: quick-form ratings and weekly usage
counts. The developer reads them on a private admin page.

```
 Shōgai app (backend) ──▶ shogai-feedback (public, Cloud Run) ──▶ Firestore ◀── shogai-feedback-admin (private)
   only after Allow          POST ratings / usage, DELETE install       ▲            ./feedback/admin.sh
                                                                         └─ you, signed in with gcloud
```

## What arrives

- **Ratings** (`ratings/{rating_id}`): a 1-5 rating, the chips picked, optional text (at most 1000 characters), the
  app version, the platform (such as `macOS 15.3 · app`) and the install's random id. The app makes the rating id, so a
  resend replaces the same document.
- **Weekly usage** (`usage/{install_id}_{week_start}`): counts of pages by route template (`person`, never the path),
  AI jobs by kind and outcome, and model calls by task and provider. A retry replaces the row.
- **Never**: people, names, notes, photos, files, questions, answers, keys, slugs or paths. Chips and count keys are
  checked against [`vocab.json`](shogai_feedback/vocab.json) and anything else is dropped. The app keeps a copy,
  `backend/shogai/feedback_vocab.json`; a backend test checks the two are equal.

The ingest service refuses bodies over 8 KB (by `Content-Length`, before reading them), allows 30 requests an hour per
address (slowapi, in memory: hence `--max-instances 1`), and logs no request body. An app asks for its data to be
deleted with `DELETE /api/installs` and its id in the `X-Install-Id` header, never in the path, so request logs
don't hold it.

## Routes

`SHOGAI_FEEDBACK_ROLE` picks which routes one image serves:

| Role | Route | |
|---|---|---|
| `ingest` | `POST /api/ratings` | a rating (above) |
| `ingest` | `POST /api/usage` | a week's counts |
| `ingest` | `DELETE /api/installs` | header `X-Install-Id`: delete every rating and usage row of that install → `{deleted}` |
| `admin` | `GET /` | the admin page: latest ratings, count and average per app version (Firestore aggregation queries), chips, weekly totals |
| `admin` | `GET /export.csv?collection=ratings\|usage` | everything as CSV (text a spreadsheet would run as a formula starts with `'`) |
| both | `GET /health` | `{ok, role, version}` |

## Deploy (Google Cloud)

Project `shogai-feedback` in `asia-southeast1`. [`deploy-gcp.sh`](deploy-gcp.sh) does every step and can run again
after a change; every command names the project, so gcloud's current project is neither used nor changed.

```bash
./feedback/deploy-gcp.sh --dry-run                       # print every command, run none
./feedback/deploy-gcp.sh                                 # 1. project (stops at billing: lists your accounts)
./feedback/deploy-gcp.sh --billing-account 0X0X0X-0X0X0X-0X0X0X   # 2. link it, then APIs … budget, URL
```

It creates the project (or `shogai-feedback-<random>` if that id is taken, remembered in `.gcp-project`), links the
billing account you name, enables the APIs, creates Firestore in Native mode, a service account `feedback-run@` with
`roles/datastore.user` only (and `feedback-build@` for Cloud Build), builds the image into Artifact Registry tagged
with the git commit, deploys `shogai-feedback` (public, at most 1 instance, 256 MiB) and `shogai-feedback-admin` (no
public access), sets a US$5 budget with alerts at 50% and 100% (`--budget 130000VND` when the billing account bills
in another currency), and prints the ingest URL. That URL is the app's default `SHOGAI_FEEDBACK_URL`
(`backend/shogai/config.py`): https://shogai-feedback-858028414121.asia-southeast1.run.app. It also makes the two
Firestore composite indexes the admin page's queries need; the emulator the tests use never asks for them.
`./feedback/admin.sh` needs gcloud's `cloud-run-proxy` component (gcloud offers to install it the first time).

Read the feedback:

```bash
./feedback/admin.sh      # gcloud run services proxy shogai-feedback-admin → http://localhost:8092
```

## Run and test locally

Python ≥ 3.11 with [uv](https://docs.astral.sh/uv/), and the Firestore emulator
(`gcloud components install cloud-firestore-emulator`):

```bash
cd feedback
uv run pytest            # starts the emulator on a free port (or uses FIRESTORE_EMULATOR_HOST); never a real project

gcloud emulators firestore start --host-port=127.0.0.1:8183 --project=shogai-feedback-local &
export FIRESTORE_EMULATOR_HOST=127.0.0.1:8183 SHOGAI_FEEDBACK_PROJECT=shogai-feedback-local
SHOGAI_FEEDBACK_PORT=8091 uv run shogai-feedback                             # ingest on http://127.0.0.1:8091
SHOGAI_FEEDBACK_ROLE=admin SHOGAI_FEEDBACK_PORT=8092 uv run shogai-feedback  # admin on http://127.0.0.1:8092
```

Then start the app with `SHOGAI_FEEDBACK_URL=http://127.0.0.1:8091`.

Settings (`SHOGAI_FEEDBACK_*`, read with pydantic-settings): `ROLE` (`ingest`), `PROJECT`, `DATABASE` (`(default)`),
`COLLECTION_PREFIX`, `MAX_BODY` (8192), `RATE_LIMIT` (`30/hour`), `TRUST_FORWARDED` (Cloud Run: the caller's address is
the last `X-Forwarded-For` entry), `HOST`, `PORT` (Cloud Run's `$PORT` wins).
