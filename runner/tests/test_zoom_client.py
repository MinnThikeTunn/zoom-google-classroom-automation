from __future__ import annotations

from unittest.mock import patch

import httpx

from zoom_classroom.models import ZoomRecordingFile
from zoom_classroom.zoom_client import ZoomClient, encode_meeting_uuid, select_best_mp4_segments


def test_encode_meeting_uuid_single_encodes_normal_uuid() -> None:
    assert encode_meeting_uuid("abc+def=") == "abc%2Bdef%3D"


def test_encode_meeting_uuid_double_encodes_leading_slash() -> None:
    assert encode_meeting_uuid("/abc/def==") == "%252Fabc%252Fdef%253D%253D"


def test_encode_meeting_uuid_double_encodes_double_slash() -> None:
    assert encode_meeting_uuid("abc//def==") == "abc%252F%252Fdef%253D%253D"


def test_select_best_mp4_segments_deduplicates_views_and_orders_segments() -> None:
    files = [
        ZoomRecordingFile(
            id="audio-1",
            file_type="M4A",
            status="completed",
            recording_type="audio_only",
            recording_start="2026-12-19T10:00:00Z",
            recording_end="2026-12-19T11:00:00Z",
            download_url="https://zoom.us/rec/audio1",
        ),
        ZoomRecordingFile(
            id="seg2-gallery",
            file_type="MP4",
            status="completed",
            recording_type="gallery_view",
            recording_start="2026-12-19T11:15:00Z",
            recording_end="2026-12-19T12:00:00Z",
            download_url="https://zoom.us/rec/seg2-gallery",
        ),
        ZoomRecordingFile(
            id="seg2-shared",
            file_type="MP4",
            status="completed",
            recording_type="shared_screen_with_speaker_view",
            recording_start="2026-12-19T11:15:00Z",
            recording_end="2026-12-19T12:00:00Z",
            download_url="https://zoom.us/rec/seg2-shared",
        ),
        ZoomRecordingFile(
            id="seg1-speaker",
            file_type="MP4",
            status="completed",
            recording_type="active_speaker",
            recording_start="2026-12-19T10:00:00Z",
            recording_end="2026-12-19T11:00:00Z",
            download_url="https://zoom.us/rec/seg1-speaker",
        ),
        ZoomRecordingFile(
            id="seg1-processing",
            file_type="MP4",
            status="processing",
            recording_type="shared_screen_with_speaker_view",
            recording_start="2026-12-19T10:00:00Z",
            recording_end="2026-12-19T11:00:00Z",
            download_url="https://zoom.us/rec/seg1-processing",
        ),
    ]

    selected = select_best_mp4_segments(files)
    assert [f.id for f in selected] == ["seg1-speaker", "seg2-shared"]


def test_get_meeting_recordings_retries_on_transient_503() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(
            200,
            json={
                "uuid": "uuid-1",
                "id": "123",
                "topic": "Demo",
                "start_time": "2026-12-19T10:00:00Z",
                "recording_files": [],
            },
        )

    transport = httpx.MockTransport(handler)
    client = ZoomClient("acct", "cid", "csec", http_client=httpx.Client(transport=transport))
    with patch("zoom_classroom.zoom_client.time.sleep"):
        rec = client.get_meeting_recordings("uuid-1")

    assert rec.id == "123"
    assert calls["count"] == 2


def test_trash_meeting_recordings_retries_on_transient_429() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            return httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, text="Rate limited")
        return httpx.Response(204)

    transport = httpx.MockTransport(handler)
    client = ZoomClient("acct", "cid", "csec", http_client=httpx.Client(transport=transport))
    with patch("zoom_classroom.zoom_client.time.sleep"):
        client.trash_meeting_recordings("uuid-1")

    assert calls["count"] == 2
