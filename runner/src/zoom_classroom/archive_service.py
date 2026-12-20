from __future__ import annotations

import logging
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from .models import ArchiveJobState, CourseMapping, UploadedAsset, ZoomMeetingRecording
from .worker_client import serialize_drive_checkpoint
from .zoom_client import select_best_mp4_segments

logger = logging.getLogger(__name__)


class WorkerPort(Protocol):
    def get_job(self, job_id: str) -> ArchiveJobState: ...
    def patch_job(self, job_id: str, updates: dict[str, object]) -> None: ...


class ZoomPort(Protocol):
    def get_meeting_recordings(self, meeting_uuid: str) -> ZoomMeetingRecording: ...
    def download_recording_file(self, download_url: str, dest_path: Path) -> Path: ...
    def trash_meeting_recordings(self, meeting_uuid: str) -> None: ...


class DrivePort(Protocol):
    def ensure_course_folder(
        self, course_folder_name: str, root_folder_name: str = "Zoom Recordings"
    ) -> str: ...
    def upload_mp4_resumable(
        self, local_path: Path, file_name: str, parent_folder_id: str
    ) -> str: ...


class ClassroomPort(Protocol):
    def ensure_topic(self, course_id: str, topic_name: str = "Recordings") -> str: ...
    def publish_recording_material(
        self,
        course_id: str,
        title: str,
        description: str,
        topic_id: str,
        assets: list[UploadedAsset],
    ) -> str: ...


class AlertPort(Protocol):
    def send_alert(self, message: str) -> None: ...


def _session_date(start_time: str | None) -> str:
    if start_time and len(start_time) >= 10:
        return start_time[:10]
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _safe_filename(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in " -_()" else "-" for ch in value)
    return " ".join(cleaned.split()).strip(" -") or "recording"


