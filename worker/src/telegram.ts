import type { Env } from "./env";

const MAX_MESSAGE_LENGTH = 3500;

export async function sendTelegramAlert(env: Env, message: string): Promise<void> {
  if (!env.TELEGRAM_BOT_TOKEN || !env.TELEGRAM_CHAT_ID) {
    return;
  }

  const sanitized = message.slice(0, MAX_MESSAGE_LENGTH);
  const url = `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`;

  try {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: env.TELEGRAM_CHAT_ID,
        text: sanitized,
        disable_web_page_preview: true,
      }),
    });
    if (!response.ok) {
      console.error(`Telegram alert failed with status ${response.status}`);
    }
  } catch (err) {
    console.error("Telegram alert request failed:", err instanceof Error ? err.message : String(err));
  }
}
