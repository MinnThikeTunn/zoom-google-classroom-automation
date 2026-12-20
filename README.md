# Zoom → Google Drive → Google Classroom Automation

$0-forever serverless pipeline that archives completed Zoom cloud recordings to Google Drive, publishes them as Google Classroom materials (with automatic student read access), and moves the Zoom originals to Trash.

## How It Works

1. **Zoom Webhook (`recording.completed`)** hits the **Cloudflare Worker** (`POST /webhooks/zoom`).
2. The Worker verifies Zoom's HMAC-SHA256 signature (`x-zm-signature`), persists the webhook event and creates/deduplicates an Archive Job in **Cloudflare D1**, then triggers **GitHub Actions** via `repository_dispatch` (`zoom-recording-completed`).
3. **GitHub Actions** runs the Python Archive Runner (`python -m zoom_classroom.cli --job-id "$JOB_ID"`):
   - Looks up the Zoom `meeting_id` in [`mappings.json`](mappings.json).
   - Downloads the MP4 recording segment(s) from Zoom.
   - Uploads each MP4 to **Google Drive** using resumable 10 MB chunks, checkpointing each `drive_file_id` back to D1 via `PATCH /internal/jobs/:id`.
   - Creates/reuses the Classroom Topic (default: `"Recordings"`) and publishes a Classwork Material attaching the Drive file(s).
   - Moves the original Zoom cloud recording to **Zoom Trash** (30-day recovery window) **only after** Drive upload and Classroom publication succeed.
4. A Cloudflare **Cron Trigger** (`*/30 * * * *`) automatically retries failed or stale jobs up to `MAX_ATTEMPTS` (default `3`) and sends optional Telegram alerts on permanent failures.

## Repository Layout

- [`worker/`](worker/) — Cloudflare Worker (TypeScript) + D1 SQLite migrations (`0001_initial.sql`) + Vitest suite
- [`runner/`](runner/) — Python 3.11+ Archive Runner + setup scripts + pytest suite
- [`.github/workflows/archive-recording.yml`](.github/workflows/archive-recording.yml) — GitHub Actions workflow triggered by the Worker or manual `workflow_dispatch`
- [`mappings.json`](mappings.json) — Maps `zoom_meeting_id` → `classroom_course_id`
- [`CONTEXT.md`](CONTEXT.md) — Domain glossary and terminology
- [`zoom_google_classroom_implementation_plan.md`](zoom_google_classroom_implementation_plan.md) — Full architecture & implementation plan
- [`docs/adr/`](docs/adr/) — Architecture Decision Records ([ADR 0001](docs/adr/0001-archive-to-google-drive-and-trash-zoom.md), [ADR 0002](docs/adr/0002-cloudflare-worker-d1-and-github-actions-serverless.md))

---

## Local Verification & Testing

### 1. Cloudflare Worker (`worker/`)
```powershell
cd worker
npm install
npm run typecheck
npm test
```

### 2. Python Archive Runner (`runner/`)
```powershell
cd runner
uv venv --python 3.11 .venv
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt pytest -e .
.\.venv\Scripts\pytest.exe -v
```

### 3. Local Worker + D1 Emulation
Test the Worker HTTP endpoints against a local D1 SQLite database before deploying:
```powershell
cd worker
npm run db:migrate:local
npx wrangler dev --local --port 8787 `
  --var ZOOM_WEBHOOK_SECRET_TOKEN:test-zoom-secret `
  --var WORKER_INTERNAL_TOKEN:test-internal-token `
  --var GITHUB_PAT:test-gh-pat
```
Verify health check:
```powershell
Invoke-RestMethod http://127.0.0.1:8787/health
```

---

## Credentials Reference

| Credential | Where to Store | Purpose |
| :--- | :--- | :--- |
| `ZOOM_ACCOUNT_ID` | GitHub Actions Secret | Zoom Server-to-Server OAuth token exchange |
| `ZOOM_CLIENT_ID` | GitHub Actions Secret | Zoom Server-to-Server OAuth app ID |
| `ZOOM_CLIENT_SECRET` | GitHub Actions Secret | Zoom Server-to-Server OAuth app secret |
| `ZOOM_WEBHOOK_SECRET_TOKEN` | Cloudflare Worker Secret | Verifies `x-zm-signature` on incoming Zoom webhooks |
| `GOOGLE_CLIENT_ID` | GitHub Actions Secret | Google Desktop OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | GitHub Actions Secret | Google Desktop OAuth client secret |
| `GOOGLE_REFRESH_TOKEN` | GitHub Actions Secret | Long-lived refresh token for the Publisher Account |
| `GITHUB_PAT` | Cloudflare Worker Secret | Lets Worker trigger `repository_dispatch` on your private repo |
| `WORKER_INTERNAL_TOKEN` | **Both** Worker Secret & GitHub Secret | Shared bearer token authenticating Runner → Worker callbacks |
| `WORKER_BASE_URL` | GitHub Actions Secret | Deployed Worker URL (`https://<name>.workers.dev`) |
| `TELEGRAM_BOT_TOKEN` *(optional)* | Worker Secret & GitHub Secret | Sends failure and unmapped-meeting alerts |
| `TELEGRAM_CHAT_ID` *(optional)* | Worker Secret & GitHub Secret | Destination Telegram chat/group ID |

---

## Production Setup Runbook

