from __future__ import annotations

import argparse
import json
import os
import threading
import time
import uuid
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .classroom_client import ClassroomClient
from .drive_client import (
    RESUMABLE_CHUNK_SIZE,
    TRANSIENT_HTTP_STATUSES,
    DriveClient,
    build_google_credentials,
)
from .local_automator import LocalArchiveAutomator, sync_mappings_to_github
from .local_recordings import DEFAULT_ZOOM_ROOT, normalize_meeting_id, scan_local_recordings


class LocalDriveClient(DriveClient):
    def upload_file_resumable(
        self,
        local_path: Path,
        file_name: str,
        parent_folder_id: str,
        mimetype: str = "application/octet-stream",
        max_retries: int = 5,
    ) -> str:
        """Upload any local recording file using resumable 10 MB chunks."""
        metadata = {
            "name": file_name,
            "parents": [parent_folder_id],
        }
        media = MediaFileUpload(
            str(local_path),
            mimetype=mimetype,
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

REQUIRED_GOOGLE_ENV = (
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_REFRESH_TOKEN",
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _load_dotenv(env_path: Path) -> None:
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _load_env_files() -> None:
    root = _repo_root()
    _load_dotenv(root / ".env")
    _load_dotenv(root / "runner" / ".env")


def _credentials_ready() -> bool:
    return all(bool(os.environ.get(name, "").strip()) for name in REQUIRED_GOOGLE_ENV)


def _read_raw_mappings(mappings_path: Path) -> list[dict[str, Any]]:
    if not mappings_path.is_file():
        return []
    raw = json.loads(mappings_path.read_text(encoding="utf-8"))
    courses = raw.get("courses", [])
    result: list[dict[str, Any]] = []
    for entry in courses:
        result.append(
            {
                "zoom_meeting_id": normalize_meeting_id(str(entry.get("zoom_meeting_id", ""))),
                "classroom_course_id": str(entry.get("classroom_course_id", "")).strip(),
                "course_title": str(entry.get("course_title", "")).strip(),
                "drive_folder_name": str(
                    entry.get("drive_folder_name") or entry.get("course_title", "")
                ).strip(),
                "topic_name": str(entry.get("topic_name") or "Recordings").strip(),
                "is_active": bool(entry.get("is_active", True)),
            }
        )
    return result


def _write_raw_mappings(mappings_path: Path, courses: list[dict[str, Any]]) -> None:
    mappings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = mappings_path.with_suffix(".json.tmp")
    content = json.dumps({"courses": courses}, indent=2, ensure_ascii=False) + "\n"
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(mappings_path)


def _upsert_mapping(
    mappings_path: Path,
    payload: dict[str, Any],
    lock: threading.Lock,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    zoom_meeting_id = normalize_meeting_id(str(payload.get("zoom_meeting_id", "")))
    classroom_course_id = str(payload.get("classroom_course_id", "")).strip()
    course_title = str(payload.get("course_title", "")).strip()
    drive_folder_name = str(payload.get("drive_folder_name") or "").strip() or course_title
    topic_name = str(payload.get("topic_name") or "").strip() or "Recordings"
    is_active = bool(payload.get("is_active", True))
    original_meeting_id = normalize_meeting_id(str(payload.get("original_meeting_id", "")))

    if not zoom_meeting_id:
        raise ValueError("Zoom Meeting ID is required and must contain digits.")
    if not classroom_course_id:
        raise ValueError("Classroom Course ID is required.")
    if not course_title:
        raise ValueError("Course Title is required.")

    entry: dict[str, Any] = {
        "zoom_meeting_id": zoom_meeting_id,
        "classroom_course_id": classroom_course_id,
        "course_title": course_title,
        "drive_folder_name": drive_folder_name,
        "topic_name": topic_name,
        "is_active": is_active,
    }

    with lock:
        courses = _read_raw_mappings(mappings_path)
        if original_meeting_id and original_meeting_id != zoom_meeting_id:
            if any(c["zoom_meeting_id"] == zoom_meeting_id for c in courses):
                raise ValueError(
                    f"Another mapping already uses Zoom Meeting ID {zoom_meeting_id}."
                )
            replaced = False
            for idx, existing in enumerate(courses):
                if existing["zoom_meeting_id"] == original_meeting_id:
                    courses[idx] = entry
                    replaced = True
                    break
            if not replaced:
                courses.append(entry)
        else:
            replaced = False
            for idx, existing in enumerate(courses):
                if existing["zoom_meeting_id"] == zoom_meeting_id:
                    courses[idx] = entry
                    replaced = True
                    break
            if not replaced:
                courses.append(entry)
        _write_raw_mappings(mappings_path, courses)
    return entry, courses


def _delete_mapping(
    mappings_path: Path,
    meeting_id: str,
    lock: threading.Lock,
) -> tuple[bool, list[dict[str, Any]]]:
    normalized = normalize_meeting_id(meeting_id)
    with lock:
        courses = _read_raw_mappings(mappings_path)
        remaining = [c for c in courses if c["zoom_meeting_id"] != normalized]
        if len(remaining) == len(courses):
            return False, courses
        _write_raw_mappings(mappings_path, remaining)
        return True, remaining


class RunManager:
    def __init__(
        self,
        mappings_path: Path,
        mappings_lock: threading.Lock | None = None,
    ) -> None:
        self._mappings_path = mappings_path
        self._mappings_lock = mappings_lock or threading.Lock()
        self._lock = threading.Lock()
        self._runs: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []

    def list_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [json.loads(json.dumps(self._runs[rid])) for rid in reversed(self._order)]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._runs.get(run_id)
            return json.loads(json.dumps(run)) if run is not None else None

    def start_run(
        self,
        meeting_id: str,
        location: str,
        custom_title: str | None = None,
    ) -> dict[str, Any]:
        run_id = uuid.uuid4().hex[:12]
        now_iso = datetime.now(timezone.utc).isoformat()
        record: dict[str, Any] = {
            "run_id": run_id,
            "status": "running",
            "step": "starting",
            "message": "Starting local automation run",
            "percent": 2,
            "events": [
                {"at": now_iso, "step": "starting", "message": "Starting local automation run", "percent": 2}
            ],
            "result": None,
            "error": None,
            "started_at": now_iso,
            "finished_at": None,
            "meeting_id": normalize_meeting_id(meeting_id),
            "location": location,
        }
        with self._lock:
            self._runs[run_id] = record
            self._order.append(run_id)
            snapshot = json.loads(json.dumps(record))

        worker = threading.Thread(
            target=self._execute,
            args=(run_id, meeting_id, location, custom_title),
            daemon=True,
        )
        worker.start()
        return snapshot

    def _update(self, run_id: str, **updates: Any) -> None:
        with self._lock:
            record = self._runs.get(run_id)
            if record is not None:
                record.update(updates)

    def _record_progress(self, run_id: str, step: str, message: str, percent: int) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            record = self._runs.get(run_id)
            if record is None:
                return
            record["step"] = step
            record["message"] = message
            record["percent"] = percent
            record["events"].append(
                {"at": now_iso, "step": step, "message": message, "percent": percent}
            )

    def _execute(
        self,
        run_id: str,
        meeting_id: str,
        location: str,
        custom_title: str | None,
    ) -> None:
        try:
            creds = build_google_credentials(
                client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
                client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
                refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"].strip(),
            )
            drive = LocalDriveClient.from_credentials(creds)
            classroom = ClassroomClient.from_credentials(creds)
            def _sync_locked(path: Path, mid: str | None) -> Any:
                with self._mappings_lock:
                    return sync_mappings_to_github(path, mid)

            automator = LocalArchiveAutomator(
                drive=drive,
                classroom=classroom,
                mappings_path=self._mappings_path,
                git_sync_fn=_sync_locked,
            )
            result = automator.automate(
                meeting_id=meeting_id,
                location=location,
                custom_title=custom_title,
                progress_cb=lambda step, msg, pct: self._record_progress(run_id, step, msg, pct),
            )
            self._update(
                run_id,
                status="completed",
                result=result.to_dict(),
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
        except Exception as exc:
            error_msg = f"{type(exc).__name__}: {exc}"
            self._record_progress(run_id, "failed", error_msg, 100)
            self._update(
                run_id,
                status="failed",
                error=error_msg,
                finished_at=datetime.now(timezone.utc).isoformat(),
            )


def _resolve_mappings_path(explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.resolve()
    env_raw = os.environ.get("MAPPINGS_PATH", "").strip()
    if env_raw:
        candidate = Path(env_raw)
        if not candidate.is_absolute():
            candidate = (_repo_root() / candidate).resolve()
        if candidate.is_file():
            return candidate
    return (_repo_root() / "mappings.json").resolve()


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    mappings_path: Path | None = None,
) -> ThreadingHTTPServer:
    _load_env_files()
    resolved_mappings = _resolve_mappings_path(mappings_path)
    html_path = Path(__file__).with_name("web_ui.html")
    mappings_lock = threading.Lock()
    run_manager = RunManager(resolved_mappings, mappings_lock=mappings_lock)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, content: bytes) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            route = parsed.path

            if route == "/" or route == "/index.html":
                if not html_path.is_file():
                    self._send_json({"error": "web_ui.html not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_html(html_path.read_bytes())
                return

            if route == "/api/config":
                self._send_json(
                    {
                        "default_zoom_root": str(DEFAULT_ZOOM_ROOT),
                        "mappings_path": str(resolved_mappings),
                        "mappings": _read_raw_mappings(resolved_mappings),
                        "credentials_ready": _credentials_ready(),
                    }
                )
                return

            if route == "/api/scan":
                params = parse_qs(parsed.query)
                raw_path = (params.get("path", [""])[0] or "").strip()
                target = Path(raw_path) if raw_path else DEFAULT_ZOOM_ROOT
                scan = scan_local_recordings(target)
                self._send_json(scan.to_dict())
                return

            if route == "/api/mappings":
                self._send_json(
                    {
                        "mappings_path": str(resolved_mappings),
                        "mappings": _read_raw_mappings(resolved_mappings),
                    }
                )
                return

            if route == "/api/classroom/courses":
                if not _credentials_ready():
                    self._send_json(
                        {
                            "error": (
                                "Missing Google OAuth environment variables "
                                "(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN)."
                            )
                        },
                        HTTPStatus.BAD_REQUEST,
                    )
                    return
                try:
                    creds = build_google_credentials(
                        client_id=os.environ["GOOGLE_CLIENT_ID"].strip(),
                        client_secret=os.environ["GOOGLE_CLIENT_SECRET"].strip(),
                        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"].strip(),
                    )
                    courses = ClassroomClient.from_credentials(creds).list_courses()
                    payload = [
                        {
                            "id": str(c.get("id", "")),
                            "name": str(c.get("name", "")),
                            "section": str(c.get("section", "")),
                            "courseState": str(c.get("courseState", "")),
                        }
                        for c in courses
                    ]
                    self._send_json({"courses": payload})
                except Exception as exc:
                    self._send_json(
                        {"error": f"{type(exc).__name__}: {exc}"},
                        HTTPStatus.BAD_GATEWAY,
                    )
                return

            if route == "/api/runs":
                self._send_json({"runs": run_manager.list_runs()})
                return

            if route.startswith("/api/runs/"):
                run_id = route[len("/api/runs/") :].strip("/")
                run = run_manager.get_run(run_id)
                if run is None:
                    self._send_json({"error": f"Run not found: {run_id}"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(run)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def _read_json_body(self) -> dict[str, Any] | None:
            try:
                content_length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                self._send_json({"error": "Invalid Content-Length header."}, HTTPStatus.BAD_REQUEST)
                return None

            raw_body = self.rfile.read(content_length) if content_length > 0 else b"{}"
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json({"error": "Invalid JSON body."}, HTTPStatus.BAD_REQUEST)
                return None
            if not isinstance(body, dict):
                self._send_json({"error": "JSON body must be an object."}, HTTPStatus.BAD_REQUEST)
                return None
            return body

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)

            if parsed.path == "/api/mappings/sync":
                with mappings_lock:
                    sync_res = sync_mappings_to_github(resolved_mappings)
                status_code = HTTPStatus.INTERNAL_SERVER_ERROR if sync_res.status == "failed" else HTTPStatus.OK
                self._send_json(sync_res.to_dict(), status_code)
                return

            if parsed.path == "/api/mappings":
                body = self._read_json_body()
                if body is None:
                    return
                try:
                    saved, updated = _upsert_mapping(resolved_mappings, body, mappings_lock)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"mapping": saved, "mappings": updated})
                return

            if parsed.path != "/api/automate":
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            body = self._read_json_body()
            if body is None:
                return

            if not _credentials_ready():
                self._send_json(
                    {
                        "error": (
                            "Missing Google OAuth environment variables "
                            "(GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REFRESH_TOKEN)."
                        )
                    },
                    HTTPStatus.BAD_REQUEST,
                )
                return

            meeting_id = str(body.get("meeting_id", "")).strip()
            location = str(body.get("location", "")).strip() or str(DEFAULT_ZOOM_ROOT)
            custom_title = body.get("custom_title")
            if not normalize_meeting_id(meeting_id):
                self._send_json({"error": "Please enter a valid Zoom Meeting ID."}, HTTPStatus.BAD_REQUEST)
                return

            run = run_manager.start_run(
                meeting_id=meeting_id,
                location=location,
                custom_title=str(custom_title).strip() if custom_title is not None else None,
            )
            self._send_json({"run_id": run["run_id"], "run": run}, HTTPStatus.ACCEPTED)

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if not parsed.path.startswith("/api/mappings/"):
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            meeting_id = parsed.path[len("/api/mappings/") :].strip("/")
            deleted, updated = _delete_mapping(resolved_mappings, meeting_id, mappings_lock)
            if not deleted:
                self._send_json(
                    {"error": f"Mapping not found for Meeting ID: {normalize_meeting_id(meeting_id) or meeting_id}"},
                    HTTPStatus.NOT_FOUND,
                )
                return
            self._send_json({"deleted": normalize_meeting_id(meeting_id), "mappings": updated})

    return ThreadingHTTPServer((host, port), Handler)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the Local Recording Automator web UI."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument(
        "--mappings",
        type=Path,
        default=None,
        help="Optional path to mappings.json",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the browser",
    )
    args = parser.parse_args()

    server = create_server(host=args.host, port=args.port, mappings_path=args.mappings)
    url = f"http://{args.host}:{server.server_port}"
    print(f"Local Recording Automator running at {url}")
    print("Press Ctrl+C to stop.")

    if not args.no_browser:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Local Recording Automator...")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
