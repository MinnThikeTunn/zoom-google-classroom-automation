from __future__ import annotations

from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from .models import UploadedAsset


class ClassroomClient:
    def __init__(self, service: Any) -> None:
        self._service = service

    @classmethod
    def from_credentials(cls, credentials: Credentials) -> ClassroomClient:
        service = build("classroom", "v1", credentials=credentials, cache_discovery=False)
        return cls(service)

    def list_courses(self) -> list[dict[str, Any]]:
        courses: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            response = (
                self._service.courses()
                .list(pageSize=100, pageToken=page_token)
                .execute()
            )
            courses.extend(response.get("courses", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return courses

    def ensure_topic(self, course_id: str, topic_name: str = "Recordings") -> str:
        """Return the Classroom topicId for topic_name, creating the topic if needed.

        NOTE: Google Classroom API Topic resources use 'topicId', NOT 'id'.
        """
        target = topic_name.strip().lower()
        page_token: str | None = None
        while True:
            response = (
                self._service.courses()
                .topics()
                .list(courseId=course_id, pageSize=100, pageToken=page_token)
                .execute()
            )
            for topic in response.get("topic", []):
                if str(topic.get("name", "")).strip().lower() == target:
                    return str(topic["topicId"])
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        created = (
            self._service.courses()
            .topics()
            .create(courseId=course_id, body={"name": topic_name})
            .execute()
        )
        return str(created["topicId"])

    def publish_recording_material(
        self,
        course_id: str,
        title: str,
        description: str,
        topic_id: str,
        assets: list[UploadedAsset],
    ) -> str:
        """Create a PUBLISHED Classwork Material attaching Drive Recording Assets (shareMode: VIEW)."""
        if not assets:
            raise ValueError("Cannot publish a Classroom material with no Recording Assets.")

        materials = [
            {
                "driveFile": {
                    "driveFile": {
                        "id": asset.drive_file_id,
                        "title": asset.name,
                    },
                    "shareMode": "VIEW",
                }
            }
            for asset in assets
        ]

        body = {
            "title": title,
            "description": description,
            "state": "PUBLISHED",
            "topicId": topic_id,
            "materials": materials,
        }
        created = (
            self._service.courses()
            .courseWorkMaterials()
            .create(courseId=course_id, body=body)
            .execute()
        )
        return str(created["id"])
