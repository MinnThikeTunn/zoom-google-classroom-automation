from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_ZOOM_ROOT = Path.home() / "Documents" / "Zoom"

# Matches Zoom local recording folder names such as:
# "2026-12-20 20.38.42 Minn Thike Tunn's Zoom Meeting"
ZOOM_FOLDER_REGEX = re.compile(
    r"^(\d{4}-\d{2}-\d{2})\s+(\d{2})\.(\d{2})\.(\d{2})(?:\s+(.*))?$"
)

OS_JUNK_FILES = {"thumbs.db", ".ds_store", "desktop.ini"}
ZOOM_META_FILES = {"recording.conf", "zoomver.tag"}


def normalize_meeting_id(raw: str) -> str:
    """Strip spaces, hyphens, and any non-digit characters from a Zoom Meeting ID."""
    return re.sub(r"\D", "", raw or "")


@dataclass(frozen=True)
class LocalRecordingFile:
    path: str
    name: str
    size_bytes: int
    modified_ts: float

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


LocalMp4File = LocalRecordingFile


@dataclass(frozen=True)
class LocalRecordingEntry:
    folder_path: str
    folder_name: str
    date_str: str
    time_str: str
    day_of_week: str
    meeting_label: str
    files: list[LocalRecordingFile]
    total_size_bytes: int
    file_count: int
    sort_timestamp: float

    def to_dict(self) -> dict[str, object]:
        return {
            "folder_path": self.folder_path,
            "folder_name": self.folder_name,
            "date_str": self.date_str,
            "time_str": self.time_str,
            "day_of_week": self.day_of_week,
            "meeting_label": self.meeting_label,
            "files": [f.to_dict() for f in self.files],
            "total_size_bytes": self.total_size_bytes,
            "file_count": self.file_count,
            "sort_timestamp": self.sort_timestamp,
        }


@dataclass(frozen=True)
class ScanResult:
    scanned_path: str
    exists: bool
    mode: str
    recommended_path: str | None
    latest: LocalRecordingEntry | None
    entries: list[LocalRecordingEntry]
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "scanned_path": self.scanned_path,
            "exists": self.exists,
            "mode": self.mode,
            "recommended_path": self.recommended_path,
            "latest": self.latest.to_dict() if self.latest is not None else None,
            "entries": [e.to_dict() for e in self.entries],
            "error": self.error,
        }


def _parse_folder_metadata(folder: Path) -> tuple[str, str, str, str, float]:
    """Parse date, time, day of week, meeting label, and sort timestamp from a folder."""
    match = ZOOM_FOLDER_REGEX.match(folder.name)
    if match:
        date_str, hour_str, minute_str, second_str, label = match.groups()
        try:
            dt = datetime.strptime(
                f"{date_str} {hour_str}.{minute_str}.{second_str}",
                "%Y-%m-%d %H.%M.%S",
            )
            cleaned_label = (label or "").strip() or folder.name
            return (
                date_str,
                f"{hour_str}:{minute_str}:{second_str}",
                dt.strftime("%A"),
                cleaned_label,
                dt.timestamp(),
            )
        except ValueError:
            pass

    mtime = folder.stat().st_mtime
    dt = datetime.fromtimestamp(mtime)
    return (
        dt.strftime("%Y-%m-%d"),
        dt.strftime("%H:%M:%S"),
        dt.strftime("%A"),
        folder.name,
        mtime,
    )


def _list_recording_files(directory: Path) -> list[LocalRecordingFile]:
    all_files: list[LocalRecordingFile] = []
    for child in directory.iterdir():
        if not child.is_file():
            continue
        if child.name.lower() in OS_JUNK_FILES:
            continue
        stat = child.stat()
        all_files.append(
            LocalRecordingFile(
                path=str(child),
                name=child.name,
                size_bytes=stat.st_size,
                modified_ts=stat.st_mtime,
            )
        )

    non_meta = [f for f in all_files if f.name.lower() not in ZOOM_META_FILES]
    selected = non_meta if non_meta else all_files
    selected.sort(key=lambda item: (item.modified_ts, item.name.lower()))
    return selected


def _build_entry(
    folder: Path,
    files: list[LocalRecordingFile],
    path_override: str | None = None,
) -> LocalRecordingEntry:
    date_str, time_str, day_of_week, meeting_label, sort_ts = _parse_folder_metadata(folder)
    total_size = sum(f.size_bytes for f in files)
    return LocalRecordingEntry(
        folder_path=path_override or str(folder),
        folder_name=folder.name,
        date_str=date_str,
        time_str=time_str,
        day_of_week=day_of_week,
        meeting_label=meeting_label,
        files=files,
        total_size_bytes=total_size,
        file_count=len(files),
        sort_timestamp=sort_ts,
    )


def scan_local_recordings(location: Path) -> ScanResult:
    """Scan a Zoom root folder, a single session folder, or any direct recording file."""
    target = location.expanduser()
    if not target.exists():
        return ScanResult(
            scanned_path=str(target),
            exists=False,
            mode="missing",
            recommended_path=None,
            latest=None,
            entries=[],
            error=f"Path does not exist: {target}",
        )

    if target.is_file():
        stat = target.stat()
        rec_file = LocalRecordingFile(
            path=str(target),
            name=target.name,
            size_bytes=stat.st_size,
            modified_ts=stat.st_mtime,
        )
        parent = target.parent
        date_str, time_str, day_of_week, meeting_label, sort_ts = _parse_folder_metadata(parent)
        entry = LocalRecordingEntry(
            folder_path=str(target),
            folder_name=target.name,
            date_str=date_str,
            time_str=time_str,
            day_of_week=day_of_week,
            meeting_label=meeting_label,
            files=[rec_file],
            total_size_bytes=rec_file.size_bytes,
            file_count=1,
            sort_timestamp=sort_ts,
        )
        return ScanResult(
            scanned_path=str(target),
            exists=True,
            mode="single_file",
            recommended_path=str(target),
            latest=entry,
            entries=[entry],
        )

    direct_files = _list_recording_files(target)
    subdirs = [child for child in target.iterdir() if child.is_dir()]

    if direct_files and (not subdirs or ZOOM_FOLDER_REGEX.match(target.name)):
        entry = _build_entry(target, direct_files)
        return ScanResult(
            scanned_path=str(target),
            exists=True,
            mode="session_folder",
            recommended_path=entry.folder_path,
            latest=entry,
            entries=[entry],
        )

    entries: list[LocalRecordingEntry] = []
    for child in subdirs:
        child_files = _list_recording_files(child)
        entries.append(_build_entry(child, child_files))

    entries.sort(key=lambda item: (item.sort_timestamp, item.folder_name.lower()), reverse=True)
    latest = entries[0] if entries else None

    return ScanResult(
        scanned_path=str(target),
        exists=True,
        mode="root_folder",
        recommended_path=latest.folder_path if latest is not None else None,
        latest=latest,
        entries=entries,
    )
