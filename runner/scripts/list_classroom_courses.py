"""List Google Classroom courses accessible to the Publisher Account.

Requires GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, and GOOGLE_REFRESH_TOKEN in env.
"""

from __future__ import annotations

import os

from zoom_classroom.classroom_client import ClassroomClient
from zoom_classroom.drive_client import build_google_credentials


def main() -> int:
    creds = build_google_credentials(
        client_id=os.environ["GOOGLE_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
        refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
    )
    client = ClassroomClient.from_credentials(creds)
    courses = client.list_courses()

    if not courses:
        print("No accessible Classroom courses found.")
        return 0

    print("course_id | name | section | courseState")
    print("-" * 70)
    for course in courses:
        print(
            f"{course.get('id')} | {course.get('name')} | "
            f"{course.get('section', '')} | {course.get('courseState', '')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
