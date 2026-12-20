---
status: accepted
---

# Run on $0-forever serverless (Cloudflare Worker + D1 + GitHub Actions) instead of FastAPI + Supabase

The initial plan's FastAPI + separate worker + Supabase Free stack cannot run reliably for $0: free web hosts sleep (failing Zoom's webhook timeout), free persistent workers are unavailable, and Supabase Free pauses after 7 days of inactivity. Instead, a Cloudflare Worker (never sleeps) handles Zoom webhook validation, signature verification, and deduplication in Cloudflare D1 (never pauses), then dispatches a private GitHub Actions workflow (`repository_dispatch`) to stream/transfer 1–2 GB MP4 files to Google Drive and publish to Classroom.

## Considered Options

- **FastAPI + Worker + Supabase Free:** Breaks on sleeping dynos and Supabase's 7-day inactivity pause.
- **GitHub Actions cron polling only:** Simpler (single platform), but adds multi-hour delay and risks GitHub's 60-day schedule auto-disable during long breaks.
- **Oracle Cloud Always Free VM:** Supports FastAPI + Postgres for $0, but requires a credit card, Linux server maintenance, and risks idle-account reclamation.

## Consequences

- Monthly compute (~12–15 runs × ~5 min ≈ 60–75 min/month) uses under 4% of GitHub Actions' 2,000 free private-repo Linux minutes with no credit card required.
- Because the transfer workflow is triggered only via `repository_dispatch` and manual `workflow_dispatch` (no `on: schedule`), it is not subject to GitHub's 60-day scheduled-workflow auto-disable.
- A single free Cloudflare Cron Trigger (`*/30 * * * *`) recovers `retry` and stale jobs up to `MAX_ATTEMPTS` without using a GitHub Actions schedule.
- Worker and GitHub Actions share a strict checkpoint contract in D1 so retries never upload duplicate multi-GB videos to Drive or create duplicate Classroom Publications.
