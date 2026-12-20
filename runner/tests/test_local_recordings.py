from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

import httpx
import pytest

from zoom_classroom.local_automator import (
    GitSyncResult,
    LocalArchiveAutomator,
    sync_mappings_to_github,
)
from zoom_classroom.local_recordings import normalize_meeting_id, scan_local_recordings
from zoom_classroom.local_web import create_server
from zoom_classroom.models import UploadedAsset


class FakeDrive:
    def __init__(self) -> None:
        self.folders: list[str] = []
        self.uploads: list[tuple[Path, str, str, str]] = []

    def ensure_course_folder(
        self, course_folder_name: str, root_folder_name: str = "Zoom Recordings"
    ) -> str:
        self.folders.append(course_folder_name)
        return "folder-123"

    def upload_mp4_resumable(
        self, local_path: Path, file_name: str, parent_folder_id: str
    ) -> str:
        self.uploads.append((local_path, file_name, parent_folder_id, "video/mp4"))
        return f"drive-{len(self.uploads)}"

    def upload_file_resumable(
        self,
        local_path: Path,
        file_name: str,
        parent_folder_id: str,
        mimetype: str = "application/octet-stream",
    ) -> str:
        self.uploads.append((local_path, file_name, parent_folder_id, mimetype))
        return f"drive-{len(self.uploads)}"


class FakeClassroom:
    def __init__(self) -> None:
        self.topics: list[tuple[str, str]] = []
        self.published: list[dict[str, object]] = []

    def ensure_topic(self, course_id: str, topic_name: str = "Recordings") -> str:
        self.topics.append((course_id, topic_name))
        return "topic-456"

    def publish_recording_material(
        self,
        course_id: str,
        title: str,
        description: str,
        topic_id: str,
        assets: list[UploadedAsset],
    ) -> str:
        self.published.append(
            {
                "course_id": course_id,
                "title": title,
                "description": description,
                "topic_id": topic_id,
                "assets": assets,
            }
        )
        return "material-789"


def _write_mappings(path: Path, courses: list[dict[str, object]]) -> Path:
    path.write_text(json.dumps({"courses": courses}), encoding="utf-8")
    return path


def test_normalize_meeting_id() -> None:
    assert normalize_meeting_id("874 8595 9721") == "87485959721"
    assert normalize_meeting_id("874-8595-9721") == "87485959721"
    assert normalize_meeting_id("87485959721") == "87485959721"
    assert normalize_meeting_id("  ") == ""


def test_scan_root_folder_always_picks_strictly_latest(tmp_path: Path) -> None:
    older_mp4 = tmp_path / "2026-12-20 20.38.42 Older MP4"
    older_mp4.mkdir()
    (older_mp4 / "video1540107137.mp4").write_bytes(b"fake-mp4")

    newer_zoom = tmp_path / "2026-12-20 21.06.59 Latest Zoom"
    newer_zoom.mkdir()
    (newer_zoom / "double_click_to_convert_01.zoom").write_bytes(b"zoom-raw-1")
    (newer_zoom / "double_click_to_convert_02.zoom").write_bytes(b"zoom-raw-2")
    (newer_zoom / "zoomver.tag").write_bytes(b"meta")

    scan = scan_local_recordings(tmp_path)
    assert scan.exists is True
    assert scan.mode == "root_folder"
    assert scan.latest is not None
    assert scan.latest.folder_name == "2026-12-20 21.06.59 Latest Zoom"
    assert scan.recommended_path == str(newer_zoom)
    assert scan.latest.date_str == "2026-12-20"
    assert scan.latest.time_str == "21:06:59"
    assert scan.latest.day_of_week == "Sunday"
    assert scan.latest.meeting_label == "Latest Zoom"
    # zoomver.tag is excluded when non-meta files exist
    assert [f.name for f in scan.latest.files] == [
        "double_click_to_convert_01.zoom",
        "double_click_to_convert_02.zoom",
    ]


