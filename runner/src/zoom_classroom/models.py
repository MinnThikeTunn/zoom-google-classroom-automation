from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class CourseMapping:
    zoom_meeting_id: str
    classroom_course_id: str
    course_title: str
    drive_folder_name: str | None = None
    topic_name: str = "Recordings"
    is_active: bool = True

    @property
    def resolved_drive_folder_name(self) -> str:
        return self.drive_folder_name or self.course_title


@dataclass(frozen=True)
class ZoomRecordingFile:
    id: str
    file_type: str
    status: str
    recording_type: str
    recording_start: str
    recording_end: str
    download_url: str
    file_size: int = 0
    file_extension: str = "MP4"


@dataclass(frozen=True)
class ZoomMeetingRecording:
    uuid: str
    id: str
    topic: str
    start_time: str
    recording_files: list[ZoomRecordingFile] = field(default_factory=list)


@dataclass(frozen=True)
class UploadedAsset:
    zoom_file_id: str
    drive_file_id: str
    name: str


@dataclass(frozen=True)
class ArchiveJobState:
    id: str
    meeting_id: str
    meeting_uuid: str
    meeting_topic: str | None
    start_time: str | None
    classroom_course_id: str | None
    status: str
    attempt_count: int
    drive_file_ids: dict[str, UploadedAsset]
    classroom_material_id: str | None
    zoom_trashed: bool
    last_error: str | None = None
