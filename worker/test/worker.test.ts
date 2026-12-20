import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Env } from "../src/env";
import worker, { runScheduledRecovery } from "../src/index";
import type { ArchiveJobRow } from "../src/jobs";
import { hmacSha256Hex } from "../src/zoom";

interface WebhookEventRow {
  id: string;
  event_key: string;
  event_type: string;
  meeting_id: string | null;
  meeting_uuid: string | null;
  payload_json: string;
  received_at: string;
}

class InMemoryD1 {
  events: WebhookEventRow[] = [];
  jobs: ArchiveJobRow[] = [];

  prepare(sql: string) {
    const db = this;
    let bound: unknown[] = [];
    const normalized = sql.replace(/\s+/g, " ").trim();

    const statement = {
      bind(...args: unknown[]) {
        bound = args;
        return statement;
      },
      async run() {
        if (normalized.startsWith("INSERT OR IGNORE INTO webhook_events")) {
          const [id, event_key, event_type, meeting_id, meeting_uuid, payload_json, received_at] =
            bound as [string, string, string, string | null, string | null, string, string];
          if (db.events.some((e) => e.event_key === event_key)) {
            return { meta: { changes: 0 } };
          }
          db.events.push({ id, event_key, event_type, meeting_id, meeting_uuid, payload_json, received_at });
          return { meta: { changes: 1 } };
        }

        if (normalized.startsWith("INSERT OR IGNORE INTO archive_jobs")) {
          const [id, meeting_id, meeting_uuid, meeting_topic, start_time, created_at, updated_at] =
            bound as [string, string, string, string | null, string | null, string, string];
          if (db.jobs.some((j) => j.meeting_uuid === meeting_uuid)) {
            return { meta: { changes: 0 } };
          }
          db.jobs.push({
            id,
            meeting_id,
            meeting_uuid,
            meeting_topic,
            start_time,
            classroom_course_id: null,
            status: "queued",
            attempt_count: 0,
            next_attempt_at: null,
            drive_file_ids_json: "{}",
            classroom_material_id: null,
            zoom_trashed: 0,
            last_error: null,
            created_at,
            updated_at,
          });
          return { meta: { changes: 1 } };
        }

        if (normalized.startsWith("UPDATE archive_jobs SET status = 'dispatched'")) {
          const [attempt_count, updated_at, id] = bound as [number, string, string];
          const job = db.jobs.find((j) => j.id === id);
          if (!job) return { meta: { changes: 0 } };
          job.status = "dispatched";
          job.attempt_count = attempt_count;
          job.next_attempt_at = null;
          job.updated_at = updated_at;
          return { meta: { changes: 1 } };
        }

        if (normalized.startsWith("UPDATE archive_jobs SET status = 'retry'")) {
          const [next_attempt_at, last_error, updated_at, id] = bound as [
            string,
            string,
            string,
            string,
          ];
          const job = db.jobs.find((j) => j.id === id);
          if (!job) return { meta: { changes: 0 } };
          job.status = "retry";
          job.next_attempt_at = next_attempt_at;
          job.last_error = last_error;
          job.updated_at = updated_at;
          return { meta: { changes: 1 } };
        }

        if (normalized.startsWith("UPDATE archive_jobs SET status = 'failed'")) {
          const [last_error, updated_at, id] = bound as [string, string, string];
          const job = db.jobs.find((j) => j.id === id);
          if (!job) return { meta: { changes: 0 } };
          job.status = "failed";
          job.next_attempt_at = null;
          job.last_error = last_error;
          job.updated_at = updated_at;
          return { meta: { changes: 1 } };
        }

        if (normalized.startsWith("UPDATE archive_jobs SET ") && normalized.endsWith("WHERE id = ?")) {
          const setClause = normalized.slice("UPDATE archive_jobs SET ".length, normalized.indexOf(" WHERE id = ?"));
          const columns = setClause.split(",").map((part) => part.split("=")[0].trim());
          const id = bound[bound.length - 1] as string;
          const job = db.jobs.find((j) => j.id === id);
          if (!job) return { meta: { changes: 0 } };
          columns.forEach((col, index) => {
            (job as unknown as Record<string, unknown>)[col] = bound[index];
          });
          return { meta: { changes: 1 } };
        }

        throw new Error(`Unhandled run() SQL in mock: ${normalized}`);
      },
      async first<T>() {
        if (normalized === "SELECT * FROM archive_jobs WHERE id = ?") {
          return (db.jobs.find((j) => j.id === bound[0]) ?? null) as T | null;
        }
        if (normalized === "SELECT * FROM archive_jobs WHERE meeting_uuid = ?") {
          return (db.jobs.find((j) => j.meeting_uuid === bound[0]) ?? null) as T | null;
        }
        throw new Error(`Unhandled first() SQL in mock: ${normalized}`);
      },
      async all<T>() {
        if (normalized.startsWith("SELECT * FROM archive_jobs WHERE (status = 'retry'")) {
          const [nowIso, staleCutoffIso] = bound as [string, string];
          const matched = db.jobs.filter((j) => {
            const isRetryDue =
              j.status === "retry" && (j.next_attempt_at === null || j.next_attempt_at <= nowIso);
            const isStale =
              ["queued", "dispatched", "processing", "drive_uploaded"].includes(j.status) &&
              j.updated_at <= staleCutoffIso;
            return isRetryDue || isStale;
          });
          return { results: matched as T[] };
        }
        throw new Error(`Unhandled all() SQL in mock: ${normalized}`);
      },
    };

    return statement;
  }
}