def test_scan_accepts_any_direct_file_and_session_folder(tmp_path: Path) -> None:
    session = tmp_path / "2026-12-20 19.00.00 Flutter Class"
    session.mkdir()
    m4a = session / "audio.m4a"
    m4a.write_bytes(b"audio")
    zoom_file = session / "raw.zoom"
    zoom_file.write_bytes(b"zoom")

    folder_scan = scan_local_recordings(session)
    assert folder_scan.exists is True
    assert folder_scan.mode == "session_folder"
    assert folder_scan.latest is not None
    assert folder_scan.latest.file_count == 2

    m4a_scan = scan_local_recordings(m4a)
    assert m4a_scan.exists is True
    assert m4a_scan.mode == "single_file"
    assert m4a_scan.recommended_path == str(m4a)

    zoom_scan = scan_local_recordings(zoom_file)
    assert zoom_scan.exists is True
    assert zoom_scan.mode == "single_file"
    assert zoom_scan.recommended_path == str(zoom_file)

    missing = scan_local_recordings(tmp_path / "does-not-exist")
    assert missing.exists is False
    assert missing.mode == "missing"
    assert missing.latest is None


def test_automator_uploads_zoom_files_and_prefers_mp4_when_present(tmp_path: Path) -> None:
    mappings_path = _write_mappings(
        tmp_path / "mappings.json",
        [
            {
                "zoom_meeting_id": "87485959721",
                "classroom_course_id": "904011623631",
                "course_title": "test",
                "drive_folder_name": "test",
                "topic_name": "Recordings",
                "is_active": True,
            }
        ],
    )

    # Case 1: folder with .zoom files only (no .mp4)
    zoom_only = tmp_path / "zoom_only"
    zoom_only.mkdir()
    latest_zoom = zoom_only / "2026-12-20 21.06.59 Raw"
    latest_zoom.mkdir()
    (latest_zoom / "part1.zoom").write_bytes(b"111")
    (latest_zoom / "part2.zoom").write_bytes(b"222")

    drive = FakeDrive()
    classroom = FakeClassroom()
    automator = LocalArchiveAutomator(drive, classroom, mappings_path)
    res = automator.automate(meeting_id="874 8595 9721", location=zoom_only)
    assert [f["name"] for f in res.uploaded_files] == [
        "test - 2026-12-20 - Part 1.zoom",
        "test - 2026-12-20 - Part 2.zoom",
    ]
    assert drive.uploads[0][3] == "application/octet-stream"

    # Case 2: folder with .mp4 + .m4a prefers .mp4
    mixed = tmp_path / "mixed"
    mixed.mkdir()
    session = mixed / "2026-12-20 20.38.42 Mixed"
    session.mkdir()
    (session / "video.mp4").write_bytes(b"mp4")
    (session / "audio.m4a").write_bytes(b"m4a")

    drive2 = FakeDrive()
    classroom2 = FakeClassroom()
    automator2 = LocalArchiveAutomator(drive2, classroom2, mappings_path)
    res2 = automator2.automate(meeting_id="87485959721", location=mixed)
    assert [f["name"] for f in res2.uploaded_files] == ["test - 2026-12-20.mp4"]
    assert drive2.uploads[0][3] == "video/mp4"


def test_automator_errors_for_unmapped_and_empty(tmp_path: Path) -> None:
    mappings_path = _write_mappings(
        tmp_path / "mappings.json",
        [
            {
                "zoom_meeting_id": "87485959721",
                "classroom_course_id": "904011623631",
                "course_title": "test",
                "is_active": True,
            }
        ],
    )
    empty_root = tmp_path / "empty_zoom"
    empty_root.mkdir()
    (empty_root / "2026-12-20 20.42.03 Empty").mkdir()

    automator = LocalArchiveAutomator(FakeDrive(), FakeClassroom(), mappings_path)

    with pytest.raises(ValueError, match="No active course mapping"):
        automator.automate(meeting_id="99999999999", location=empty_root)

    with pytest.raises(ValueError, match="latest folder has no files"):
        automator.automate(meeting_id="87485959721", location=empty_root)


