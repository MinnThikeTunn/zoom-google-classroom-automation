"""One-time local OAuth setup script for the Workspace Publisher Account.

Usage:
  python runner/scripts/google_oauth_setup.py --client-secrets client_secret.json
"""

from __future__ import annotations

import argparse

from google_auth_oauthlib.flow import InstalledAppFlow

from zoom_classroom.drive_client import GOOGLE_SCOPES


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a Google Workspace OAuth refresh token for the Publisher Account."
    )
    parser.add_argument(
        "--client-secrets",
        required=True,
        help="Path to Desktop OAuth client_secret.json downloaded from Google Cloud Console.",
    )
    args = parser.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(args.client_secrets, GOOGLE_SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    print("\n=== Store these values ONLY in GitHub Actions Secrets (never commit!) ===")
    print(f"GOOGLE_CLIENT_ID={creds.client_id}")
    print(f"GOOGLE_CLIENT_SECRET={creds.client_secret}")
    print(f"GOOGLE_REFRESH_TOKEN={creds.refresh_token}")
    print("=========================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
