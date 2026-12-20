from __future__ import annotations

import argparse
import logging
import os

from .archive_service import ArchiveService
from .classroom_client import ClassroomClient
from .config import Settings, load_mappings
from .drive_client import DriveClient, build_google_credentials
from .telegram_client import TelegramClient
from .worker_client import WorkerClient
from .zoom_client import ZoomClient


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(
        description="Archive a Zoom Session Occurrence to Drive and publish to Google Classroom."
    )
    parser.add_argument(
        "--job-id",
        default=os.environ.get("JOB_ID", "").strip(),
        help="Archive Job ID stored in Cloudflare D1.",
    )
    args = parser.parse_args()
    if not args.job_id:
        parser.error("--job-id (or JOB_ID env var) is required")

    settings = Settings.from_env()
    mappings = load_mappings(settings.mappings_path)

    credentials = build_google_credentials(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        refresh_token=settings.google_refresh_token,
    )

    service = ArchiveService(
        worker=WorkerClient(settings.worker_base_url, settings.worker_internal_token),
        zoom=ZoomClient(
            account_id=settings.zoom_account_id,
            client_id=settings.zoom_client_id,
            client_secret=settings.zoom_client_secret,
        ),
        drive=DriveClient.from_credentials(credentials),
        classroom=ClassroomClient.from_credentials(credentials),
        alerts=TelegramClient(settings.telegram_bot_token, settings.telegram_chat_id),
        mappings=mappings,
        max_attempts=settings.max_attempts,
    )

    result = service.process_job(args.job_id)
    logging.getLogger(__name__).info("Archive Job %s finished with result=%s", args.job_id, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