def test_local_web_server_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "super-secret-value")
    monkeypatch.setenv("GOOGLE_REFRESH_TOKEN", "test-refresh-token")

    mappings_path = _write_mappings(
        tmp_path / "mappings.json",
        [
            {
                "zoom_meeting_id": "87485959721",
                "classroom_course_id": "904011623631",
                "course_title": "test",
                "drive_folder_name": "test",
                "topic_name": "Recordings",
                "is_active": True,
            }
        ],
    )
    zoom_root = tmp_path / "Zoom"
    zoom_root.mkdir()
    older = zoom_root / "2026-12-20 20.38.42 Older"
    older.mkdir()
    (older / "video.mp4").write_bytes(b"mp4")
    newest = zoom_root / "2026-12-20 21.06.59 Newest"
    newest.mkdir()
    (newest / "raw.zoom").write_bytes(b"zoom")

    server = create_server(host="127.0.0.1", port=0, mappings_path=mappings_path)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5.0) as client:
            home = client.get(f"{base}/")
            assert home.status_code == 200
            assert "Local Recording Automator" in home.text

            cfg = client.get(f"{base}/api/config")
            assert cfg.status_code == 200
            assert "super-secret-value" not in cfg.text
            assert cfg.json()["credentials_ready"] is True

            scan = client.get(f"{base}/api/scan", params={"path": str(zoom_root)})
            assert scan.status_code == 200
            scan_data = scan.json()
            assert scan_data["recommended_path"] == str(newest)
            assert scan_data["latest"]["folder_name"] == "2026-12-20 21.06.59 Newest"

            runs = client.get(f"{base}/api/runs")
            assert runs.status_code == 200
            assert runs.json() == {"runs": []}
    finally:
        server.shutdown()
        server.server_close()


def test_local_web_mappings_crud_and_courses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "super-secret-value")
    monkeypatch.setenv("GOOGLE_REFRESH_TOKEN", "test-refresh-token")

    mappings_path = _write_mappings(
        tmp_path / "mappings.json",
        [
            {
                "zoom_meeting_id": "87485959721",
                "classroom_course_id": "904011623631",
                "course_title": "test",
                "drive_folder_name": "test",
                "topic_name": "Recordings",
                "is_active": True,
            }
        ],
    )

    class StubClassroomClient:
        def list_courses(self) -> list[dict[str, str]]:
            return [
                {
                    "id": "874182305890",
                    "name": "FlutterBuilderProfessional",
                    "section": "Batch 1",
                    "courseState": "ACTIVE",
                }
            ]

    monkeypatch.setattr(
        "zoom_classroom.local_web.ClassroomClient.from_credentials",
        classmethod(lambda cls, creds: StubClassroomClient()),
    )

    server = create_server(host="127.0.0.1", port=0, mappings_path=mappings_path)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with httpx.Client(timeout=5.0) as client:
            # GET /api/mappings
            initial = client.get(f"{base}/api/mappings")
            assert initial.status_code == 200
            assert len(initial.json()["mappings"]) == 1

            # GET /api/classroom/courses
            courses_res = client.get(f"{base}/api/classroom/courses")
            assert courses_res.status_code == 200
            assert "super-secret-value" not in courses_res.text
            assert courses_res.json()["courses"] == [
                {
                    "id": "874182305890",
                    "name": "FlutterBuilderProfessional",
                    "section": "Batch 1",
                    "courseState": "ACTIVE",
                }
            ]

            # POST invalid payload -> 400
            bad = client.post(f"{base}/api/mappings", json={"zoom_meeting_id": ""})
            assert bad.status_code == 400

            # POST add new course (normalizes spaces)
            added = client.post(
                f"{base}/api/mappings",
                json={
                    "zoom_meeting_id": "812 3456 7890",
                    "classroom_course_id": "874182305890",
                    "course_title": "FlutterBuilderProfessional",
                    "topic_name": "Recordings",
                    "is_active": True,
                },
            )
            assert added.status_code == 200
            assert added.json()["mapping"]["zoom_meeting_id"] == "81234567890"
            assert len(added.json()["mappings"]) == 2
            disk = json.loads(mappings_path.read_text(encoding="utf-8"))
            assert len(disk["courses"]) == 2

            # POST update existing course via original_meeting_id
            updated = client.post(
                f"{base}/api/mappings",
                json={
                    "original_meeting_id": "81234567890",
                    "zoom_meeting_id": "812 9999 0000",
                    "classroom_course_id": "874182305890",
                    "course_title": "FlutterBuilderProfessional",
                    "drive_folder_name": "Flutter Recordings",
                    "topic_name": "Recordings",
                    "is_active": False,
                },
            )
            assert updated.status_code == 200
            assert updated.json()["mapping"]["zoom_meeting_id"] == "81299990000"
            assert updated.json()["mapping"]["is_active"] is False

            # DELETE existing course
            deleted = client.delete(f"{base}/api/mappings/81299990000")
            assert deleted.status_code == 200
            assert len(deleted.json()["mappings"]) == 1
            disk_after = json.loads(mappings_path.read_text(encoding="utf-8"))
            assert len(disk_after["courses"]) == 1

            # DELETE missing course -> 404
            missing = client.delete(f"{base}/api/mappings/11111111111")
            assert missing.status_code == 404

            # POST /api/mappings/sync
            monkeypatch.setattr(
                "zoom_classroom.local_web.sync_mappings_to_github",
                lambda path, mid=None: GitSyncResult(
                    status="pushed",
                    message="Committed and pushed mappings.json (abc1234) to GitHub.",
                    commit_sha="abc1234",
                ),
            )
            sync_res = client.post(f"{base}/api/mappings/sync")
            assert sync_res.status_code == 200
            assert sync_res.json()["status"] == "pushed"
            assert sync_res.json()["commit_sha"] == "abc1234"
    finally:
        server.shutdown()
        server.server_close()


