from __future__ import annotations

import json
from typing import Any

import httpx

from .models import ArchiveJobState, UploadedAsset


def _parse_drive_checkpoint(raw_json: str | None) -> dict[str, UploadedAsset]:
    if not raw_json:
        return {}
    parsed = json.loads(raw_json)
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, UploadedAsset] = {}
    for zoom_file_id, info in parsed.items():
        if isinstance(info, dict) and info.get("drive_file_id"):
            result[str(zoom_file_id)] = UploadedAsset(
                zoom_file_id=str(zoom_file_id),
                drive_file_id=str(info["drive_file_id"]),
                name=str(info.get("name", f"{zoom_file_id}.mp4")),
            )
    return result


def serialize_drive_checkpoint(assets: dict[str, UploadedAsset]) -> str:
    payload = {
        zoom_file_id: {
            "drive_file_id": asset.drive_file_id,
            "name": asset.name,
        }
        for zoom_file_id, asset in assets.items()
    }
    return json.dumps(payload)


class WorkerClient:
    def __init__(
        self,
        base_url: str,
        internal_token: str,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {
            "Authorization": f"Bearer {internal_token}",
            "Content-Type": "application/json",
        }
        self._client = http_client or httpx.Client(timeout=30.0)

    def get_job(self, job_id: str) -> ArchiveJobState:
        response = self._client.get(
            f"{self._base_url}/internal/jobs/{job_id}",
            headers=self._headers,
        )
        response.raise_for_status()
        data = response.json()
        return ArchiveJobState(
            id=str(data["id"]),
            meeting_id=str(data["meeting_id"]),
            meeting_uuid=str(data["meeting_uuid"]),
            meeting_topic=data.get("meeting_topic"),
            start_time=data.get("start_time"),
            classroom_course_id=data.get("classroom_course_id"),
            status=str(data["status"]),
            attempt_count=int(data.get("attempt_count", 0)),
            drive_file_ids=_parse_drive_checkpoint(data.get("drive_file_ids_json")),
            classroom_material_id=data.get("classroom_material_id"),
            zoom_trashed=bool(data.get("zoom_trashed", 0)),
            last_error=data.get("last_error"),
        )

    def patch_job(self, job_id: str, updates: dict[str, Any]) -> None:
        response = self._client.patch(
            f"{self._base_url}/internal/jobs/{job_id}",
            headers=self._headers,
            json=updates,
        )
        response.raise_for_status()
