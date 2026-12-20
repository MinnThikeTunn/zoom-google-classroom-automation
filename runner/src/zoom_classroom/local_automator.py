from __future__ import annotations

import mimetypes
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol

from .archive_service import _safe_filename
from .config import load_mappings
from .local_recordings import normalize_meeting_id, scan_local_recordings
from .models import UploadedAsset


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


ProgressCallback = Callable[[str, str, int], None]


@dataclass(frozen=True)
class GitSyncResult:
    status: str
    message: str
    commit_sha: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def sync_mappings_to_github(
    mappings_path: Path,
    meeting_id: str | None = None,
) -> GitSyncResult:
    """Stage, commit, and push ONLY mappings.json to origin HEAD.

    Never stages or commits any other modified or untracked files.
    """
    resolved = mappings_path.resolve()
    if not resolved.is_file():
        return GitSyncResult(
            status="failed",
            message=f"mappings.json not found at {resolved}",
        )

    def run_git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=False,
        )

    try:
        top = run_git("rev-parse", "--show-toplevel", cwd=resolved.parent)
        if top.returncode != 0:
            return GitSyncResult(
                status="skipped",
                message="Not inside a Git repository; skipped GitHub sync.",
            )
        repo_root = Path(top.stdout.strip()).resolve()
        rel_path = resolved.relative_to(repo_root).as_posix()

        add_res = run_git("add", "--", rel_path, cwd=repo_root)
        if add_res.returncode != 0:
            err = (add_res.stderr or add_res.stdout).strip()
            return GitSyncResult(status="failed", message=f"Git add failed: {err}")

        diff_res = run_git("diff", "--cached", "--quiet", "--", rel_path, cwd=repo_root)
        if diff_res.returncode == 1:
            commit_msg = (
                f"Update mappings.json (meeting {meeting_id})"
                if meeting_id
                else "Update mappings.json"
            )
            commit_res = run_git(
                "commit", "--only", "-m", commit_msg, "--", rel_path, cwd=repo_root
            )
            if commit_res.returncode != 0:
                err = (commit_res.stderr or commit_res.stdout).strip()
                return GitSyncResult(status="failed", message=f"Git commit failed: {err}")

            sha_res = run_git("rev-parse", "--short", "HEAD", cwd=repo_root)
            sha = sha_res.stdout.strip() if sha_res.returncode == 0 else None

            push_res = run_git("push", "origin", "HEAD", cwd=repo_root)
            if push_res.returncode != 0:
                err = (push_res.stderr or push_res.stdout).strip()
                return GitSyncResult(
                    status="failed",
                    message=f"Committed {rel_path} ({sha or 'HEAD'}), but git push failed: {err}",
                    commit_sha=sha,
                )
            return GitSyncResult(
                status="pushed",
                message=f"Committed and pushed {rel_path} ({sha or 'HEAD'}) to GitHub.",
                commit_sha=sha,
            )

        if diff_res.returncode != 0:
            err = (diff_res.stderr or diff_res.stdout).strip()
            return GitSyncResult(status="failed", message=f"Git diff check failed: {err}")

        ahead_res = run_git("rev-list", "--count", "@{u}..HEAD", cwd=repo_root)
        if ahead_res.returncode == 0:
            ahead_text = ahead_res.stdout.strip()
            if ahead_text.isdigit() and int(ahead_text) > 0:
                push_res = run_git("push", "origin", "HEAD", cwd=repo_root)
                if push_res.returncode != 0:
                    err = (push_res.stderr or push_res.stdout).strip()
                    return GitSyncResult(
                        status="failed",
                        message=f"Git push of pending commit(s) failed: {err}",
                    )
                return GitSyncResult(
                    status="pushed",
                    message="Pushed pending commit(s) to GitHub.",
                )

        return GitSyncResult(
            status="up_to_date",
            message=f"{rel_path} is already synced with GitHub.",
        )
    except Exception as exc:
        return GitSyncResult(
            status="failed",
            message=f"Git sync failed: {type(exc).__name__}: {exc}",
        )


@dataclass(frozen=True)
class LocalAutomationResult:
    meeting_id: str
    classroom_course_id: str
    course_title: str
    drive_folder_name: str
    drive_folder_id: str
    drive_folder_url: str
    topic_name: str
    topic_id: str
    material_id: str
    material_title: str
    source_folder: str
    session_date: str
    session_time: str
    day_of_week: str
    uploaded_files: list[dict[str, object]]
    completed_at: str
    git_sync: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _guess_mimetype(file_name: str) -> str:
    lower = file_name.lower()
    if lower.endswith(".mp4"):
        return "video/mp4"
    if lower.endswith(".m4a"):
        return "audio/mp4"
    guessed, _ = mimetypes.guess_type(file_name)
    return guessed or "application/octet-stream"