def test_sync_mappings_to_github_only_commits_mappings_json(tmp_path: Path) -> None:
    def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            check=True,
        )

    remote = tmp_path / "remote.git"
    repo = tmp_path / "repo"
    remote.mkdir()
    repo.mkdir()

    git("init", "--bare", cwd=remote)
    git("init", "-b", "main", cwd=repo)
    git("config", "user.name", "Test User", cwd=repo)
    git("config", "user.email", "test@example.com", cwd=repo)
    git("remote", "add", "origin", str(remote), cwd=repo)

    mappings_file = repo / "mappings.json"
    other_file = repo / "other.txt"
    mappings_file.write_text('{"courses": []}\n', encoding="utf-8")
    other_file.write_text("v1\n", encoding="utf-8")
    git("add", "mappings.json", "other.txt", cwd=repo)
    git("commit", "-m", "initial", cwd=repo)
    git("push", "-u", "origin", "main", cwd=repo)

    # Modify mappings.json, modify another tracked file, and create an untracked file
    mappings_file.write_text('{"courses": [{"zoom_meeting_id": "85079780962"}]}\n', encoding="utf-8")
    other_file.write_text("v2-local-only\n", encoding="utf-8")
    untracked_file = repo / "untracked.txt"
    untracked_file.write_text("stay-untracked\n", encoding="utf-8")

    res = sync_mappings_to_github(mappings_file, meeting_id="85079780962")
    assert res.status == "pushed"
    assert res.commit_sha

    changed_in_commit = git("show", "--name-only", "--pretty=", "HEAD", cwd=repo).stdout.strip()
    assert changed_in_commit == "mappings.json"

    status_out = git("status", "--short", cwd=repo).stdout
    assert "M other.txt" in status_out
    assert "?? untracked.txt" in status_out
    assert "mappings.json" not in status_out

    # Second call with no changes reports up_to_date
    res2 = sync_mappings_to_github(mappings_file)
    assert res2.status == "up_to_date"


def test_automator_calls_git_sync_fn(tmp_path: Path) -> None:
    mappings_path = _write_mappings(
        tmp_path / "mappings.json",
        [
            {
                "zoom_meeting_id": "87485959721",
                "classroom_course_id": "904011623631",
                "course_title": "test",
                "is_active": True,
            }
        ],
    )
    session = tmp_path / "2026-12-20 20.38.42 Test"
    session.mkdir()
    (session / "video.mp4").write_bytes(b"mp4")

    called: list[tuple[Path, str | None]] = []

    def fake_sync(path: Path, mid: str | None) -> GitSyncResult:
        called.append((path, mid))
        return GitSyncResult(status="pushed", message="Synced.", commit_sha="deadbeef")

    automator = LocalArchiveAutomator(
        FakeDrive(),
        FakeClassroom(),
        mappings_path,
        git_sync_fn=fake_sync,
    )
    result = automator.automate(meeting_id="87485959721", location=tmp_path)
    assert called == [(mappings_path, "87485959721")]
    assert result.to_dict()["git_sync"] == {
        "status": "pushed",
        "message": "Synced.",
        "commit_sha": "deadbeef",
    }
