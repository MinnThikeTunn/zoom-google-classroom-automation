# Zoom to Google Classroom Automation

Automates archiving completed Zoom class recordings and publishing them to the corresponding Google Classroom courses.

## Language

**Classroom Course**:
A destination Google Classroom where teachers publish learning materials for enrolled students.
_Avoid_: Class, room, destination

**Meeting Series**:
A recurring Zoom class schedule that maps to a single Classroom Course.
_Avoid_: Meeting, class link, room ID

**Session Occurrence**:
A single completed class session within a Meeting Series, treated as an independent unit for archiving and deduplication.
_Avoid_: Meeting, class, recording event

**Course Mapping**:
The configured link between a Meeting Series and its destination Classroom Course, including optional overrides for the Drive folder name and Classroom Topic name.
_Avoid_: Route, rule, binding, link

**Topic**:
The named section inside a Classroom Course (defaulting to `"Recordings"`) that groups Classroom Publications together.
_Avoid_: Category, folder, tag

**Webhook Event**:
An incoming signed notification delivered by Zoom (such as `recording.completed`) that is persisted for audit and replay inspection before creating an Archive Job.
_Avoid_: Callback, ping, hook

**Zoom Trash**:
Zoom's 30-day soft-delete area where a Session Occurrence's original cloud recording is moved after verified archiving and publication, freeing Zoom cloud storage while preserving a recovery window.
_Avoid_: Delete, purge, bin

**Publisher Account**:
The single dedicated Google Workspace co-teacher account that owns uploaded Recording Assets in Google Drive and creates Classroom Publications across all target courses.
_Avoid_: Admin account, bot account, teacher token

**Recording Asset**:
The archived MP4 video file of a Session Occurrence stored in Google Drive for durable student playback.
_Avoid_: Raw recording, Zoom link, direct upload

**Classroom Publication**:
A published Classwork Material inside a Classroom Course that attaches a Recording Asset for students to view.
_Avoid_: Direct post, announcement, assignment, post

**Archive Job**:
A single end-to-end run that downloads a Session Occurrence's MP4 recording(s) from Zoom, uploads them to Google Drive, publishes the Classroom Publication, and moves the Zoom source recording to Trash.
_Avoid_: Webhook event, workflow run, background task
