from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)
MAX_MESSAGE_LENGTH = 3500


class TelegramClient:
    def __init__(
        self,
        bot_token: str | None,
        chat_id: str | None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._client = http_client or httpx.Client(timeout=15.0)

    def send_alert(self, message: str) -> None:
        if not self._bot_token or not self._chat_id:
            return
        url = f"https://api.telegram.org/bot{self._bot_token}/sendMessage"
        try:
            response = self._client.post(
                url,
                json={
                    "chat_id": self._chat_id,
                    "text": message[:MAX_MESSAGE_LENGTH],
                    "disable_web_page_preview": True,
                },
            )
            if response.status_code >= 400:
                logger.warning("Telegram alert returned HTTP %s", response.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Telegram alert failed: %s", exc)
