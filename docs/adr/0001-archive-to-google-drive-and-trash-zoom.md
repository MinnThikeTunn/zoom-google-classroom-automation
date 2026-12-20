---
status: accepted
---

# Archive recordings to Google Drive and move Zoom originals to Trash

At 3 classes/week of 2–3 hours each (~3–5 GB/week), Zoom Pro's 10 GB cloud recording cap fills in 2–3 weeks, after which Zoom blocks new recordings and deleting old ones breaks posted Zoom links. We archive MP4 videos to Google Drive under the Publisher Account, attach them via Classroom API (`shareMode: VIEW` so Classroom automatically grants enrolled students read-only access), and move the original Zoom cloud recording to Zoom Trash immediately after verified publication.

## Considered Options

- **Post Zoom cloud links directly (`link` material):** No Drive transfer needed, but Zoom's 10 GB limit forces manual deletion that leaves students with broken 404 links.
- **Archive to Drive and leave Zoom originals intact:** Still hits Zoom's 10 GB wall in 2–3 weeks without manual cleanup.

## Consequences

- Multi-GB video transfers (1–2 GB per session) cannot run inside constrained edge functions; heavy transfer must run on a runner with sufficient disk, memory, and runtime.
- Moving originals to Zoom Trash frees Zoom quota immediately while retaining Zoom's 30-day Trash window as a safety net.
- Only verified, mapped, and published recordings may ever be trashed; unmapped or failed sessions must remain untouched in Zoom.
- If Classroom publication succeeds but moving the Zoom original to Trash fails, the Archive Job is still marked `published` with `zoom_trashed = 0` and a Telegram warning is sent — preventing duplicate Classroom posts on retry (manual Zoom Trash cleanup may be needed in that rare case).
