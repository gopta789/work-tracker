"""Where the .xlsx lives: Google Drive, or a local file for trying things out."""

import hashlib
import io
from pathlib import Path

from google.auth.exceptions import GoogleAuthError, RefreshError
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

from tracker import ConflictError, TrackerError, new_workbook

FILE_NAME = "Daily Work Tracker.xlsx"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class SignInError(Exception):
    """The Google sign-in no longer works; the user has to sign in again."""


class LocalStorage:
    def __init__(self, path: Path):
        self.path = path
        self.link = ""
        self.label = f"Local file: {path}"
        if not path.exists():
            path.write_bytes(new_workbook())

    def download(self):
        data = self.path.read_bytes()
        return data, hashlib.sha256(data).hexdigest()

    def upload(self, data: bytes, revision: str):
        if self.download()[1] != revision:
            raise ConflictError("The Excel file was changed at the same time. Please try again.")
        try:
            self.path.write_bytes(data)
        except PermissionError:
            raise TrackerError("The Excel file is open in Excel. Close it and try again.") from None


class DriveStorage:
    def __init__(self, credentials):
        self.files = build("drive", "v3", credentials=credentials).files()
        self.label = f"Google Drive: {FILE_NAME}"
        found = self._run(self.files.list(
            q=f"name = '{FILE_NAME}' and trashed = false",
            orderBy="createdTime", fields="files(id, webViewLink)",
        ))["files"]
        if found:
            info = found[0]
        else:
            info = self._run(self.files.create(
                body={"name": FILE_NAME, "mimeType": XLSX},
                media_body=_media(new_workbook()), fields="id, webViewLink",
            ))
        self.file_id, self.link = info["id"], info["webViewLink"]

    def download(self):
        # Read the revision first: an edit made during the download then counts as a conflict.
        revision = self._revision()
        return self._run(self.files.get_media(fileId=self.file_id)), revision

    def upload(self, data: bytes, revision: str):
        if self._revision() != revision:
            raise ConflictError("The Excel file was changed on Drive at the same time. Try again.")
        self._run(self.files.update(fileId=self.file_id, media_body=_media(data)))

    def _revision(self) -> str:
        info = self._run(self.files.get(fileId=self.file_id, fields="headRevisionId, trashed"))
        if info["trashed"]:
            raise TrackerError(
                "The Excel file is in the Drive trash. Restore it, or refresh the page for a new one."
            )
        return info["headRevisionId"]

    @staticmethod
    def _run(request):
        try:
            return request.execute(num_retries=2)
        except RefreshError:
            raise SignInError("Your Google sign-in has expired. Please sign in again.") from None
        except HttpError as e:
            raise TrackerError(f"Google Drive error {e.status_code}: {e.reason}") from e
        except (GoogleAuthError, OSError) as e:
            raise TrackerError(f"Could not reach Google Drive: {e}") from e


def _media(data: bytes):
    return MediaIoBaseUpload(io.BytesIO(data), mimetype=XLSX)