### 1. Prerequisites
- A **Google Workspace** account (not personal `@gmail.com`) with a dedicated co-teacher **Publisher Account** added as a teacher to every destination Classroom course.
- A **Zoom Pro** (or higher) account with cloud recording enabled and permission to create a **Server-to-Server OAuth** app.
- A **Cloudflare** free account (no credit card required).
- A private **GitHub** repository hosting this code.
- A **Telegram** bot token and chat ID for failure/unmapped alerts *(optional, recommended)*.

### 2. Google Cloud & OAuth Setup
1. In [Google Cloud Console](https://console.cloud.google.com/), create a project inside your Google Workspace organization.
2. Enable **Google Drive API** and **Google Classroom API**.
3. Configure **OAuth consent screen** as **Internal** (avoids 7-day refresh token expiration and skips public verification).
4. Under **Credentials → Create Credentials → OAuth client ID**, choose **Desktop app** and download `client_secret.json` locally (never commit it).
5. Run the one-time setup script signed in as the **Publisher Account**:
   ```powershell
   .\runner\.venv\Scripts\python.exe runner/scripts/google_oauth_setup.py --client-secrets client_secret.json
   ```
   This requests the required scopes (`drive.file`, `classroom.courseworkmaterials`, `classroom.topics`, `classroom.courses.readonly`) and prints `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REFRESH_TOKEN`. Save all three as **GitHub Actions Secrets**.
6. Set those three variables in your shell and list accessible Classroom course IDs to verify access:
   ```powershell
   $env:GOOGLE_CLIENT_ID = "..."
   $env:GOOGLE_CLIENT_SECRET = "..."
   $env:GOOGLE_REFRESH_TOKEN = "..."
   .\runner\.venv\Scripts\python.exe runner/scripts/list_classroom_courses.py
   ```

### 3. Zoom Server-to-Server OAuth App Setup
1. In [Zoom App Marketplace](https://marketplace.zoom.us/), go to **Develop → Build App → Server-to-Server OAuth**.
2. Copy **Account ID**, **Client ID**, and **Client Secret** (`ZOOM_ACCOUNT_ID`, `ZOOM_CLIENT_ID`, `ZOOM_CLIENT_SECRET`) for **GitHub Actions Secrets**.
3. Under **Scopes**, add scopes for reading cloud recording files and moving recordings to Trash.
4. Under **Feature → Event Subscriptions**, enable subscriptions, subscribe to `recording.completed`, and copy the **Secret Token** for Cloudflare Worker secret `ZOOM_WEBHOOK_SECRET_TOKEN`.
5. Activate the app. After deploying the Worker (step 5), set Zoom's Event notification endpoint URL to `https://<your-worker>.workers.dev/webhooks/zoom` and click **Validate**.

### 4. GitHub Fine-Grained PAT & Repository Secrets
1. Create a fine-grained PAT (**Settings → Developer settings → Personal access tokens → Fine-grained tokens**) scoped to this private repository with **Contents: Read and write** (and **Metadata: Read-only**).
2. Generate a random `WORKER_INTERNAL_TOKEN` in PowerShell:
   ```powershell
   [Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
   ```
3. Add repository **Secrets** under *Settings → Secrets and variables → Actions*:
   - `WORKER_BASE_URL` (e.g. `https://<your-worker>.workers.dev`)
   - `WORKER_INTERNAL_TOKEN`
   - `ZOOM_ACCOUNT_ID`
   - `ZOOM_CLIENT_ID`
   - `ZOOM_CLIENT_SECRET`
   - `GOOGLE_CLIENT_ID`
   - `GOOGLE_CLIENT_SECRET`
   - `GOOGLE_REFRESH_TOKEN`
   - `TELEGRAM_BOT_TOKEN` *(optional)*
   - `TELEGRAM_CHAT_ID` *(optional)*

### 5. Cloudflare Worker & D1 Deployment
```powershell
cd worker
npx wrangler login
npx wrangler d1 create zoom-classroom-db
```
Update [`worker/wrangler.jsonc`](worker/wrangler.jsonc) with:
- `database_id` returned by `wrangler d1 create`
- `GITHUB_OWNER` and `GITHUB_REPO` under `"vars"`

Then apply remote D1 migrations, set Worker secrets, and deploy:
```powershell
npm run db:migrate:remote
npx wrangler secret put ZOOM_WEBHOOK_SECRET_TOKEN
npx wrangler secret put GITHUB_PAT
npx wrangler secret put WORKER_INTERNAL_TOKEN
npx wrangler secret put TELEGRAM_BOT_TOKEN   # optional
npx wrangler secret put TELEGRAM_CHAT_ID     # optional
npm run deploy
```

### 6. Configure Course Mappings & Run End-to-End Test
1. Edit [`mappings.json`](mappings.json) with real `zoom_meeting_id` and `classroom_course_id` entries (`"is_active": true`) and commit to the default branch.
2. Start a short (10–15 second) Zoom cloud recording for a mapped meeting and end it.
3. Confirm:
   - GitHub Actions workflow **Archive Zoom Recording to Classroom** runs and succeeds.
   - The MP4 appears in Google Drive and as a published material under the course's `Recordings` topic in Google Classroom.
   - The original Zoom cloud recording is moved to Zoom Trash.
4. To manually retry or re-run any D1 job ID, go to **Actions → Archive Zoom Recording to Classroom → Run workflow** and enter the `job_id`.
