export type ArchiveJobStatus =
  | "queued"
  | "dispatched"
  | "processing"
  | "drive_uploaded"
  | "published"
  | "retry"
  | "ignored"
  | "failed";

export const ALLOWED_JOB_STATUSES: ReadonlySet<string> = new Set<ArchiveJobStatus>([
  "queued",
  "dispatched",
  "processing",
  "drive_uploaded",
  "published",
  "retry",
  "ignored",
  "failed",
]);

export interface ArchiveJobRow {
  id: string;
  meeting_id: string;
  meeting_uuid: string;
  meeting_topic: string | null;
  start_time: string | null;
  classroom_course_id: string | null;
  status: ArchiveJobStatus;
  attempt_count: number;
  next_attempt_at: string | null;
  drive_file_ids_json: string;
  classroom_material_id: string | null;
  zoom_trashed: number;
  last_error: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobUpdateInput {
  status?: ArchiveJobStatus;
  classroom_course_id?: string | null;
  next_attempt_at?: string | null;
  drive_file_ids_json?: string;
  classroom_material_id?: string | null;
  zoom_trashed?: number;
  last_error?: string | null;
}

export async function recordWebhookEvent(
  db: D1Database,
  params: {
    eventKey: string;
    eventType: string;
    meetingId: string | null;
    meetingUuid: string | null;
    payloadJson: string;
    nowIso: string;
  },
): Promise<{ inserted: boolean; id: string }> {
  const id = crypto.randomUUID();
  const result = await db
    .prepare(
      `INSERT OR IGNORE INTO webhook_events
         (id, event_key, event_type, meeting_id, meeting_uuid, payload_json, received_at)
       VALUES (?, ?, ?, ?, ?, ?, ?)`,
    )
    .bind(
      id,
      params.eventKey,
      params.eventType,
      params.meetingId,
      params.meetingUuid,
      params.payloadJson,
      params.nowIso,
    )
    .run();

  return { inserted: (result.meta?.changes ?? 0) > 0, id };
}

export async function getJobById(db: D1Database, jobId: string): Promise<ArchiveJobRow | null> {
  return db
    .prepare("SELECT * FROM archive_jobs WHERE id = ?")
    .bind(jobId)
    .first<ArchiveJobRow>();
}

export async function getJobByMeetingUuid(
  db: D1Database,
  meetingUuid: string,
): Promise<ArchiveJobRow | null> {
  return db
    .prepare("SELECT * FROM archive_jobs WHERE meeting_uuid = ?")
    .bind(meetingUuid)
    .first<ArchiveJobRow>();
}

export async function upsertArchiveJob(
  db: D1Database,
  params: {
    meetingId: string;
    meetingUuid: string;
    meetingTopic: string | null;
    startTime: string | null;
    nowIso: string;
  },
): Promise<{ job: ArchiveJobRow; shouldDispatch: boolean }> {
  const newId = crypto.randomUUID();
  const insertResult = await db
    .prepare(
      `INSERT OR IGNORE INTO archive_jobs
         (id, meeting_id, meeting_uuid, meeting_topic, start_time, status, attempt_count, drive_file_ids_json, zoom_trashed, created_at, updated_at)
       VALUES (?, ?, ?, ?, ?, 'queued', 0, '{}', 0, ?, ?)`,
    )
    .bind(
      newId,
      params.meetingId,
      params.meetingUuid,
      params.meetingTopic,
      params.startTime,
      params.nowIso,
      params.nowIso,
    )
    .run();

  const job = await getJobByMeetingUuid(db, params.meetingUuid);
  if (!job) {
    throw new Error(`Failed to load archive job for meeting_uuid=${params.meetingUuid}`);
  }

  const created = (insertResult.meta?.changes ?? 0) > 0;
  return { job, shouldDispatch: created };
}

export async function markJobDispatched(
  db: D1Database,
  jobId: string,
  attemptCount: number,
  nowIso: string,
): Promise<void> {
  await db
    .prepare(
      `UPDATE archive_jobs
       SET status = 'dispatched',
           attempt_count = ?,
           next_attempt_at = NULL,
           updated_at = ?
       WHERE id = ?`,
    )
    .bind(attemptCount, nowIso, jobId)
    .run();
}

export async function markJobRetry(
  db: D1Database,
  jobId: string,
  errorMessage: string,
  nextAttemptAtIso: string,
  nowIso: string,
): Promise<void> {
  await db
    .prepare(
      `UPDATE archive_jobs
       SET status = 'retry',
           next_attempt_at = ?,
           last_error = ?,
           updated_at = ?
       WHERE id = ?`,
    )
    .bind(nextAttemptAtIso, errorMessage.slice(0, 1000), nowIso, jobId)
    .run();
}

export async function markJobFailedPermanent(
  db: D1Database,
  jobId: string,
  errorMessage: string,
  nowIso: string,
): Promise<void> {
  await db
    .prepare(
      `UPDATE archive_jobs
       SET status = 'failed',
           next_attempt_at = NULL,
           last_error = ?,
           updated_at = ?
       WHERE id = ?`,
    )
    .bind(errorMessage.slice(0, 1000), nowIso, jobId)
    .run();
}

export async function updateJob(
  db: D1Database,
  jobId: string,
  updates: JobUpdateInput,
  nowIso: string,
): Promise<ArchiveJobRow | null> {
  const assignments: string[] = [];
  const values: unknown[] = [];

  if (updates.status !== undefined) {
    assignments.push("status = ?");
    values.push(updates.status);
  }
  if (updates.classroom_course_id !== undefined) {
    assignments.push("classroom_course_id = ?");
    values.push(updates.classroom_course_id);
  }
  if (updates.next_attempt_at !== undefined) {
    assignments.push("next_attempt_at = ?");
    values.push(updates.next_attempt_at);
  }
  if (updates.drive_file_ids_json !== undefined) {
    assignments.push("drive_file_ids_json = ?");
    values.push(updates.drive_file_ids_json);
  }
  if (updates.classroom_material_id !== undefined) {
    assignments.push("classroom_material_id = ?");
    values.push(updates.classroom_material_id);
  }
  if (updates.zoom_trashed !== undefined) {
    assignments.push("zoom_trashed = ?");
    values.push(updates.zoom_trashed ? 1 : 0);
  }
  if (updates.last_error !== undefined) {
    assignments.push("last_error = ?");
    values.push(updates.last_error === null ? null : updates.last_error.slice(0, 1000));
  }

  assignments.push("updated_at = ?");
  values.push(nowIso);
  values.push(jobId);

  const result = await db
    .prepare(`UPDATE archive_jobs SET ${assignments.join(", ")} WHERE id = ?`)
    .bind(...values)
    .run();

  if ((result.meta?.changes ?? 0) === 0) {
    return null;
  }
  return getJobById(db, jobId);
}

export async function findRecoverableJobs(
  db: D1Database,
  nowIso: string,
  staleCutoffIso: string,
): Promise<ArchiveJobRow[]> {
  const { results } = await db
    .prepare(
      `SELECT * FROM archive_jobs
       WHERE (status = 'retry' AND (next_attempt_at IS NULL OR next_attempt_at <= ?))
          OR (status IN ('queued', 'dispatched', 'processing', 'drive_uploaded') AND updated_at <= ?)
       ORDER BY updated_at ASC
       LIMIT 20`,
    )
    .bind(nowIso, staleCutoffIso)
    .all<ArchiveJobRow>();

  return results ?? [];
}
