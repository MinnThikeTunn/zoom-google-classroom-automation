from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote

import httpx

from .models import ZoomMeetingRecording, ZoomRecordingFile

ZOOM_TOKEN_URL = "https://zoom.us/oauth/token"
ZOOM_API_BASE = "https://api.zoom.us/v2"

VIEW_PRIORITY: list[str] = [
    "shared_screen_with_speaker_view",
    "shared_screen_with_speaker_view(CC)",
    "shared_screen_with_gallery_view",
    "active_speaker",
    "speaker_view",
    "shared_screen",
    "gallery_view",
]


def encode_meeting_uuid(meeting_uuid: str) -> str:
    """Encode a Zoom meeting UUID for REST API path usage.

    Zoom requires double URL-encoding whenever a UUID begins with '/' or contains '//'.
    """
    once = quote(meeting_uuid, safe="")
    if meeting_uuid.startswith("/") or "//" in meeting_uuid:
        return quote(once, safe="")
    return once


def _view_rank(recording_type: str) -> int:
    try:
        return VIEW_PRIORITY.index(recording_type)
    except ValueError:
        return len(VIEW_PRIORITY)


def select_best_mp4_segments(files: list[ZoomRecordingFile]) -> list[ZoomRecordingFile]:
    """Select one highest-priority completed MP4 per time segment, sorted chronologically."""
    segments: dict[tuple[str, str], list[ZoomRecordingFile]] = defaultdict(list)

    for rec in files:
        if rec.file_type.upper() != "MP4":
            continue
        if rec.status.lower() != "completed":
            continue
        if not rec.download_url:
            continue
        key = (rec.recording_start, rec.recording_end)
        segments[key].append(rec)

    selected: list[ZoomRecordingFile] = []
    for key in sorted(segments.keys(), key=lambda pair: pair[0]):
        candidates = segments[key]
        best = min(candidates, key=lambda rec: (_view_rank(rec.recording_type), rec.id))
        selected.append(best)

    return selected


class ZoomClient:
    def __init__(
        self,
        account_id: str,
        client_id: str,
        client_secret: str,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._account_id = account_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._client = http_client or httpx.Client(timeout=httpx.Timeout(60.0, read=300.0))
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    def get_access_token(self, force_refresh: bool = False) -> str:
        now = time.monotonic()
        if not force_refresh and self._access_token and now < self._token_expires_at:
            return self._access_token

        response = self._client.post(
            ZOOM_TOKEN_URL,
            params={
                "grant_type": "account_credentials",
                "account_id": self._account_id,
            },
            auth=(self._client_id, self._client_secret),
        )
        response.raise_for_status()
        data = response.json()
        self._access_token = data["access_token"]
        expires_in = int(data.get("expires_in", 3600))
        self._token_expires_at = now + max(expires_in - 120, 60)
        return self._access_token

    def get_meeting_recordings(self, meeting_uuid: str, max_retries: int = 3) -> ZoomMeetingRecording:
        encoded_uuid = encode_meeting_uuid(meeting_uuid)
        url = f"{ZOOM_API_BASE}/meetings/{encoded_uuid}/recordings"
        last_error: Exception | None = None

        for attempt in range(1, max_retries + 1):
            token = self.get_access_token(force_refresh=attempt > 1)
            try:
                response = self._client.get(url, headers={"Authorization": f"Bearer {token}"})
                if response.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    time.sleep(2**attempt)
                    continue
                response.raise_for_status()
                payload = response.json()
                break
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < max_retries:
                    time.sleep(2**attempt)
                    continue
                raise
        else:
            raise RuntimeError(
                f"Failed to fetch Zoom recordings after {max_retries} attempts: {last_error}"
            )

        files = [
            ZoomRecordingFile(
                id=str(item.get("id", "")),
                file_type=str(item.get("file_type", "")),
                status=str(item.get("status", "")),
                recording_type=str(item.get("recording_type", "")),
                recording_start=str(item.get("recording_start", "")),
                recording_end=str(item.get("recording_end", "")),
                download_url=str(item.get("download_url", "")),
                file_size=int(item.get("file_size", 0) or 0),
                file_extension=str(item.get("file_extension", "MP4")),
            )
            for item in payload.get("recording_files", [])
        ]
        return ZoomMeetingRecording(
            uuid=str(payload.get("uuid", meeting_uuid)),
            id=str(payload.get("id", "")),
            topic=str(payload.get("topic", "")),
            start_time=str(payload.get("start_time", "")),
            recording_files=files,
        )

    def download_recording_file(
        self,
        download_url: str,
        dest_path: Path,
        max_retries: int = 3,
    ) -> Path:
        """Stream a Zoom recording MP4 to disk in 1 MB chunks with Bearer auth and redirects."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None

        for attempt in range(1, max_retries + 1):
            token = self.get_access_token(force_refresh=attempt > 1)
            try:
                with self._client.stream(
                    "GET",
                    download_url,
                    headers={"Authorization": f"Bearer {token}"},
                    follow_redirects=True,
                ) as response:
                    response.raise_for_status()
                    with dest_path.open("wb") as handle:
                        for chunk in response.iter_bytes(chunk_size=1024 * 1024):
                            handle.write(chunk)
                return dest_path
            except (httpx.HTTPError, OSError) as exc:
                last_error = exc
                if dest_path.exists():
                    dest_path.unlink(missing_ok=True)
                if attempt < max_retries:
                    time.sleep(2**attempt)

        raise RuntimeError(f"Failed to download Zoom recording after {max_retries} attempts: {last_error}")

    def trash_meeting_recordings(self, meeting_uuid: str, max_retries: int = 3) -> None:
        """Move a Session Occurrence's cloud recordings to Zoom Trash (30-day safety net)."""
        encoded_uuid = encode_meeting_uuid(meeting_uuid)
        url = f"{ZOOM_API_BASE}/meetings/{encoded_uuid}/recordings"

        for attempt in range(1, max_retries + 1):
            token = self.get_access_token(force_refresh=attempt > 1)
            try:
                response = self._client.delete(
                    url,
                    params={"action": "trash"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                if response.status_code in (200, 204):
                    return
                if response.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    time.sleep(2**attempt)
                    continue
                response.raise_for_status()
                return
            except httpx.HTTPError:
                if attempt < max_retries:
                    time.sleep(2**attempt)
                    continue
                raise