class LocalArchiveAutomator:
    def __init__(
        self,
        drive: DrivePort,
        classroom: ClassroomPort,
        mappings_path: Path,
        git_sync_fn: Callable[[Path, str | None], GitSyncResult] | None = None,
    ) -> None:
        self._drive = drive
        self._classroom = classroom
        self._mappings_path = mappings_path
        self._git_sync_fn = git_sync_fn

    def automate(
        self,
        meeting_id: str,
        location: str | Path,
        custom_title: str | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> LocalAutomationResult:
        def report(step: str, message: str, percent: int) -> None:
            if progress_cb is not None:
                progress_cb(step, message, percent)

        report("resolving", "Resolving course mapping and latest recording", 10)

        normalized_id = normalize_meeting_id(meeting_id)
        if not normalized_id:
            raise ValueError("Zoom Meeting ID is required.")

        mappings = load_mappings(self._mappings_path)
        mapping = mappings.get(normalized_id)
        if not mapping:
            available = ", ".join(sorted(mappings.keys())) or "none"
            raise ValueError(
                f"No active course mapping found for Zoom Meeting ID {normalized_id}. "
                f"Active mapped IDs: {available}."
            )

        scan = scan_local_recordings(Path(location))
        if not scan.exists:
            raise ValueError(scan.error or f"Path does not exist: {location}")
        if scan.latest is None:
            raise ValueError(f"No recording folders or files found in: {scan.scanned_path}")

        selected_entry = scan.latest
        if not selected_entry.files:
            raise ValueError(
                f"The latest folder has no files to upload: {selected_entry.folder_path}"
            )

        if scan.mode != "single_file":
            mp4_files = [
                f for f in selected_entry.files if Path(f.name).suffix.lower() == ".mp4"
            ]
            files_to_upload = mp4_files if mp4_files else selected_entry.files
        else:
            files_to_upload = selected_entry.files

        sync_res: GitSyncResult | None = None
        if self._git_sync_fn is not None:
            report("git_sync", "Syncing mappings.json to GitHub for cloud recordings", 18)
            sync_res = self._git_sync_fn(self._mappings_path, normalized_id)
            report("git_sync", sync_res.message, 22)

        folder_name = mapping.resolved_drive_folder_name
        report(
            "drive_folder",
            f"Preparing Google Drive folder: Zoom Recordings / {folder_name}",
            25,
        )
        folder_id = self._drive.ensure_course_folder(folder_name)

        total = len(files_to_upload)
        assets: list[UploadedAsset] = []
        uploaded_files: list[dict[str, object]] = []
        upload_any = getattr(self._drive, "upload_file_resumable", None)

        for idx, rec_file in enumerate(files_to_upload, start=1):
            ext = Path(rec_file.name).suffix or ".bin"
            suffix = f" - Part {idx}" if total > 1 else ""
            display_name = (
                f"{_safe_filename(mapping.course_title)} - {selected_entry.date_str}{suffix}{ext}"
            )
            mimetype = _guess_mimetype(rec_file.name)
            start_pct = 35 + int(((idx - 1) / max(total, 1)) * 40)
            report(
                "uploading",
                f"Uploading {rec_file.name} as {display_name} ({idx}/{total})",
                start_pct,
            )
            if callable(upload_any):
                drive_file_id = upload_any(
                    local_path=Path(rec_file.path),
                    file_name=display_name,
                    parent_folder_id=folder_id,
                    mimetype=mimetype,
                )
            else:
                drive_file_id = self._drive.upload_mp4_resumable(
                    local_path=Path(rec_file.path),
                    file_name=display_name,
                    parent_folder_id=folder_id,
                )
            assets.append(
                UploadedAsset(
                    zoom_file_id=f"local-{idx}",
                    drive_file_id=drive_file_id,
                    name=display_name,
                )
            )
            uploaded_files.append(
                {
                    "name": display_name,
                    "drive_file_id": drive_file_id,
                    "drive_url": f"https://drive.google.com/file/d/{drive_file_id}/view",
                    "size_bytes": rec_file.size_bytes,
                }
            )

        report("topic", f"Ensuring Classroom topic: {mapping.topic_name}", 82)
        topic_id = self._classroom.ensure_topic(
            course_id=mapping.classroom_course_id,
            topic_name=mapping.topic_name,
        )

        title = (custom_title or "").strip() or (
            f"{mapping.course_title} - {selected_entry.date_str}"
        )
        description_lines = [
            f"Class recording for {mapping.course_title} ({selected_entry.date_str}, {selected_entry.day_of_week} at {selected_entry.time_str}).",
            f"Source session: {selected_entry.meeting_label}.",
        ]
        if total > 1:
            description_lines.append(f"Includes {total} recording files in order.")

        report("publishing", f"Publishing material to {mapping.course_title}", 92)
        material_id = self._classroom.publish_recording_material(
            course_id=mapping.classroom_course_id,
            title=title,
            description="\n".join(description_lines),
            topic_id=topic_id,
            assets=assets,
        )

        report("completed", "Upload and Classroom publication complete", 100)
        return LocalAutomationResult(
            meeting_id=normalized_id,
            classroom_course_id=mapping.classroom_course_id,
            course_title=mapping.course_title,
            drive_folder_name=folder_name,
            drive_folder_id=folder_id,
            drive_folder_url=f"https://drive.google.com/drive/folders/{folder_id}",
            topic_name=mapping.topic_name,
            topic_id=topic_id,
            material_id=material_id,
            material_title=title,
            source_folder=selected_entry.folder_path,
            session_date=selected_entry.date_str,
            session_time=selected_entry.time_str,
            day_of_week=selected_entry.day_of_week,
            uploaded_files=uploaded_files,
            completed_at=datetime.now(timezone.utc).isoformat(),
            git_sync=sync_res.to_dict() if sync_res is not None else None,
        )
