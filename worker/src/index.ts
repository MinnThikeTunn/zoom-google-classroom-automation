import { isAuthorizedInternal } from "./auth";
import { getMaxAttempts, getStaleMinutes, type Env } from "./env";
import { dispatchArchiveWorkflow } from "./github";
import {
  ALLOWED_JOB_STATUSES,
  findRecoverableJobs,
  getJobById,
  markJobDispatched,
  markJobFailedPermanent,
  markJobRetry,
  recordWebhookEvent,
  updateJob,
  upsertArchiveJob,
  type ArchiveJobStatus,
  type JobUpdateInput,
} from "./jobs";
import { sendTelegramAlert } from "./telegram";
import { createZoomValidationResponse, verifyZoomWebhookSignature } from "./zoom";

interface ZoomWebhookBody {
  event?: string;
  event_ts?: number;
  payload?: {
    plainToken?: string;
    object?: {
      id?: string | number;
      uuid?: string;
      topic?: string;
      start_time?: string;
    };
  };
}

function jsonResponse(body: unknown, status: number = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function handleZoomWebhook(request: Request, env: Env): Promise<Response> {
  const rawBody = await request.text();
  const timestamp = request.headers.get("x-zm-request-timestamp");
  const signature = request.headers.get("x-zm-signature");

  const valid = await verifyZoomWebhookSignature(
    rawBody,
    timestamp,
    signature,
    env.ZOOM_WEBHOOK_SECRET_TOKEN,
  );
  if (!valid) {
    return jsonResponse({ error: "Invalid Zoom webhook signature" }, 401);
  }

  let body: ZoomWebhookBody;
  try {
    body = JSON.parse(rawBody) as ZoomWebhookBody;
  } catch {
    return jsonResponse({ error: "Invalid JSON payload" }, 400);
  }

  const eventType = body.event ?? "";

  if (eventType === "endpoint.url_validation") {
    const plainToken = body.payload?.plainToken;
    if (!plainToken) {
      return jsonResponse({ error: "Missing plainToken" }, 400);
    }
    const challenge = await createZoomValidationResponse(
      plainToken,
      env.ZOOM_WEBHOOK_SECRET_TOKEN,
    );
    return jsonResponse(challenge, 200);
  }

  const meetingObj = body.payload?.object;
  const meetingId = meetingObj?.id !== undefined ? String(meetingObj.id) : null;
  const meetingUuid = meetingObj?.uuid ? String(meetingObj.uuid) : null;
  const meetingTopic = meetingObj?.topic ? String(meetingObj.topic) : null;
  const startTime = meetingObj?.start_time ? String(meetingObj.start_time) : null;
  const nowIso = new Date().toISOString();

  const eventKey = `${eventType}:${meetingUuid ?? "none"}:${body.event_ts ?? nowIso}`;
  await recordWebhookEvent(env.DB, {
    eventKey,
    eventType,
    meetingId,
    meetingUuid,
    payloadJson: rawBody,
    nowIso,
  });

  if (eventType !== "recording.completed") {
    return jsonResponse({ status: "ignored", reason: "unsupported_event_type" }, 200);
  }

  if (!meetingId || !meetingUuid) {
    return jsonResponse({ error: "Missing meeting id or uuid" }, 400);
  }

  const { job, shouldDispatch } = await upsertArchiveJob(env.DB, {
    meetingId,
    meetingUuid,
    meetingTopic,
    startTime,
    nowIso,
  });

  if (!shouldDispatch) {
    return jsonResponse({ status: "duplicate", job_id: job.id, job_status: job.status }, 200);
  }

  const nextAttempt = job.attempt_count + 1;
  try {
    await dispatchArchiveWorkflow(env, {
      job_id: job.id,
      meeting_id: job.meeting_id,
      meeting_uuid: job.meeting_uuid,
      meeting_topic: job.meeting_topic,
      start_time: job.start_time,
      attempt: nextAttempt,
    });
    await markJobDispatched(env.DB, job.id, nextAttempt, new Date().toISOString());
    return jsonResponse({ status: "dispatched", job_id: job.id }, 200);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    const retryAt = new Date(Date.now() + 30 * 60 * 1000).toISOString();
    await markJobRetry(env.DB, job.id, message, retryAt, new Date().toISOString());
    await sendTelegramAlert(
      env,
      `Zoom→Classroom dispatch failed for job ${job.id} (meeting ${job.meeting_id}): ${message}`,
    );
    return jsonResponse({ status: "queued_for_retry", job_id: job.id }, 200);
  }
}

async function handleInternalJobRequest(
  request: Request,
  env: Env,
  jobId: string,
): Promise<Response> {
  if (!isAuthorizedInternal(request, env.WORKER_INTERNAL_TOKEN)) {
    return jsonResponse({ error: "Unauthorized" }, 401);
  }

  if (request.method === "GET") {
    const job = await getJobById(env.DB, jobId);
    if (!job) {
      return jsonResponse({ error: "Job not found" }, 404);
    }
    return jsonResponse(job, 200);
  }

  if (request.method === "PATCH") {
    let payload: Record<string, unknown>;
    try {
      payload = (await request.json()) as Record<string, unknown>;
    } catch {
      return jsonResponse({ error: "Invalid JSON body" }, 400);
    }

    const updates: JobUpdateInput = {};
    if (payload.status !== undefined) {
      if (typeof payload.status !== "string" || !ALLOWED_JOB_STATUSES.has(payload.status)) {
        return jsonResponse({ error: "Invalid job status" }, 400);
      }
      updates.status = payload.status as ArchiveJobStatus;
    }
    if (payload.classroom_course_id !== undefined) {
      updates.classroom_course_id =
        payload.classroom_course_id === null ? null : String(payload.classroom_course_id);
    }
    if (payload.next_attempt_at !== undefined) {
      updates.next_attempt_at =
        payload.next_attempt_at === null ? null : String(payload.next_attempt_at);
    }
    if (payload.drive_file_ids_json !== undefined) {
      if (typeof payload.drive_file_ids_json !== "string") {
        return jsonResponse({ error: "drive_file_ids_json must be a JSON string" }, 400);
      }
      updates.drive_file_ids_json = payload.drive_file_ids_json;
    }
    if (payload.classroom_material_id !== undefined) {
      updates.classroom_material_id =
        payload.classroom_material_id === null ? null : String(payload.classroom_material_id);
    }
    if (payload.zoom_trashed !== undefined) {
      updates.zoom_trashed = payload.zoom_trashed ? 1 : 0;
    }
    if (payload.last_error !== undefined) {
      updates.last_error = payload.last_error === null ? null : String(payload.last_error);
    }

    const updated = await updateJob(env.DB, jobId, updates, new Date().toISOString());
    if (!updated) {
      return jsonResponse({ error: "Job not found" }, 404);
    }
    return jsonResponse(updated, 200);
  }

  return jsonResponse({ error: "Method not allowed" }, 405);
}

export async function runScheduledRecovery(env: Env, nowMs: number = Date.now()): Promise<void> {
  const maxAttempts = getMaxAttempts(env);
  const staleMinutes = getStaleMinutes(env);
  const nowIso = new Date(nowMs).toISOString();
  const staleCutoffIso = new Date(nowMs - staleMinutes * 60 * 1000).toISOString();

  const jobs = await findRecoverableJobs(env.DB, nowIso, staleCutoffIso);

  for (const job of jobs) {
    if (job.attempt_count >= maxAttempts) {
      const reason =
        job.last_error ??
        `Exceeded max attempts (${maxAttempts}) while in status '${job.status}'`;
      await markJobFailedPermanent(env.DB, job.id, reason, nowIso);
      await sendTelegramAlert(
        env,
        `FAILED (permanent): Archive Job ${job.id} (meeting ${job.meeting_id}, "${job.meeting_topic ?? "Untitled"}") after ${job.attempt_count} attempts. Last error: ${reason}`,
      );
      continue;
    }

    const nextAttempt = job.attempt_count + 1;
    try {
      await dispatchArchiveWorkflow(env, {
        job_id: job.id,
        meeting_id: job.meeting_id,
        meeting_uuid: job.meeting_uuid,
        meeting_topic: job.meeting_topic,
        start_time: job.start_time,
        attempt: nextAttempt,
      });
      await markJobDispatched(env.DB, job.id, nextAttempt, new Date(nowMs).toISOString());
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      const retryAt = new Date(nowMs + 30 * 60 * 1000).toISOString();
      await markJobRetry(env.DB, job.id, message, retryAt, new Date(nowMs).toISOString());
    }
  }
}

export default {
  async fetch(request: Request, env: Env, _ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/health") {
      return jsonResponse({ ok: true, service: "zoom-classroom-worker" }, 200);
    }

    if (request.method === "POST" && url.pathname === "/webhooks/zoom") {
      return handleZoomWebhook(request, env);
    }

    const internalMatch = /^\/internal\/jobs\/([^/]+)$/.exec(url.pathname);
    if (internalMatch) {
      const jobId = decodeURIComponent(internalMatch[1]);
      return handleInternalJobRequest(request, env, jobId);
    }

    return jsonResponse({ error: "Not found" }, 404);
  },

  async scheduled(_controller: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    ctx.waitUntil(runScheduledRecovery(env));
  },
};
