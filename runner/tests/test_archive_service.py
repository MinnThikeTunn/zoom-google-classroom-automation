from __future__ import annotations

import json
from pathlib import Path

import pytest

from zoom_classroom.archive_service import ArchiveService
from zoom_classroom.models import (
    ArchiveJobState,
    CourseMapping,
    UploadedAsset,
    ZoomMeetingRecording,
    ZoomRecordingFile,
)


class FakeWorker:
    def __init__(self, job: ArchiveJobState) -> None:
        self.job = job
        self.patches: list[dict[str, object]] = []

    def get_job(self, job_id: str) -> ArchiveJobState:
        assert job_id == self.job.id
        return self.job

    def patch_job(self, job_id: str, updates: dict[str, object]) -> None:
        assert job_id == self.job.id
        self.patches.append(updates)


class FakeZoom:
    def __init__(self, recording: ZoomMeetingRecording) -> None:
        self.recording = recording
        self.downloaded: list[str] = []
        self.trashed: list[str] = []

    def get_meeting_recordings(self, meeting_uuid: str) -> ZoomMeetingRecording:
        return self.recording

    def download_recording_file(self, download_url: str, dest_path: Path) -> Path:
        self.downloaded.append(download_url)
        dest_path.write_bytes(b"fake-mp4-bytes")
        return dest_path

    def trash_meeting_recordings(self, meeting_uuid: str) -> None:
        self.trashed.append(meeting_uuid)


class FakeDrive:
    def __init__(self) -> None:
        self.uploaded: list[str] = []
        self._counter = 0

    def ensure_course_folder(
        self, course_folder_name: str, root_folder_name: str = "Zoom Recordings"
    ) -> str:
        return "folder-123"

    def upload_mp4_resumable(
        self, local_path: Path, file_name: str, parent_folder_id: str
    ) -> str:
        self._counter += 1
        self.uploaded.append(file_name)
        return f"drive-{self._counter}"


class FakeClassroom:
    def __init__(self, fail_publish: bool = False) -> None:
        self.fail_publish = fail_publish
        self.published: list[tuple[str, str, list[UploadedAsset]]] = []

    def ensure_topic(self, course_id: str, topic_name: str = "Recordings") -> str:
        return "topic-rec"

    def publish_recording_material(
        self,
        course_id: str,
        title: str,
        description: str,
        topic_id: str,
        assets: list[UploadedAsset],
    ) -> str:
        if self.fail_publish:
            raise RuntimeError("Classroom API 503")
        self.published.append((course_id, title, assets))
        return "material-999"


class FakeAlerts:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send_alert(self, message: str) -> None:
        self.messages.append(message)


def _sample_mapping() -> dict[str, CourseMapping]:
    return {
        "111222": CourseMapping(
            zoom_meeting_id="111222",
            classroom_course_id="course-1",
            course_title="Python 101",
            is_active=True,
        )
    }


def _sample_recording(files: list[ZoomRecordingFile] | None = None) -> ZoomMeetingRecording:
    if files is None:
        files = [
            ZoomRecordingFile(
                id="f1",
                file_type="MP4",
                status="completed",
                recording_type="shared_screen_with_speaker_view",
                recording_start="2026-12-19T10:00:00Z",
                recording_end="2026-12-19T12:00:00Z",
                download_url="https://zoom.us/rec/f1",
            )
        ]
    return ZoomMeetingRecording(
        uuid="uuid-1",
        id="111222",
        topic="Week 1",
        start_time="2026-12-19T10:00:00Z",
        recording_files=files,
    )


def _sample_job(
    meeting_id: str = "111222",
    status: str = "dispatched",
    drive_file_ids: dict[str, UploadedAsset] | None = None,
) -> ArchiveJobState:
    return ArchiveJobState(
        id="job-1",
        meeting_id=meeting_id,
        meeting_uuid="uuid-1",
        meeting_topic="Week 1",
        start_time="2026-12-19T10:00:00Z",
        classroom_course_id=None,
        status=status,
        attempt_count=1,
        drive_file_ids=drive_file_ids or {},
        classroom_material_id=None,
        zoom_trashed=False,
    )


