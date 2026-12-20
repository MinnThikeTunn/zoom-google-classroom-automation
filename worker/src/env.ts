export interface Env {
  DB: D1Database;
  ZOOM_WEBHOOK_SECRET_TOKEN: string;
  GITHUB_PAT: string;
  GITHUB_OWNER: string;
  GITHUB_REPO: string;
  WORKER_INTERNAL_TOKEN: string;
  TELEGRAM_BOT_TOKEN?: string;
  TELEGRAM_CHAT_ID?: string;
  MAX_ATTEMPTS?: string;
  STALE_MINUTES?: string;
}

export function getMaxAttempts(env: Env): number {
  const parsed = Number.parseInt(env.MAX_ATTEMPTS ?? "3", 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 3;
}

export function getStaleMinutes(env: Env): number {
  const parsed = Number.parseInt(env.STALE_MINUTES ?? "60", 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 60;
}
