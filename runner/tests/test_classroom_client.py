from __future__ import annotations

from typing import Any

from zoom_classroom.classroom_client import ClassroomClient
from zoom_classroom.models import UploadedAsset


class _FakeRequest:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def execute(self) -> dict[str, Any]:
        return self._payload


class _FakeTopics:
    def __init__(self, existing: list[dict[str, Any]], created_topic_id: str = "topic-new") -> None:
        self._existing = existing
        self._created_topic_id = created_topic_id
        self.created_bodies: list[dict[str, Any]] = []

    def list(self, courseId: str, pageSize: int = 100, pageToken: str | None = None) -> _FakeRequest:
        return _FakeRequest({"topic": self._existing})

    def create(self, courseId: str, body: dict[str, Any]) -> _FakeRequest:
        self.created_bodies.append(body)
        return _FakeRequest({"topicId": self._created_topic_id, "name": body["name"]})


class _FakeCourseWorkMaterials:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def create(self, courseId: str, body: dict[str, Any]) -> _FakeRequest:
        self.calls.append((courseId, body))
        return _FakeRequest({"id": "mat-123"})


class _FakeCourses:
    def __init__(self, topics: _FakeTopics, materials: _FakeCourseWorkMaterials) -> None:
        self._topics = topics
        self._materials = materials

    def topics(self) -> _FakeTopics:
        return self._topics

    def courseWorkMaterials(self) -> _FakeCourseWorkMaterials:
        return self._materials


class _FakeClassroomService:
    def __init__(self, topics: _FakeTopics, materials: _FakeCourseWorkMaterials) -> None:
        self._courses = _FakeCourses(topics, materials)

    def courses(self) -> _FakeCourses:
        return self._courses


def test_ensure_topic_reads_topic_id_from_list() -> None:
    topics = _FakeTopics(existing=[{"topicId": "topic-999", "name": "recordings"}])
    materials = _FakeCourseWorkMaterials()
    client = ClassroomClient(_FakeClassroomService(topics, materials))

    topic_id = client.ensure_topic("course-1", "Recordings")
    assert topic_id == "topic-999"
    assert topics.created_bodies == []


def test_ensure_topic_creates_and_reads_topic_id() -> None:
    topics = _FakeTopics(existing=[], created_topic_id="topic-created")
    materials = _FakeCourseWorkMaterials()
    client = ClassroomClient(_FakeClassroomService(topics, materials))

    topic_id = client.ensure_topic("course-1", "Recordings")
    assert topic_id == "topic-created"
    assert topics.created_bodies == [{"name": "Recordings"}]


def test_publish_recording_material_sets_view_share_mode_and_published_state() -> None:
    topics = _FakeTopics(existing=[])
    materials = _FakeCourseWorkMaterials()
    client = ClassroomClient(_FakeClassroomService(topics, materials))

    material_id = client.publish_recording_material(
        course_id="course-1",
        title="Python 101 — 2026-12-19",
        description="Session recording",
        topic_id="topic-999",
        assets=[
            UploadedAsset(zoom_file_id="z1", drive_file_id="d1", name="Part 1.mp4"),
            UploadedAsset(zoom_file_id="z2", drive_file_id="d2", name="Part 2.mp4"),
        ],
    )
    assert material_id == "mat-123"
    assert len(materials.calls) == 1
    course_id, body = materials.calls[0]
    assert course_id == "course-1"
    assert body["state"] == "PUBLISHED"
    assert body["topicId"] == "topic-999"
    assert body["materials"] == [
        {
            "driveFile": {
                "driveFile": {"id": "d1", "title": "Part 1.mp4"},
                "shareMode": "VIEW",
            }
        },
        {
            "driveFile": {
                "driveFile": {"id": "d2", "title": "Part 2.mp4"},
                "shareMode": "VIEW",
            }
        },
    ]
