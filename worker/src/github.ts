import type { Env } from "./env";

export interface ArchiveDispatchPayload {
  job_id: string;
  meeting_id: string;
  meeting_uuid: string;
  meeting_topic: string | null;
  start_time: string | null;
  attempt: number;
}

export async function dispatchArchiveWorkflow(
  env: Env,
  payload: ArchiveDispatchPayload,
): Promise<void> {
  const url = `https://api.github.com/repos/${encodeURIComponent(env.GITHUB_OWNER)}/${encodeURIComponent(env.GITHUB_REPO)}/dispatches`;

  const response = await fetch(url, {
    method: "POST",
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${env.GITHUB_PAT}`,
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "zoom-classroom-worker",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      event_type: "zoom-recording-completed",
      client_payload: {
        job_id: payload.job_id,
        meeting_id: payload.meeting_id,
        meeting_uuid: payload.meeting_uuid,
        meeting_topic: payload.meeting_topic,
        start_time: payload.start_time,
        attempt: payload.attempt,
      },
    }),
  });

  if (!response.ok) {
    const errorText = await response.text().catch(() => "");
    throw new Error(
      `GitHub repository_dispatch failed (${response.status}): ${errorText.slice(0, 300)}`,
    );
  }
}
