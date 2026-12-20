from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .models import CourseMapping


@dataclass(frozen=True)
class Settings:
    worker_base_url: str
    worker_internal_token: str
    zoom_account_id: str
    zoom_client_id: str
    zoom_client_secret: str
    google_client_id: str
    google_client_secret: str
    google_refresh_token: str
    mappings_path: Path
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    max_attempts: int = 3

    @classmethod
    def from_env(cls) -> Settings:
        def require(name: str) -> str:
            value = os.environ.get(name, "").strip()
            if not value:
                raise ValueError(f"Missing required environment variable: {name}")
            return value

        mappings_raw = os.environ.get("MAPPINGS_PATH", "mappings.json").strip()
        return cls(
            worker_base_url=require("WORKER_BASE_URL").rstrip("/"),
            worker_internal_token=require("WORKER_INTERNAL_TOKEN"),
            zoom_account_id=require("ZOOM_ACCOUNT_ID"),
            zoom_client_id=require("ZOOM_CLIENT_ID"),
            zoom_client_secret=require("ZOOM_CLIENT_SECRET"),
            google_client_id=require("GOOGLE_CLIENT_ID"),
            google_client_secret=require("GOOGLE_CLIENT_SECRET"),
            google_refresh_token=require("GOOGLE_REFRESH_TOKEN"),
            mappings_path=Path(mappings_raw),
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or None,
            telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip() or None,
            max_attempts=int(os.environ.get("MAX_ATTEMPTS", "3")),
        )


def load_mappings(path: Path) -> dict[str, CourseMapping]:
    """Load active Course Mappings indexed by normalized Zoom meeting_id string."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("courses", [])
    mappings: dict[str, CourseMapping] = {}
    for entry in entries:
        is_active = bool(entry.get("is_active", True))
        if not is_active:
            continue
        meeting_id = str(entry["zoom_meeting_id"]).strip()
        mappings[meeting_id] = CourseMapping(
            zoom_meeting_id=meeting_id,
            classroom_course_id=str(entry["classroom_course_id"]).strip(),
            course_title=str(entry["course_title"]).strip(),
            drive_folder_name=entry.get("drive_folder_name"),
            topic_name=str(entry.get("topic_name") or "Recordings").strip(),
            is_active=True,
        )
    return mappings
