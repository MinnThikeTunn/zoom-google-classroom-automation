from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/classroom.courseworkmaterials",
    "https://www.googleapis.com/auth/classroom.topics",
    "https://www.googleapis.com/auth/classroom.courses.readonly",
]

# 10 MB — exact multiple of Google Drive's required 256 KB (262,144 byte) chunk size.
RESUMABLE_CHUNK_SIZE = 10 * 1024 * 1024
TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}


def build_google_credentials(
    client_id: str,
    client_secret: str,
    refresh_token: str,
) -> Credentials:
    return Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=GOOGLE_SCOPES,
    )


def _escape_drive_query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class DriveClient:
    def __init__(self, service: Any) -> None:
        self._service = service

    @classmethod
    def from_credentials(cls, credentials: Credentials) -> DriveClient:
        service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        return cls(service)

    def ensure_folder(self, name: str, parent_id: str | None = None) -> str:
        escaped = _escape_drive_query_value(name)
        query_parts = [
            f"name = '{escaped}'",
            "mimeType = 'application/vnd.google-apps.folder'",
            "trashed = false",
        ]
        if parent_id:
            query_parts.append(f"'{_escape_drive_query_value(parent_id)}' in parents")

        result = (
            self._service.files()
            .list(
                q=" and ".join(query_parts),
                spaces="drive",
                fields="files(id, name)",
                pageSize=10,
            )
            .execute()
        )
        existing = result.get("files", [])
        if existing:
            return str(existing[0]["id"])

        metadata: dict[str, Any] = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        if parent_id:
            metadata["parents"] = [parent_id]

        created = self._service.files().create(body=metadata, fields="id").execute()
        return str(created["id"])

    def ensure_course_folder(
        self,
        course_folder_name: str,
        root_folder_name: str = "Zoom Recordings",
    ) -> str:
        root_id = self.ensure_folder(root_folder_name)
        return self.ensure_folder(course_folder_name, parent_id=root_id)

    def upload_mp4_resumable(
        self,
        local_path: Path,
        file_name: str,
        parent_folder_id: str,
        max_retries: int = 5,
    ) -> str:
        """Upload an MP4 file using resumable 10 MB chunks with transient-error retries."""
        metadata = {
            "name": file_name,
            "parents": [parent_folder_id],
        }
        media = MediaFileUpload(
            str(local_path),
            mimetype="video/mp4",
            chunksize=RESUMABLE_CHUNK_SIZE,
            resumable=True,
        )
        request = self._service.files().create(
            body=metadata,
            media_body=media,
            fields="id, name",
        )

        response = None
        retries = 0
        while response is None:
            try:
                _status, response = request.next_chunk()
                retries = 0
            except HttpError as err:
                status_code = getattr(err.resp, "status", None)
                if status_code not in TRANSIENT_HTTP_STATUSES or retries >= max_retries:
                    raise
                retries += 1
                time.sleep(min(2**retries, 30))
            except OSError:
                if retries >= max_retries:
                    raise
                retries += 1
                time.sleep(min(2**retries, 30))

        return str(response["id"])
