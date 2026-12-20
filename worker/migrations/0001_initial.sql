CREATE TABLE IF NOT EXISTS webhook_events (
  id TEXT PRIMARY KEY,
  event_key TEXT NOT NULL UNIQUE,
  event_type TEXT NOT NULL,
  meeting_id TEXT,
  meeting_uuid TEXT,
  payload_json TEXT NOT NULL,
  received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archive_jobs (
  id TEXT PRIMARY KEY,
  meeting_id TEXT NOT NULL,
  meeting_uuid TEXT NOT NULL UNIQUE,
  meeting_topic TEXT,
  start_time TEXT,
  classroom_course_id TEXT,
  status TEXT NOT NULL DEFAULT 'queued',
  attempt_count INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT,
  drive_file_ids_json TEXT NOT NULL DEFAULT '{}',
  classroom_material_id TEXT,
  zoom_trashed INTEGER NOT NULL DEFAULT 0,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_archive_jobs_status_next_attempt
  ON archive_jobs (status, next_attempt_at);

CREATE INDEX IF NOT EXISTS idx_archive_jobs_status_updated
  ON archive_jobs (status, updated_at);
