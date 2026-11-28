"""Optional, validated Firebase configuration loaded only on explicit use."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Mapping

from dotenv import load_dotenv


_PROJECT_ID = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_PROJECT_ROOT = Path(__file__).resolve().parents[4]


class FirebaseConfigurationError(ValueError):
    """Safe Firebase configuration error without sensitive values."""


@dataclass(frozen=True)
class FirebaseSettings:
    project_id: str
    credentials_path: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.project_id, str) or not _PROJECT_ID.fullmatch(self.project_id):
            raise FirebaseConfigurationError("FIREBASE_PROJECT_ID is invalid.")
        if self.credentials_path is not None:
            if not isinstance(self.credentials_path, Path):
                raise FirebaseConfigurationError("GOOGLE_APPLICATION_CREDENTIALS path is invalid.")
            try:
                resolved_path = self.credentials_path.expanduser().resolve(strict=True)
                resolved_path.relative_to(_PROJECT_ROOT)
                in_project = True
            except (OSError, ValueError):
                in_project = False
                try:
                    resolved_path = self.credentials_path.expanduser().resolve(strict=True)
                    is_file = resolved_path.is_file()
                except (OSError, ValueError):
                    is_file = False
            else:
                is_file = resolved_path.is_file()
            if not is_file:
                raise FirebaseConfigurationError(
                    "GOOGLE_APPLICATION_CREDENTIALS must point to an existing credential configuration file."
                )
            if in_project:
                raise FirebaseConfigurationError(
                    "GOOGLE_APPLICATION_CREDENTIALS must point outside the project checkout."
                )

    @classmethod
    def from_environment(
        cls, environ: Mapping[str, str] | None = None
    ) -> FirebaseSettings:
        if environ is None:
            load_dotenv(override=False)
            environ = os.environ

        raw_project_id = environ.get("FIREBASE_PROJECT_ID", "")
        if not isinstance(raw_project_id, str):
            raise FirebaseConfigurationError("FIREBASE_PROJECT_ID is invalid.")
        project_id = raw_project_id.strip()
        if not project_id:
            raise FirebaseConfigurationError("FIREBASE_PROJECT_ID is required to initialize Firebase.")
        raw_path_value = environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
        if not isinstance(raw_path_value, str):
            raise FirebaseConfigurationError("GOOGLE_APPLICATION_CREDENTIALS path is invalid.")
        raw_path = raw_path_value.strip()
        credentials_path: Path | None = None
        if raw_path:
            try:
                credentials_path = Path(raw_path).expanduser()
            except (OSError, ValueError):
                raise FirebaseConfigurationError("GOOGLE_APPLICATION_CREDENTIALS path is invalid.") from None

        return cls(project_id=project_id, credentials_path=credentials_path)
