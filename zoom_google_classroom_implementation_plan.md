# Zoom Recording → Google Drive → Google Classroom Automation

## Implementation Plan ($0-Forever Serverless Architecture)

**Project goal:** Automatically archive completed Zoom cloud recordings to Google Drive and publish them to the designated Google Classroom courses — reliably, idempotently, and at **$0/month** with no credit card required.

**Architecture:** Zoom Webhook (`recording.completed`) → **Cloudflare Worker** + **Cloudflare D1** → **GitHub Actions** (`repository_dispatch`) → **Google Drive API v3** + **Google Classroom API v1** → **Zoom Trash** cleanup + **Telegram** alerts.

**Canonical domain docs:**
- Glossary: [CONTEXT.md](file:///D:/automation/CONTEXT.md)
- ADR 0001 (Drive archiving + Zoom Trash): [0001-archive-to-google-drive-and-trash-zoom.md](file:///D:/automation/docs/adr/0001-archive-to-google-drive-and-trash-zoom.md)
- ADR 0002 ($0 serverless stack): [0002-cloudflare-worker-d1-and-github-actions-serverless.md](file:///D:/automation/docs/adr/0002-cloudflare-worker-d1-and-github-actions-serverless.md)

---

## 1. Scope & Expected Behavior

### End-to-End Workflow

1. A host runs a recurring Zoom class (**Meeting Series**) and records to the Zoom cloud.
2. When Zoom finishes processing a **Session Occurrence**, Zoom sends a `recording.completed` webhook to the **Cloudflare Worker**.
3. The Worker verifies the `x-zm-signature` HMAC-SHA256 header and ±300s timestamp window (and handles Zoom's `endpoint.url_validation` CRC challenge), logs the event, deduplicates by `meeting_uuid` in **Cloudflare D1**, and creates an **Archive Job**.
4. The Worker immediately dispatches the private **GitHub Actions** runner via `repository_dispatch` (`zoom-recording-completed`) and returns HTTP `200` to Zoom quickly.
5. The Python runner fetches its **Archive Job** state from the Worker, resolves the `meeting_id` against `mappings.json` (**Course Mapping**), and stops safely if unmapped (`ignored` + Telegram alert; **never** trashes unmapped recordings).
6. Using Zoom **Server-to-Server OAuth**, the runner fetches fresh recording metadata, selects the **one best MP4 view per time segment**, and streams each file to temporary runner disk.
7. Using the **Publisher Account** Workspace Internal OAuth refresh token, the runner resumable-uploads each MP4 (**Recording Asset**) to Google Drive under `Zoom Recordings/{drive_folder_name or course_title}/` and checkpoints `drive_file_ids_json` in D1 after every segment.
8. The runner ensures a `"Recordings"` topic exists (`topicId`) in the **Classroom Course** and publishes a **Classroom Publication** (`courses.courseWorkMaterials.create`, `state: "PUBLISHED"`, `shareMode: "VIEW"`).
9. Only after Drive upload and Classroom publication succeed, the runner moves the original Zoom cloud recording to **Zoom Trash** (`?action=trash`, 30-day safety net) and marks the **Archive Job** `published` (`zoom_trashed = 1`). If Classroom publication succeeds but moving to Zoom Trash fails, the runner emits a Telegram warning and still marks `published` with `zoom_trashed = 0` so retries never create duplicate Classroom posts.
10. A single free Cloudflare **Cron Trigger** (`*/30 * * * *`) recovers up to 20 `retry` or stale `queued`/`dispatched`/`processing`/`drive_uploaded` jobs per run (stale cutoff configured by `STALE_MINUTES`, default `60`; max attempts configured by `MAX_ATTEMPTS`, default `3`). Worker dispatch failures retry after 30 minutes; runner failures retry after 15 minutes; permanent failures send a **Telegram** alert.

### Out of Scope for v1

- AI summaries or transcripts.
- Video transcoding or editing.
- Multiple Google Workspace tenants or multiple separate Zoom accounts.
- Admin web dashboard (`mappings.json` in the private repo is the source of truth).
- Archiving audio-only (`.m4a`), chat (`.txt`), or transcript (`.vtt`) files.

---

## 2. Why This Architecture Exists (and Why the Original Plan Changed)

| Area | Original Plan | Updated $0-Forever Architecture |
|---|---|---|
| **Delivery** | Post Zoom playback link directly | Archive MP4 **Recording Asset** to Google Drive and attach via `driveFile` (`shareMode: "VIEW"`) |
| **Zoom 10 GB cap** | Manual cleanup (breaks posted links) | Auto-move to Zoom Trash immediately after verified Classroom publication |
| **Webhook receiver** | FastAPI on free host (sleeps, times out) | Cloudflare Worker (always warm, 100k req/day free) |
| **Queue / state** | Supabase Free (pauses after 7 days idle) | Cloudflare D1 SQLite (never pauses) |
| **Heavy video worker** | Separate persistent Python worker | GitHub Actions private runner (`repository_dispatch`, 2,000 free Linux min/mo; ~60–75 min/mo used) |
| **Zoom auth** | General Marketplace OAuth + token DB | Server-to-Server OAuth (no browser flow, no refresh tokens) |
| **Google auth** | Per-teacher OAuth tokens in DB | Single Workspace **Publisher Account** Internal OAuth refresh token in GitHub Secrets |
| **Mappings** | `/admin/mappings` REST API | `mappings.json` in the private GitHub repository |

---

## 3. Architecture Diagram

```text
Zoom Cloud Recording completes (recording.completed)
        |
        v
Cloudflare Worker (always warm, 100k req/day free)
  - Verify x-zm-signature (HMAC-SHA256 on v0:ts:rawBody) + +-300s replay check
  - Handle endpoint.url_validation CRC (HMAC-SHA256 on plainToken only)
  - Persist webhook_events & deduplicate archive_jobs by meeting_uuid in D1
  - Dispatch GitHub Actions (repository_dispatch: zoom-recording-completed)
  - Cron Trigger (*/30 * * * *): recover retry/stale jobs up to 3 attempts
        |
        v
GitHub Actions Private Runner (Python 3.11, ~60-75 min/mo of 2,000 free)
  - GET/PATCH checkpoint state via Worker /internal/jobs/:id (Bearer token)
  - Look up Meeting Series (meeting_id) in mappings.json
    * If unmapped -> mark ignored, Telegram alert, NEVER trash in Zoom
  - Zoom S2S OAuth -> GET /v2/meetings/{double_encoded_uuid}/recordings
  - Pick 1 best MP4 view per (recording_start, recording_end) segment
  - Stream download -> Google Drive resumable upload (10 MB chunks)
  - Checkpoint drive_file_ids_json after EACH uploaded segment
  - Ensure "Recordings" topic (topicId) -> Classroom courseWorkMaterials.create
    * Title: "{course_title} — {YYYY-MM-DD}", state: PUBLISHED, shareMode: VIEW
  - DELETE /v2/meetings/{double_encoded_uuid}/recordings?action=trash
  - Mark Archive Job published (zoom_trashed = 1; or 0 + Telegram warning if Trash fails)
        |
        v
Google Classroom students watch durable Drive videos with auto-granted read access
```

---

## 4. Verified API Contracts & Critical Pitfalls

### 4.1 Zoom Webhooks & REST API
- **Signature verification (`x-zm-signature`):** `v0:` + `x-zm-request-timestamp` + `:` + raw unparsed body, signed with HMAC-SHA256 using `ZOOM_WEBHOOK_SECRET_TOKEN`. Compare with constant-time comparison. Reject timestamps outside ±300 seconds.
- **URL validation (`endpoint.url_validation`):** Sent during setup and periodically every 72 hours. Compute `encryptedToken = hex(HMAC-SHA256(secret, payload.plainToken))` — hash **only** `plainToken`, **not** `v0:ts:body`.
- **Meeting UUID double-URL-encoding:** If `meeting_uuid` starts with `/` or contains `//`, double URL-encode it (`quote(quote(uuid, safe=""), safe="")`); otherwise single URL-encode it. Apply to both `GET` and `DELETE` recording endpoints.
- **MP4 View Priority (1 best view per time segment):**
  1. `shared_screen_with_speaker_view`
  2. `shared_screen_with_speaker_view(CC)`
  3. `shared_screen_with_gallery_view`
  4. `active_speaker`
  5. `speaker_view`
  6. `shared_screen`
  7. `gallery_view`
  8. Any remaining completed `MP4`
- **Trash rule:** Call `DELETE /v2/meetings/{encoded_uuid}/recordings?action=trash` **only** after Drive upload and Classroom publication succeed.

### 4.2 GitHub `repository_dispatch`
- Endpoint: `POST https://api.github.com/repos/{owner}/{repo}/dispatches`
- Headers: `Accept: application/vnd.github+json`, `Authorization: Bearer {GITHUB_PAT}`, `X-GitHub-Api-Version: 2022-11-28`, `User-Agent: zoom-classroom-worker`.
- Fine-grained PAT: `Contents: Read and write` (plus auto `Metadata: Read-only`) on the target repository.
- Keep `client_payload` to ≤ 10 top-level properties (we send 6).
- **Do not** add `on: schedule` to `.github/workflows/archive-recording.yml` so GitHub never auto-disables the workflow after 60 days without commits. The workflow accepts only `repository_dispatch` (`zoom-recording-completed`) and manual `workflow_dispatch` (`job_id` input).
- **Workflow guardrails:** `concurrency` group `archive-${job_id}` (`cancel-in-progress: false`), `timeout-minutes: 120`, and `permissions: contents: read`.

### 4.4 `mappings.json` Schema
Each entry inside `"courses": [...]` defines one **Course Mapping**:
- `zoom_meeting_id` (string, required) — Zoom **Meeting Series** ID
- `classroom_course_id` (string, required) — destination Google Classroom course ID
- `course_title` (string, required) — display name used in Classroom Publication titles
- `drive_folder_name` (string, optional) — overrides `course_title` for the Drive folder name
- `topic_name` (string, optional, default `"Recordings"`) — Classroom Topic name
- `is_active` (boolean, default `true`) — inactive entries are skipped like unmapped meetings

### 4.3 Google Drive API v3 & Classroom API v1
- **OAuth scopes (Publisher Account, Workspace Internal OAuth):**
  - `https://www.googleapis.com/auth/drive.file`
  - `https://www.googleapis.com/auth/classroom.courseworkmaterials`
  - `https://www.googleapis.com/auth/classroom.topics`
  - `https://www.googleapis.com/auth/classroom.courses.readonly`
- **Drive resumable upload:** Chunk size must be a multiple of 256 KB (262,144 bytes). We use **10 MB** (`10 * 1024 * 1024`) with exponential backoff on transient `429`/`5xx` errors.
- **Classroom Topic ID pitfall:** `courses.topics.list` and `courses.topics.create` use **`topicId`** (not `id`).
- **Auto permissions:** Attaching a Drive file in `courseWorkMaterials.create` with `shareMode: "VIEW"` automatically grants enrolled students read-only access, provided the **Publisher Account** owns the file.

---

## 5. Data Model (Cloudflare D1 SQLite)

Schema lives in [0001_initial.sql](file:///D:/automation/worker/migrations/0001_initial.sql).

### `webhook_events`
Stores verified incoming Zoom events for audit and replay inspection.
- `id` (TEXT PK), `event_key` (TEXT UNIQUE), `event_type`, `meeting_id`, `meeting_uuid`, `payload_json`, `received_at`.

### `archive_jobs`
Tracks every **Session Occurrence** through its lifecycle.
- `id` (TEXT PK)
- `meeting_id` (TEXT) — **Meeting Series** ID
- `meeting_uuid` (TEXT UNIQUE) — **Session Occurrence** deduplication key
- `meeting_topic`, `start_time`, `classroom_course_id`
- `status` (`queued` | `dispatched` | `processing` | `drive_uploaded` | `published` | `retry` | `ignored` | `failed`)
- `attempt_count` (INTEGER), `next_attempt_at` (TEXT)
- `drive_file_ids_json` (TEXT JSON map of `{ zoom_file_id: { drive_file_id, name } }`) — crash-safe checkpoint
- `classroom_material_id` (TEXT)
- `zoom_trashed` (INTEGER 0/1)
- `last_error` (TEXT), `created_at` (TEXT), `updated_at` (TEXT)

---

## 6. Worker Endpoints & Cron Recovery

| Trigger / Route | Auth | Purpose |
|---|---|---|
| `GET /health` | Public | Liveness check |
| `POST /webhooks/zoom` | Zoom HMAC-SHA256 | CRC validation, dedup in D1, dispatch GHA |
| `GET /internal/jobs/:id` | Bearer `WORKER_INTERNAL_TOKEN` | Runner reads job + checkpoint state |
| `PATCH /internal/jobs/:id` | Bearer `WORKER_INTERNAL_TOKEN` | Runner saves checkpoints and final status |
| Cron `*/30 * * * *` | Cloudflare internal | Re-dispatches up to `LIMIT 20` `retry`/stale jobs (`> STALE_MINUTES`, default 60m) if `< MAX_ATTEMPTS` (default 3), else marks `failed` + alerts Telegram |

---

## 7. $0-Forever Quota Budget

Assuming **3 classes/week × 2–3 hours** (~12–15 sessions/month, ~1–2 GB per session):

| Resource | Free Tier Allowance | Estimated Monthly Usage | Status |
|---|---|---|---|
| Cloudflare Workers | 100,000 req/day, never sleeps | ~100–200 req/mo + cron | < 1% |
| Cloudflare Cron Triggers | 5 per account | 1 (`*/30 * * * *`) | 20% |
| Cloudflare D1 | 5 GB storage, 5M reads/day, never pauses | < 10 MB | < 1% |
| GitHub Actions (private repo) | 2,000 Linux min/mo, 6h max job | ~12–15 runs × ~5 min ≈ 60–75 min | ~3–4% |
| Zoom Pro Cloud Storage | 10 GB per license | Rolling 1–2 sessions (auto-trashed after publish) | Safe |
| Telegram Bot API | Free | Failure / unmapped alerts only | 0% cost |

---

## 8. Security Checklist

- All credentials live exclusively in Cloudflare Worker Secrets and GitHub Actions Secrets (never committed).
- Zoom webhook signatures verified over raw bytes with constant-time comparison and ±300s replay protection.
- Internal Worker routes protected with `Authorization: Bearer {WORKER_INTERNAL_TOKEN}` using constant-time comparison.
- Untrusted webhook fields are passed to the Python runner via environment variables, never interpolated directly into shell commands.
- Sensitive tokens, passcodes, and download URLs are never logged or sent in Telegram alerts.
- Zoom recordings are never trashed if mapping is missing, upload fails, or Classroom publication fails.

---

## 9. Repository Layout

```text
D:\automation\
├── CONTEXT.md
├── docs/adr/
│   ├── 0001-archive-to-google-drive-and-trash-zoom.md
│   └── 0002-cloudflare-worker-d1-and-github-actions-serverless.md
├── mappings.json
├── README.md
├── .gitignore
├── .github/workflows/archive-recording.yml
├── worker/
│   ├── package.json
│   ├── package-lock.json
│   ├── tsconfig.json
│   ├── vitest.config.ts
│   ├── wrangler.jsonc
│   ├── migrations/0001_initial.sql
│   ├── src/
│   │   ├── index.ts
│   │   ├── env.ts
│   │   ├── auth.ts
│   │   ├── zoom.ts
│   │   ├── github.ts
│   │   ├── telegram.ts
│   │   └── jobs.ts
│   └── test/
│       ├── zoom.test.ts
│       └── worker.test.ts
└── runner/
    ├── pyproject.toml
    ├── requirements.txt
    ├── .env.example
    ├── src/zoom_classroom/
    │   ├── __init__.py
    │   ├── models.py
    │   ├── config.py
    │   ├── zoom_client.py
    │   ├── drive_client.py
    │   ├── classroom_client.py
    │   ├── worker_client.py
    │   ├── telegram_client.py
    │   ├── archive_service.py
    │   └── cli.py
    ├── scripts/
    │   ├── google_oauth_setup.py
    │   └── list_classroom_courses.py
    └── tests/
        ├── test_zoom_client.py
        ├── test_classroom_client.py
        └── test_archive_service.py
```

---

## 10. Hard Client Prerequisites Before Live Launch

1. Confirm destination **Classroom Courses** live on **Google Workspace** (not personal `@gmail.com`, which has 7-day unverified OAuth token expiry and 15 GB Drive storage).
2. Confirm the dedicated **Publisher Account** is added as a co-teacher in every target **Classroom Course** and has sufficient Workspace Drive quota.
3. Confirm Zoom Pro cloud recording is enabled and the account can create a **Server-to-Server OAuth** app with `cloud_recording:read:list_recording_files:admin` and `cloud_recording:write:meeting_recording:admin` (or equivalent current Zoom granular scopes).

---

## 11. End-to-End Acceptance Test Checklist

1. Configure one test **Course Mapping** in `mappings.json` (`is_active: true`).
2. Record a short test Zoom cloud meeting and end it.
3. Confirm Worker validates signature, inserts one row in `archive_jobs`, and dispatches GitHub Actions.
4. Confirm runner uploads MP4 to `Zoom Recordings/{course_title}/` and writes `drive_file_ids_json` checkpoint.
5. Confirm exactly one **Classroom Publication** appears under the `"Recordings"` topic, `PUBLISHED`.
6. Sign in as a test student and verify the video plays with no Drive permission prompt.
7. Confirm the original Zoom recording is moved to **Zoom Trash**.
8. Replay the same webhook payload and confirm HTTP `200` with zero duplicate Drive uploads or Classroom posts.
9. Send a webhook for an unmapped meeting ID and confirm status `ignored`, Telegram alert received, and Zoom recording untouched.