function makeEnv(db: InMemoryD1): Env {
  return {
    DB: db as unknown as D1Database,
    ZOOM_WEBHOOK_SECRET_TOKEN: "zoom_secret_123",
    GITHUB_PAT: "ghp_test_token",
    GITHUB_OWNER: "example-org",
    GITHUB_REPO: "zoom-classroom",
    WORKER_INTERNAL_TOKEN: "internal_secret_xyz",
    TELEGRAM_BOT_TOKEN: "tg_bot_token",
    TELEGRAM_CHAT_ID: "123456",
    MAX_ATTEMPTS: "3",
    STALE_MINUTES: "60",
  };
}

async function signedZoomRequest(body: unknown, secret: string): Promise<Request> {
  const rawBody = JSON.stringify(body);
  const timestamp = String(Math.floor(Date.now() / 1000));
  const digest = await hmacSha256Hex(secret, `v0:${timestamp}:${rawBody}`);
  return new Request("https://worker.example.com/webhooks/zoom", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "x-zm-request-timestamp": timestamp,
      "x-zm-signature": `v0=${digest}`,
    },
    body: rawBody,
  });
}

const dummyCtx = {
  waitUntil: vi.fn(),
  passThroughOnException: vi.fn(),
} as unknown as ExecutionContext;

describe("Cloudflare Worker handlers", () => {
  let db: InMemoryD1;
  let env: Env;
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    db = new InMemoryD1();
    env = makeEnv(db);
    fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("handles GET /health", async () => {
    const res = await worker.fetch(new Request("https://worker.example.com/health"), env, dummyCtx);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ ok: true, service: "zoom-classroom-worker" });
  });

  it("handles Zoom endpoint.url_validation challenge", async () => {
    const plainToken = "plain_token_abc";
    const req = await signedZoomRequest(
      { event: "endpoint.url_validation", payload: { plainToken } },
      env.ZOOM_WEBHOOK_SECRET_TOKEN,
    );
    const res = await worker.fetch(req, env, dummyCtx);
    expect(res.status).toBe(200);
    const json = (await res.json()) as { plainToken: string; encryptedToken: string };
    expect(json.plainToken).toBe(plainToken);
    expect(json.encryptedToken).toBe(await hmacSha256Hex(env.ZOOM_WEBHOOK_SECRET_TOKEN, plainToken));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects invalid Zoom signature with 401", async () => {
    const req = new Request("https://worker.example.com/webhooks/zoom", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "x-zm-request-timestamp": String(Math.floor(Date.now() / 1000)),
        "x-zm-signature": "v0=badsignature",
      },
      body: JSON.stringify({ event: "recording.completed" }),
    });
    const res = await worker.fetch(req, env, dummyCtx);
    expect(res.status).toBe(401);
  });

  it("creates job and dispatches GitHub Actions once, deduplicating duplicate recording.completed", async () => {
    const payload = {
      event: "recording.completed",
      event_ts: 1730000000000,
      payload: {
        object: {
          id: 9988776655,
          uuid: "abc/def//123==",
          topic: "Python Class",
          start_time: "2026-12-19T10:00:00Z",
        },
      },
    };

    const res1 = await worker.fetch(
      await signedZoomRequest(payload, env.ZOOM_WEBHOOK_SECRET_TOKEN),
      env,
      dummyCtx,
    );
    expect(res1.status).toBe(200);
    const body1 = (await res1.json()) as { status: string; job_id: string };
    expect(body1.status).toBe("dispatched");
    expect(db.jobs).toHaveLength(1);
    expect(db.jobs[0].status).toBe("dispatched");
    expect(db.jobs[0].attempt_count).toBe(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe(
      "https://api.github.com/repos/example-org/zoom-classroom/dispatches",
    );

    const res2 = await worker.fetch(
      await signedZoomRequest(payload, env.ZOOM_WEBHOOK_SECRET_TOKEN),
      env,
      dummyCtx,
    );
    expect(res2.status).toBe(200);
    const body2 = (await res2.json()) as { status: string; job_id: string };
    expect(body2.status).toBe("duplicate");
    expect(body2.job_id).toBe(body1.job_id);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("ignores unsupported Zoom event types safely", async () => {
    const req = await signedZoomRequest(
      { event: "meeting.ended", event_ts: 123, payload: { object: { id: 1, uuid: "u1" } } },
      env.ZOOM_WEBHOOK_SECRET_TOKEN,
    );
    const res = await worker.fetch(req, env, dummyCtx);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ status: "ignored", reason: "unsupported_event_type" });
    expect(db.jobs).toHaveLength(0);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("protects /internal/jobs/:id with Bearer token and allows checkpoint updates", async () => {
    db.jobs.push({
      id: "job-1",
      meeting_id: "123",
      meeting_uuid: "uuid-1",
      meeting_topic: "Demo",
      start_time: "2026-12-19T10:00:00Z",
      classroom_course_id: null,
      status: "dispatched",
      attempt_count: 1,
      next_attempt_at: null,
      drive_file_ids_json: "{}",
      classroom_material_id: null,
      zoom_trashed: 0,
      last_error: null,
      created_at: "2026-12-19T10:00:00Z",
      updated_at: "2026-12-19T10:00:00Z",
    });

    const unauth = await worker.fetch(
      new Request("https://worker.example.com/internal/jobs/job-1"),
      env,
      dummyCtx,
    );
    expect(unauth.status).toBe(401);

    const patchRes = await worker.fetch(
      new Request("https://worker.example.com/internal/jobs/job-1", {
        method: "PATCH",
        headers: {
          Authorization: `Bearer ${env.WORKER_INTERNAL_TOKEN}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          status: "drive_uploaded",
          drive_file_ids_json: JSON.stringify({
            f1: { drive_file_id: "drive-abc", name: "Part 1.mp4" },
          }),
        }),
      }),
      env,
      dummyCtx,
    );
    expect(patchRes.status).toBe(200);
    const updated = (await patchRes.json()) as ArchiveJobRow;
    expect(updated.status).toBe("drive_uploaded");
    expect(JSON.parse(updated.drive_file_ids_json)).toEqual({
      f1: { drive_file_id: "drive-abc", name: "Part 1.mp4" },
    });
  });

  it("recovers retryable/stale jobs and permanently fails jobs at MAX_ATTEMPTS with Telegram alert", async () => {
    const nowMs = Date.parse("2026-12-19T12:00:00Z");
    db.jobs.push(
      {
        id: "job-retry",
        meeting_id: "100",
        meeting_uuid: "uuid-retry",
        meeting_topic: "Retry Class",
        start_time: "2026-12-19T09:00:00Z",
        classroom_course_id: null,
        status: "retry",
        attempt_count: 1,
        next_attempt_at: "2026-12-19T11:00:00Z",
        drive_file_ids_json: "{}",
        classroom_material_id: null,
        zoom_trashed: 0,
        last_error: "temporary 503",
        created_at: "2026-12-19T09:00:00Z",
        updated_at: "2026-12-19T10:00:00Z",
      },
      {
        id: "job-maxed",
        meeting_id: "200",
        meeting_uuid: "uuid-maxed",
        meeting_topic: "Maxed Class",
        start_time: "2026-12-19T08:00:00Z",
        classroom_course_id: null,
        status: "processing",
        attempt_count: 3,
        next_attempt_at: null,
        drive_file_ids_json: "{}",
        classroom_material_id: null,
        zoom_trashed: 0,
        last_error: "Drive quota exceeded",
        created_at: "2026-12-19T08:00:00Z",
        updated_at: "2026-12-19T10:00:00Z",
      },
    );

    await runScheduledRecovery(env, nowMs);

    const retried = db.jobs.find((j) => j.id === "job-retry")!;
    expect(retried.status).toBe("dispatched");
    expect(retried.attempt_count).toBe(2);

    const failed = db.jobs.find((j) => j.id === "job-maxed")!;
    expect(failed.status).toBe("failed");

    const urls = fetchMock.mock.calls.map((call) => call[0] as string);
    expect(urls).toContain("https://api.github.com/repos/example-org/zoom-classroom/dispatches");
    expect(urls).toContain(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`);
  });
});