def test_happy_path_uploads_checkpoints_publishes_and_trashes_zoom() -> None:
    worker = FakeWorker(_sample_job())
    zoom = FakeZoom(_sample_recording())
    drive = FakeDrive()
    classroom = FakeClassroom()
    alerts = FakeAlerts()

    service = ArchiveService(worker, zoom, drive, classroom, alerts, _sample_mapping())
    result = service.process_job("job-1")

    assert result == "published"
    assert zoom.downloaded == ["https://zoom.us/rec/f1"]
    assert len(drive.uploaded) == 1
    assert len(classroom.published) == 1
    assert classroom.published[0][1] == "Python 101 — 2026-12-19"
    assert zoom.trashed == ["uuid-1"]
    assert alerts.messages == []
    assert worker.patches[-1]["status"] == "published"
    assert worker.patches[-1]["zoom_trashed"] == 1


def test_unmapped_meeting_is_ignored_alerted_and_never_trashed() -> None:
    worker = FakeWorker(_sample_job(meeting_id="999999"))
    zoom = FakeZoom(_sample_recording())
    drive = FakeDrive()
    classroom = FakeClassroom()
    alerts = FakeAlerts()

    service = ArchiveService(worker, zoom, drive, classroom, alerts, _sample_mapping())
    result = service.process_job("job-1")

    assert result == "ignored"
    assert zoom.downloaded == []
    assert zoom.trashed == []
    assert drive.uploaded == []
    assert classroom.published == []
    assert len(alerts.messages) == 1
    assert "NOT trashed" in alerts.messages[0]
    assert worker.patches[-1]["status"] == "ignored"


def test_resume_from_checkpoint_skips_already_uploaded_segment() -> None:
    files = [
        ZoomRecordingFile(
            id="f1",
            file_type="MP4",
            status="completed",
            recording_type="shared_screen_with_speaker_view",
            recording_start="2026-12-19T10:00:00Z",
            recording_end="2026-12-19T11:00:00Z",
            download_url="https://zoom.us/rec/f1",
        ),
        ZoomRecordingFile(
            id="f2",
            file_type="MP4",
            status="completed",
            recording_type="shared_screen_with_speaker_view",
            recording_start="2026-12-19T11:15:00Z",
            recording_end="2026-12-19T12:15:00Z",
            download_url="https://zoom.us/rec/f2",
        ),
    ]
    checkpoint = {
        "f1": UploadedAsset(
            zoom_file_id="f1",
            drive_file_id="drive-existing-1",
            name="Python 101 - 2026-12-19 - Part 1.mp4",
        )
    }
    worker = FakeWorker(_sample_job(drive_file_ids=checkpoint))
    zoom = FakeZoom(_sample_recording(files))
    drive = FakeDrive()
    classroom = FakeClassroom()
    alerts = FakeAlerts()

    service = ArchiveService(worker, zoom, drive, classroom, alerts, _sample_mapping())
    result = service.process_job("job-1")

    assert result == "published"
    assert zoom.downloaded == ["https://zoom.us/rec/f2"]
    assert drive.uploaded == ["Python 101 - 2026-12-19 - Part 2.mp4"]
    assets = classroom.published[0][2]
    assert [a.drive_file_id for a in assets] == ["drive-existing-1", "drive-1"]
    checkpoint_patch = [p for p in worker.patches if "drive_file_ids_json" in p][0]
    saved = json.loads(str(checkpoint_patch["drive_file_ids_json"]))
    assert set(saved.keys()) == {"f1", "f2"}


def test_classroom_failure_never_trashes_zoom_and_marks_retry() -> None:
    worker = FakeWorker(_sample_job())
    zoom = FakeZoom(_sample_recording())
    drive = FakeDrive()
    classroom = FakeClassroom(fail_publish=True)
    alerts = FakeAlerts()

    service = ArchiveService(worker, zoom, drive, classroom, alerts, _sample_mapping())
    with pytest.raises(RuntimeError, match="Classroom API 503"):
        service.process_job("job-1")

    assert zoom.trashed == []
    assert worker.patches[-1]["status"] == "retry"


def test_already_published_job_is_noop() -> None:
    worker = FakeWorker(_sample_job(status="published"))
    zoom = FakeZoom(_sample_recording())
    drive = FakeDrive()
    classroom = FakeClassroom()
    alerts = FakeAlerts()

    service = ArchiveService(worker, zoom, drive, classroom, alerts, _sample_mapping())
    result = service.process_job("job-1")

    assert result == "already_published"
    assert worker.patches == []
    assert zoom.downloaded == []
    assert zoom.trashed == []