class ArchiveService:
    def __init__(
        self,
        worker: WorkerPort,
        zoom: ZoomPort,
        drive: DrivePort,
        classroom: ClassroomPort,
        alerts: AlertPort,
        mappings: dict[str, CourseMapping],
        max_attempts: int = 3,
    ) -> None:
        self._worker = worker
        self._zoom = zoom
        self._drive = drive
        self._classroom = classroom
        self._alerts = alerts
        self._mappings = mappings
        self._max_attempts = max_attempts

    def process_job(self, job_id: str) -> str:
        job = self._worker.get_job(job_id)

        if job.status == "published":
            logger.info("Archive Job %s is already published; skipping.", job_id)
            return "already_published"

        self._worker.patch_job(job_id, {"status": "processing"})

        mapping = self._mappings.get(job.meeting_id)
        if not mapping or not mapping.is_active:
            reason = f"No active Course Mapping for Zoom meeting_id={job.meeting_id}"
            self._worker.patch_job(
                job_id,
                {"status": "ignored", "last_error": reason},
            )
            self._alerts.send_alert(
                f"UNMAPPED Zoom recording (kept safe in Zoom, NOT trashed): "
                f"meeting_id={job.meeting_id}, topic={job.meeting_topic or 'Untitled'}, job={job_id}."
            )
            return "ignored"

        try:
            recording = self._zoom.get_meeting_recordings(job.meeting_uuid)
            selected_segments = select_best_mp4_segments(recording.recording_files)

            if not selected_segments:
                retry_at = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
                self._worker.patch_job(
                    job_id,
                    {
                        "status": "retry",
                        "classroom_course_id": mapping.classroom_course_id,
                        "next_attempt_at": retry_at,
                        "last_error": "No completed MP4 recording files available yet.",
                    },
                )
                return "retry_no_mp4"

            session_date = _session_date(recording.start_time or job.start_time)
            folder_id = self._drive.ensure_course_folder(mapping.resolved_drive_folder_name)

            checkpoint = dict(job.drive_file_ids)
            ordered_assets: list[UploadedAsset] = []
            total_segments = len(selected_segments)

            with tempfile.TemporaryDirectory(prefix="zoom_archive_") as temp_dir:
                temp_root = Path(temp_dir)
                for idx, segment in enumerate(selected_segments, start=1):
                    existing = checkpoint.get(segment.id)
                    if existing:
                        logger.info(
                            "Reusing checkpointed Drive asset %s for Zoom file %s.",
                            existing.drive_file_id,
                            segment.id,
                        )
                        ordered_assets.append(existing)
                        continue

                    suffix = f" - Part {idx}" if total_segments > 1 else ""
                    display_name = (
                        f"{_safe_filename(mapping.course_title)} - {session_date}{suffix}.mp4"
                    )
                    local_path = temp_root / f"{segment.id}.mp4"

                    self._zoom.download_recording_file(segment.download_url, local_path)
                    try:
                        drive_file_id = self._drive.upload_mp4_resumable(
                            local_path=local_path,
                            file_name=display_name,
                            parent_folder_id=folder_id,
                        )
                    finally:
                        local_path.unlink(missing_ok=True)

                    asset = UploadedAsset(
                        zoom_file_id=segment.id,
                        drive_file_id=drive_file_id,
                        name=display_name,
                    )
                    checkpoint[segment.id] = asset
                    ordered_assets.append(asset)

                    # Checkpoint after EVERY segment so retries never re-upload large MP4s.
                    self._worker.patch_job(
                        job_id,
                        {
                            "classroom_course_id": mapping.classroom_course_id,
                            "drive_file_ids_json": serialize_drive_checkpoint(checkpoint),
                        },
                    )

            self._worker.patch_job(
                job_id,
                {
                    "status": "drive_uploaded",
                    "classroom_course_id": mapping.classroom_course_id,
                    "drive_file_ids_json": serialize_drive_checkpoint(checkpoint),
                },
            )

            material_id = job.classroom_material_id
            if not material_id:
                topic_id = self._classroom.ensure_topic(
                    course_id=mapping.classroom_course_id,
                    topic_name=mapping.topic_name,
                )
                title = f"{mapping.course_title} — {session_date}"
                description_lines = [
                    f"Class recording for {mapping.course_title} ({session_date}).",
                ]
                if recording.topic:
                    description_lines.append(f"Session topic: {recording.topic}")
                if total_segments > 1:
                    description_lines.append(f"Includes {total_segments} recording parts in order.")

                material_id = self._classroom.publish_recording_material(
                    course_id=mapping.classroom_course_id,
                    title=title,
                    description="\n".join(description_lines),
                    topic_id=topic_id,
                    assets=ordered_assets,
                )
                self._worker.patch_job(
                    job_id,
                    {
                        "classroom_material_id": material_id,
                    },
                )

            zoom_trashed = job.zoom_trashed
            if not zoom_trashed:
                try:
                    self._zoom.trash_meeting_recordings(job.meeting_uuid)
                    zoom_trashed = True
                except Exception as trash_exc:
                    logger.exception("Failed to trash Zoom recording after publication: %s", trash_exc)
                    self._alerts.send_alert(
                        f"WARNING: Classroom Publication succeeded (job {job_id}, material {material_id}), "
                        f"but moving Zoom recording to Trash failed: {trash_exc}"
                    )

            self._worker.patch_job(
                job_id,
                {
                    "status": "published",
                    "classroom_course_id": mapping.classroom_course_id,
                    "classroom_material_id": material_id,
                    "zoom_trashed": 1 if zoom_trashed else 0,
                    "last_error": None,
                },
            )
            return "published"

        except Exception as exc:
            error_summary = f"{type(exc).__name__}: {exc}"
            retry_at = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
            self._worker.patch_job(
                job_id,
                {
                    "status": "retry",
                    "classroom_course_id": mapping.classroom_course_id,
                    "next_attempt_at": retry_at,
                    "last_error": error_summary,
                },
            )
            if job.attempt_count >= self._max_attempts:
                self._alerts.send_alert(
                    f"ARCHIVE FAILED (attempt {job.attempt_count}/{self._max_attempts}): "
                    f"job={job_id}, course={mapping.course_title}, error={error_summary}"
                )
            raise
